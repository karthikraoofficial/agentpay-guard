"""The Console's copy-paste snippets (#389) come from one file, web/src/data/console-snippets.json.
These tests hold that file to the code it describes: every Python snippet parses, imports
only what the Python SDK exports, and calls each SDK function with arguments its signature
accepts; the MCP config names only settings the MCP server reads."""

import ast
import inspect
import json
import re
from pathlib import Path
from typing import Any

import agentpay_guard
import pytest
from guard_mcp.settings import McpSettings

SNIPPETS = Path(__file__).resolve().parents[1] / "web/src/data/console-snippets.json"
VALUES = {
    "API_URL": "https://guard.example.com",
    "AGENT_KEY": "apg_test_example",
    "PAYER_REF": "sandbox-payer",
    "WEBHOOK_SECRET": "whsec_example",
}


def _snippets() -> list[dict[str, Any]]:
    loaded: list[dict[str, Any]] = json.loads(SNIPPETS.read_text(encoding="utf-8"))["snippets"]
    return loaded


def _render(template: str) -> str:
    rendered = template
    for name, value in VALUES.items():
        rendered = rendered.replace("{{" + name + "}}", value)
    return rendered


def _by_language(language: str) -> list[dict[str, Any]]:
    return [s for s in _snippets() if s["language"] == language]


def test_every_snippet_fills_in_every_placeholder() -> None:
    ids = [s["id"] for s in _snippets()]
    assert len(ids) == len(set(ids))
    for snippet in _snippets():
        assert not re.search(r"\{\{\w+\}\}", _render(snippet["template"])), snippet["id"]


@pytest.mark.parametrize("snippet", _by_language("python"), ids=lambda s: s["id"])
def test_a_python_snippet_uses_the_sdk_as_it_is(snippet: dict[str, Any]) -> None:
    tree = ast.parse(_render(snippet["template"]))
    sdk = {name: getattr(agentpay_guard, name) for name in agentpay_guard.__all__}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module == "agentpay_guard"
            assert {a.name for a in node.names} <= set(sdk), "imports what the SDK lacks"
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in sdk:
            target = sdk[node.func.id]
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "pay":
            target = agentpay_guard.Guard(api_key="apg_test_x").pay
        else:
            continue
        # Binding checks the count and names of the arguments against the real signature.
        inspect.signature(target).bind(
            *node.args, **{k.arg: k.value for k in node.keywords if k.arg}
        )


def test_a_python_snippet_reads_only_fields_the_pay_result_has() -> None:
    fields = {f for f in dir(agentpay_guard.PayResult) if not f.startswith("_")}
    fields |= set(agentpay_guard.PayResult.__dataclass_fields__)
    pay = next(s for s in _snippets() if s["id"] == "python-pay")
    read = {
        n.attr
        for n in ast.walk(ast.parse(_render(pay["template"])))
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "result"
    }
    assert read and read <= fields


def test_the_mcp_config_names_only_settings_the_mcp_server_reads() -> None:
    prefix = McpSettings.model_config["env_prefix"]
    known = {prefix + name.upper() for name in McpSettings.model_fields}
    stdio = next(s for s in _snippets() if s["id"] == "stdio-mcp")
    config = json.loads(_render(stdio["template"]))

    assert set(config["mcpServers"]["agentpay-guard"]["env"]) <= known
