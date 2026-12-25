"""`pay` as a tool for the OpenAI Agents SDK.

    uv add agentpay-guard-sdk openai-agents
"""

import os

from agents import Agent, function_tool

from agentpay_guard import Guard, Merchant, Money

guard = Guard(os.environ["AGENTPAY_API_KEY"], os.environ["AGENTPAY_API_URL"])


@function_tool
def pay(
    payer_ref: str,
    minor: int,
    currency: str,
    merchant_id: str,
    merchant_name: str,
    mcc: str,
    instruction: str,
) -> str:
    """Pay a merchant for the Payer, if AgentPay Guard allows it."""
    result = guard.pay(
        payer_ref,
        Money(minor, currency),
        Merchant(merchant_id, merchant_name, mcc),
        instruction=instruction,
    )
    return f"{result.status}: {', '.join(result.reason_codes) or 'ok'}"


shopper = Agent(name="Shopper", instructions="Buy what the user asks, using `pay`.", tools=[pay])
