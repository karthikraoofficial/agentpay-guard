# agentpay-guard-mcp

The AgentPay Guard MCP server: an Agent in an MCP host asks for a Decision before every payment, and pays only what is allowed. It is a thin client over the AgentPay Guard HTTP API. It holds one key with exactly the `decide` scope, and refuses to start with any other.

```bash
uvx agentpay-guard-mcp   # or: pip install agentpay-guard-mcp && agentpay-guard-mcp
```

Set `AGENTPAY_MCP_API_BASE_URL` (the API, for example `http://localhost:8000`) and `AGENTPAY_MCP_API_KEY` (a decide-only key). `AGENTPAY_MCP_HTTP_TIMEOUT_SECONDS` is optional and defaults to 10. It speaks MCP over stdio and exits 1 at startup if the key isn't decide-only.

The tools are `check_intent`, `request_decision`, `get_decision`, `get_consent_request`, `create_payment` and `get_payment`. Each tool is one API call made with your key. None of them can approve a step_up: only the Payer can.

It depends only on `mcp`, `httpx` and `pydantic-settings`, and imports nothing from the AgentPay Guard server. Its write tools' input schemas are the API's request models, committed in `tool_schemas.json`.
