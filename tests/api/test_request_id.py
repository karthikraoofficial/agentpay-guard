"""Every response carries the server's request id in `X-Request-Id`, and every problem
body and unhandled-error log line carries the same id (#360)."""

import logging
import re
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from adapters.memory.unit_of_work import InMemoryUnitOfWork
from api.main import create_app
from tests.conftest import make_settings

REQUEST_ID = re.compile(r"^req_[A-Za-z0-9_-]{16}$")


@pytest.fixture
def app() -> FastAPI:
    app = create_app(make_settings(), store=InMemoryUnitOfWork())

    async def chunks() -> AsyncIterator[bytes]:
        for part in (b"one,", b"two,", b"three"):
            yield part

    def streamed() -> StreamingResponse:
        return StreamingResponse(chunks(), media_type="text/plain")

    def broken() -> None:
        raise RuntimeError("boom")

    app.add_api_route("/test/streamed", streamed)
    app.add_api_route("/test/broken", broken)
    return app


def test_every_response_carries_a_fresh_request_id(app: FastAPI) -> None:
    client = TestClient(app)

    first, second = client.get("/healthz"), client.get("/healthz")

    assert REQUEST_ID.match(first.headers["X-Request-Id"])
    assert REQUEST_ID.match(second.headers["X-Request-Id"])
    assert first.headers["X-Request-Id"] != second.headers["X-Request-Id"]


def test_a_client_cannot_choose_its_request_id(app: FastAPI) -> None:
    response = TestClient(app).get("/healthz", headers={"X-Request-Id": "req_mine"})

    assert response.headers.get_list("X-Request-Id") != ["req_mine"]
    assert len(response.headers.get_list("X-Request-Id")) == 1
    assert REQUEST_ID.match(response.headers["X-Request-Id"])


def test_a_problem_body_names_the_same_request_id_as_its_header(app: FastAPI) -> None:
    response = TestClient(app).post("/v1/payers", json={})

    assert response.status_code == 401
    assert response.json()["request_id"] == response.headers["X-Request-Id"]


def test_a_streamed_response_keeps_its_body_and_gets_a_request_id(app: FastAPI) -> None:
    response = TestClient(app).get("/test/streamed")

    assert response.text == "one,two,three"
    assert REQUEST_ID.match(response.headers["X-Request-Id"])


def test_an_unhandled_error_logs_and_returns_its_request_id(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="api.errors"):
        response = TestClient(app, raise_server_exceptions=False).get("/test/broken")

    assert response.status_code == 500
    rid = response.json()["request_id"]
    assert REQUEST_ID.match(rid)
    assert [r.request_id for r in caplog.records] == [rid]  # type: ignore[attr-defined]


def test_no_middleware_runs_the_app_in_a_separate_task(app: FastAPI) -> None:
    """BaseHTTPMiddleware (what `@app.middleware("http")` makes) runs the rest of the app
    in another task and copies every body through a memory stream (#360)."""
    assert not [m for m in app.user_middleware if m.cls is BaseHTTPMiddleware]
