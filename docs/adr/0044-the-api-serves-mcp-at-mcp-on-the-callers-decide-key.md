# The API serves MCP at /mcp, on the caller's own decide key, checked on every request

ADR-0029 made the MCP server a stdio process that the Agent's host launches, and left a hosted transport out of scope because it seemed to need OAuth. A company plugging in its Agent (PRD #373) shouldn't have to clone the repo or run a local process. It should paste a URL and a key. So the API now serves the same tools at `/mcp` over streamable HTTP (#379). This supersedes ADR-0029's "out of scope" consequence; the rest of ADR-0029 stands.

The key is the caller's own decide key, sent as `Authorization: Bearer`, the same as every other API call. We don't add OAuth: the API already authenticates Bearer keys, and an MCP host can send a fixed header. Each request is served on its own:

1. Its key goes through the same guard as stdio's startup check (`GET /v1/api-keys/self`, exactly `decide`, ADR-0011). No key, an unknown key or a revoked one gets `401 UNAUTHENTICATED`. A key with `consent` or `manage` gets `403 MCP_KEY_TOO_WIDE`. Either way the answer comes before any MCP message is read.
2. A fresh server answers it, built by the same `build_server` as stdio. Its HTTP client calls this same app in-process (an ASGI transport) with that key.

So a tool call is still one API call made with the caller's key. Scopes, the Tenant, idempotency, the Decision rate limit and the Audit record are the API's own, with no second front door that could drift from the first. Golden parity and the tool tests run through `/mcp` as well as on a server built in the test.

We considered a stateful session, where the key is checked once at `initialize` and a server object lives for the session. It would save the key check on each call. But a session lives in one worker's memory, so a second API worker couldn't answer it. And a key revoked mid-session would keep working until the session ended. Checking on every request costs one in-process key lookup, and the latency budget holds: `request_decision` through `/mcp` stays under the 175 ms that stdio meets.

## Consequences

- **Stateless and JSON-only.** No `Mcp-Session-Id`, no server-sent event stream, and no server-to-client requests, which no tool uses. Any worker answers any request.
- **No Host check and no CORS at `/mcp`.** The MCP SDK's DNS-rebinding protection checks the Host header. That guards a local server reached with ambient credentials. Here every request carries its key, and the check would only refuse the hosted demo's own name, so it is off. Browsers get no CORS headers, so a web page can't call `/mcp` with a key it holds.
- **The MCP SDK stays in `guard_mcp/`.** The ASGI app is `guard_mcp/remote.py`, and `api/main.py` mounts it. `api` now depends on `guard_mcp` (registered in buildviz). `guard_mcp` still imports nothing from `api`.
- **Still no tool reaches a `consent` or `manage` route.** The remote server lists the same six tools, and the architecture test that checks each tool's route covers both doors.
