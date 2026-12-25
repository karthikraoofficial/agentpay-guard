"""Remote MCP at /mcp (#379, ADR-0044): the MCP server over streamable HTTP, served by
the API itself, so an Agent's host needs a URL and a key instead of a local process.

Each HTTP request is served on its own: its Bearer key goes through the startup key
guard (exactly `decide`, ADR-0011), then a fresh server answers it with an HTTP client
that calls this same app in-process with that key. So every tool call is still one API
call made with the caller's own key: scopes, idempotency, the Decision rate limit and
Audit are those of the API, and a revoked key stops working on its next request.
Stateless and JSON-only, so any API worker can answer any request.
"""

import json

import httpx
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from guard_mcp.guard import KeyRefused, check_key
from guard_mcp.server import build_server

# The in-process calls never leave this app; the host only names it in logs.
INTERNAL_BASE_URL = "http://agentpay-guard.internal"

# No ambient credential reaches /mcp: every request carries its key, and browsers get no
# CORS here. So a DNS-rebound page has nothing to borrow, and the Host check that guards
# a local server would only refuse the hosted demo's own name.
_NO_HOST_CHECK = TransportSecuritySettings(enable_dns_rebinding_protection=False)


class RemoteMcp:
    """The ASGI app for /mcp. `api` is the app the tool calls go to."""

    def __init__(self, api: ASGIApp) -> None:
        self._api = api

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        key = _bearer(scope)
        if key is None:
            await _refuse(send, 401, "UNAUTHENTICATED", "Send a decide-only key as a Bearer token.")
            return
        async with httpx.AsyncClient(
            base_url=INTERNAL_BASE_URL,
            headers={"Authorization": f"Bearer {key}"},
            transport=httpx.ASGITransport(app=self._api),
        ) as http:
            try:
                await check_key(http)
            except KeyRefused as refused:
                await _refuse(send, refused.status, refused.code, str(refused))
                return
            manager = StreamableHTTPSessionManager(
                build_server(http),
                json_response=True,
                stateless=True,
                security_settings=_NO_HOST_CHECK,
            )
            async with manager.run():
                await manager.handle_request(scope, receive, send)


def _bearer(scope: Scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == b"authorization":
            header: str = value.decode("latin-1")
            scheme, _, token = header.partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
    return None


async def _refuse(send: Send, status: int, code: str, detail: str) -> None:
    body = json.dumps({"code": code, "detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
