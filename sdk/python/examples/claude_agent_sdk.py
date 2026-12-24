"""`pay` as a tool for the Claude Agent SDK.

    uv add agentpay-guard-sdk claude-agent-sdk
"""

import os
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from agentpay_guard import Guard, Merchant, Money

guard = Guard(os.environ["AGENTPAY_API_KEY"], os.environ["AGENTPAY_API_URL"])


@tool("pay", "Pay a merchant for the Payer, if AgentPay Guard allows it", {
    "payer_ref": str, "minor": int, "currency": str,
    "merchant_id": str, "merchant_name": str, "mcc": str, "instruction": str,
})
async def pay(args: dict[str, Any]) -> dict[str, Any]:
    result = guard.pay(
        args["payer_ref"],
        Money(args["minor"], args["currency"]),
        Merchant(args["merchant_id"], args["merchant_name"], args["mcc"]),
        instruction=args["instruction"],
    )
    text = f"{result.status}: {', '.join(result.reason_codes) or 'ok'}"
    return {"content": [{"type": "text", "text": text}]}


server = create_sdk_mcp_server(name="payments", tools=[pay])
