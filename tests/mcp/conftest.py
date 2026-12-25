"""The MCP server's one seam is its tool-call interface. Tests drive it with an
in-process MCP client, and point the server's HTTP client at the real FastAPI app (the
`api` fixture's, on the memory store and on Postgres), so every call runs the real API,
store and policy engine.

Every test that connects through `connect` runs twice: once on a server built here
(as stdio builds it), and once through the app's remote endpoint at /mcp over
streamable HTTP (#379), so both front doors pass the same tool tests."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import httpx2
import pytest
from guard_mcp.http import api_client
from guard_mcp.server import start
from guard_mcp.settings import McpSettings
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult
from pydantic import SecretStr

from tests.api.conftest import Api, api  # noqa: F401  (the fixture, for tests here)

BASE_URL = "http://guard.test"

# How `connect` reaches the server; set per test by `mcp_transport`.
_transport = {"name": "in_process"}


@pytest.fixture(autouse=True, params=["in_process", "remote_http"])
def mcp_transport(request: pytest.FixtureRequest) -> Iterator[str]:
    _transport["name"] = request.param
    yield request.param
    _transport["name"] = "in_process"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def mcp_settings(key: str) -> McpSettings:
    return McpSettings(_env_file=None, api_base_url=BASE_URL, api_key=SecretStr(key))


def key_of(headers: dict[str, str]) -> str:
    return headers["Authorization"].removeprefix("Bearer ")


@asynccontextmanager
async def http_to(app: Api, key: str) -> AsyncIterator[httpx.AsyncClient]:
    """The server's HTTP client, sending to the test app instead of the network."""
    transport = httpx.ASGITransport(app=app.client.app)
    async with api_client(mcp_settings(key), transport=transport) as http:
        yield http


@asynccontextmanager
async def connect(app: Api, key: str) -> AsyncIterator[Client]:
    """An MCP client session on a server that passed its startup key guard: built here,
    or the app's own at /mcp, as `mcp_transport` says."""
    if _transport["name"] == "remote_http":
        async with remote(app, key) as client:
            yield client
        return
    async with http_to(app, key) as http, Client(await start(http)) as client:
        yield client


@asynccontextmanager
async def remote(app: Api, key: str) -> AsyncIterator[Client]:
    """An MCP client session with the app's /mcp endpoint, over streamable HTTP."""
    async with (
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app.client.app),
            headers={"Authorization": f"Bearer {key}"},
        ) as http,
        Client(streamable_http_client(f"{BASE_URL}/mcp", http_client=http)) as client,
    ):
        yield client


def payload(result: CallToolResult) -> dict[str, Any]:
    """The API's JSON body, which a tool returns as structured content."""
    assert isinstance(result.structured_content, dict), result
    return result.structured_content


def text(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)
