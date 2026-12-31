"""The real app for the TypeScript SDK's tests (#381): `uv run python -m tests.sdk.ts_harness`.

The app runs on the memory store, with the same fakes, clock and phase-1 packs as the
Python SDK's tests, on a free local port. It prints `READY <base url>` and serves until
stdin closes. A few `/_harness/...` routes, which exist only here, do what the Python
tests do with their fixtures: make a World, answer a Consent request as the Payer, move
the clock, sign a webhook, and check every Audit chain and Replay at the end.
"""

import socket
import sys
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from adapters.memory.clock import FixedClock
from adapters.memory.model_gateway import ScriptedGateway
from adapters.memory.rail import MockRail
from adapters.memory.telemetry import InMemoryTelemetry
from adapters.memory.unit_of_work import InMemoryUnitOfWork
from adapters.memory.workflow import InMemoryWorkflow
from api.admin import create_key
from api.main import create_app
from core.domain.parties import AgentId
from core.domain.webhooks import signature
from tests.api.conftest import NOW, Api, MovableClock
from tests.api.test_payments import Payments, token
from tests.conftest import make_settings
from tests.packs import phase_1_packs

REF = "cust-1001"
WEBHOOK_SECRET = "whsec_harness"  # noqa: S105  (a test secret)


def build(packs: Path) -> Api:
    store = InMemoryUnitOfWork()
    clock = MovableClock(NOW)
    api = Api(
        TestClient(create_app(make_settings(), store=store, clock=clock)),
        store,
        clock,
        telemetry=InMemoryTelemetry(),
        gateway=ScriptedGateway(),
        workflow=InMemoryWorkflow(),
        rail=MockRail(),
    )
    api.use_packs(packs)
    return api


def harness_routes(api: Api) -> None:
    """The control routes, on the served app itself."""
    app: FastAPI = api.client.app  # type: ignore[assignment]
    worlds: dict[str, Payments] = {}

    @app.post("/_harness/world")
    def world() -> dict[str, Any]:
        p = Payments(api, f"sdk-{len(worlds)}")
        payer = api.post(
            "/v1/payers",
            p.tenant,
            {"display_name": "Ravi", "contact_ref": "tok_9", "external_ref": REF},
        ).json()["payer_id"]
        p.create(payer_id=payer, rail_token=token(MockRail.token_that_captures()))
        bound = create_key(
            api.store,
            api.tenant_of(p.tenant),
            frozenset({"decide"}),
            live=False,
            clock=FixedClock(api.clock.now()),
            agent_id=AgentId(p.agent_ids[0]),
        )
        world_id = str(len(worlds))
        worlds[world_id] = p
        return {
            "world": world_id,
            "payer_ref": REF,
            "key": bound,
            "wide_key": p.tenant["Authorization"].removeprefix("Bearer "),
        }

    @app.post("/_harness/answer")
    def answer(body: dict[str, str]) -> dict[str, int]:
        p = worlds[body["world"]]
        how = body["how"]
        csr = body["consent_request_id"]
        response = p.approve(csr) if how == "approve" else p.decline(csr)
        return {"status": response.status_code}

    @app.post("/_harness/advance")
    def advance(body: dict[str, float]) -> dict[str, str]:
        api.clock.advance(timedelta(seconds=body["seconds"]))
        return {"now": api.clock.now().isoformat()}

    @app.post("/_harness/decisions")
    def decisions(body: dict[str, str]) -> dict[str, int]:
        """How many Decisions the World's Tenant has in its Audit chain."""
        p = worlds[body["world"]]
        with api.store.transaction(api.tenant_of(p.tenant)) as tx:
            chain = tx.read_audit_chain()[0]
        return {"decisions": sum(1 for r in chain if r.kind == "decision")}

    @app.post("/_harness/sign")
    def sign(body: dict[str, Any]) -> dict[str, Any]:
        raw = body["body"].encode()
        t = int(body.get("t") or time.time())
        return {"header": signature(WEBHOOK_SECRET, t, raw), "secret": WEBHOOK_SECRET}

    @app.post("/_harness/verify")
    def verify() -> dict[str, bool]:
        api.assert_evidence_holds()
        return {"ok": True}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        api = build(phase_1_packs(Path(tmp)))
        harness_routes(api)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                api.client.app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"
            )
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.01)
        print(f"READY http://127.0.0.1:{port}", flush=True)
        sys.stdin.read()  # until the test runner closes it
        server.should_exit = True
        thread.join(timeout=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
