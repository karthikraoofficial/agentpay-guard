"""The MCP package's committed tool body schemas are the API's own request models (#378):
the package can't import them, so they are generated and this test catches drift."""

from guard_mcp.tools import TOOLS, body_schemas

from api.mcp_schemas import BODIES, SCHEMAS_PATH, rendered


def test_the_committed_schemas_match_the_api_models() -> None:
    committed = SCHEMAS_PATH.read_text(encoding="utf-8")

    assert committed == rendered(), "Run `uv run python -m api.mcp_schemas --write`"


def test_every_write_tool_has_a_body_schema_and_no_read_tool_does() -> None:
    writes = {t.name for t in TOOLS if t.writes}

    assert set(BODIES) == writes
    assert set(body_schemas()) == writes


def test_the_package_reads_the_schemas_it_ships() -> None:
    for tool in TOOLS:
        schema = tool.input_schema()
        assert schema["type"] == "object"
        if tool.writes:
            assert "idempotency_key" in schema["required"]
