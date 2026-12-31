"""Write the MCP package's tool body schemas from the API's own request models (#378).

The MCP server is installed on its own and imports nothing from the server, so the
request models its write tools send can't be read at run time: they are generated here
into the package and committed. tests/mcp/test_tool_schemas.py fails when the file is
stale. Regenerate with `uv run python -m api.mcp_schemas --write`.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from core.domain.decisions import DecisionCreate
from core.domain.intents import IntentCreate
from core.domain.payments import PaymentCreate

SCHEMAS_PATH = (
    Path(__file__).resolve().parents[1]
    / "packages/agentpay-guard-mcp/src/guard_mcp/tool_schemas.json"
)

# Each write tool's request body: the model of the API route it calls.
BODIES: dict[str, type[BaseModel]] = {
    "request_decision": DecisionCreate,
    "check_intent": IntentCreate,
    "create_payment": PaymentCreate,
}


def body_schemas() -> dict[str, dict[str, Any]]:
    return {name: model.model_json_schema() for name, model in BODIES.items()}


def rendered() -> str:
    return json.dumps(body_schemas(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m api.mcp_schemas", description=__doc__)
    parser.add_argument("--write", action="store_true", help="write the schemas file")
    args = parser.parse_args(argv)
    if args.write:
        SCHEMAS_PATH.write_text(rendered(), encoding="utf-8", newline="\n")
        print(f"wrote {SCHEMAS_PATH}")
    else:
        sys.stdout.write(rendered())
    return 0


if __name__ == "__main__":
    sys.exit(main())
