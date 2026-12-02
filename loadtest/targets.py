"""What a load run decides on: load Tenants with test keys, each with a Payer, an Agent and
Mandates, all set up over HTTP as a Tenant's own back end would. Caps are high enough that
they never block, so the load runs the whole decision path."""

import asyncio
import math
import secrets
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

# Makes a load Tenant by name: the admin command by default, a store directly in tests.
TenantFactory = Callable[[str], "LoadTenant"]

MERCHANTS = (
    {"id": "m_freshmart", "name": "FreshMart", "mcc": "5411"},
    {"id": "m_corner_cafe", "name": "Corner Cafe", "mcc": "5812"},
)


@dataclass(frozen=True)
class LoadTenant:
    name: str
    agent_key: str  # decide
    tenant_key: str  # consent, manage

    def __repr__(self) -> str:  # never print a key
        return f"LoadTenant({self.name!r})"


@dataclass(frozen=True)
class Target:
    tenant: LoadTenant
    mandate_id: str
    agent_id: str


def admin_tenant(name: str) -> LoadTenant:
    """A Tenant with test keys, made by the admin command against the configured database,
    which must be the one the API under load uses."""
    done = subprocess.run(  # noqa: S603 (our own admin command; the name is ours too)
        [sys.executable, "-m", "api.admin", "create-tenant", name, "--test"],
        capture_output=True,
        text=True,
        check=True,
    )
    keys = {
        line.split(" ", 1)[0]: line.rsplit(": ", 1)[1].strip()
        for line in done.stdout.splitlines()
        if line.startswith(("agent_key ", "tenant_key "))
    }
    return LoadTenant(name=name, agent_key=keys["agent_key"], tenant_key=keys["tenant_key"])


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def _created(client: httpx.AsyncClient, path: str, key: str, body: dict[str, Any]) -> Any:
    headers = _bearer(key) | {"Idempotency-Key": f"load-setup-{secrets.token_hex(8)}"}
    response = await client.post(path, headers=headers, json=body)
    if response.status_code != 201:
        raise RuntimeError(
            f"setting up load: {path} answered {response.status_code}: {response.text[:300]}"
        )
    return response.json()


# The default pack's Velocity Signal steps up a Mandate's 6th Decision in 10 minutes. A
# real Agent makes a few payments an hour on a Mandate, so the run spreads its Decisions
# over enough Mandates that each sees at most this many in that window.
VELOCITY_WINDOW_SECONDS = 600
DECISIONS_PER_MANDATE = 4
# Setup requests in flight at once for each Tenant.
SETUP_CONCURRENCY = 10


def mandates_needed(rate: float, seconds: float, tenants: int) -> int:
    """Mandates per Tenant so no Mandate gets more than `DECISIONS_PER_MANDATE` Decisions
    in any Velocity window of a run sending `rate` a second for `seconds`."""
    in_window = rate * min(seconds, VELOCITY_WINDOW_SECONDS)
    return max(1, math.ceil(in_window / (tenants * DECISIONS_PER_MANDATE)))


async def set_up(
    client: httpx.AsyncClient, tenants: list[LoadTenant], mandates_per_tenant: int
) -> list[Target]:
    """Each Tenant's Payer, Agent and Mandates, the Tenants set up side by side. The
    targets come back interleaved across Tenants, so consecutive requests go to
    different Tenants."""
    per_tenant = await asyncio.gather(
        *(_one_tenant(client, t, mandates_per_tenant) for t in tenants)
    )
    return [t for row in zip(*per_tenant, strict=True) for t in row]


async def _one_tenant(client: httpx.AsyncClient, tenant: LoadTenant, mandates: int) -> list[Target]:
    now = datetime.now(UTC)
    key = tenant.tenant_key
    payer = await _created(
        client, "/v1/payers", key, {"display_name": "Load", "contact_ref": "tok_load"}
    )
    agent = await _created(client, "/v1/agents", key, {"name": "LoadBot"})
    body = {
        "payer_id": payer["payer_id"],
        "allowed_agent_ids": [agent["agent_id"]],
        "currency": "INR",
        "per_txn_cap": {"minor": 10_000_00, "currency": "INR"},
        "monthly_cap": {"minor": 1_000_000_000_00, "currency": "INR"},
        "allowed_mccs": [m["mcc"] for m in MERCHANTS],
        "valid_from": _iso(now - timedelta(minutes=1)),
        "expires_at": _iso(now + timedelta(days=30)),
        "consent_evidence": {
            "method": "upi_mandate_ref",
            "reference": "LOAD-0001",
            "captured_at": _iso(now - timedelta(minutes=5)),
        },
    }
    gate = asyncio.Semaphore(SETUP_CONCURRENCY)

    async def mandate() -> Target:
        async with gate:
            made = await _created(client, "/v1/mandates", key, body)
        return Target(tenant, made["mandate_id"], agent["agent_id"])

    return list(await asyncio.gather(*(mandate() for _ in range(mandates))))


def decision_body(target: Target, i: int) -> dict[str, Any]:
    """Request i's Agent payment request: mostly small grocery and cafe payments, which
    are allowed, and one in five at INR 6,000, which steps up. No Intent check is cited,
    so no model is reached."""
    minor = 6_000_00 if i % 5 == 0 else 300_00 + (i % 7) * 50_00
    return {
        "mandate_id": target.mandate_id,
        "agent_id": target.agent_id,
        "amount": {"minor": minor, "currency": "INR"},
        "merchant": MERCHANTS[i % len(MERCHANTS)],
    }
