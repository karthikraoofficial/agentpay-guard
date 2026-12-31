# The MCP server is its own package, with generated tool schemas

The MCP server ran only from a clone. It imported `core.domain` for its tool input schemas and `core.settings` for its settings, so installing it pulled in the whole server: FastAPI, SQLAlchemy, Temporal and the Anthropic SDK (#378). It is now its own package, `agentpay-guard-mcp`, in `packages/agentpay-guard-mcp/`, with the module name `guard_mcp` kept. It needs only `mcp`, `httpx` and `pydantic-settings`, and its command is `agentpay-guard-mcp`.

The surprising part is the tool schemas. A write tool still publishes the API's own request model, so the two can't drift. But the package can't import that model, so `python -m api.mcp_schemas --write` generates each write tool's schema into the package's committed `tool_schemas.json`, and a test fails when the file is stale. This is the same pattern as `policy_packs/schema.json`. The package reads its few settings in its own `guard_mcp/settings.py`. That is the one place in it that reads the environment, as `core/settings.py` is for the server (non-negotiable 9).

## Considered options

- **Hand-written schemas in the package.** Rejected: they would drift from the API's models with nothing to catch it.
- **Fetch the schemas from the API's OpenAPI document at startup.** Rejected: startup would depend on one more endpoint, and the tool list would change under a running host when the API is deployed.
- **A separate repository.** Rejected for now: the tests run the package against the real app in process, and the generated schemas are checked against the API in the same commit.

## Consequences

- The repository is a uv workspace with the package as a member, and the API depends on it, because it serves the same tools at `/mcp` (ADR-0044). The Docker image copies the member's `pyproject.toml` before the dependency layer.
- An architecture test fails if the package imports `core`, `api`, `adapters`, `workflows`, `agents`, `evals` or `demo`. CI builds its wheel, installs it in an empty virtualenv, and checks that no server package came with it.
- It isn't published to PyPI yet. Hosts run it with `uvx --from <path>` or from a built wheel until it is.
