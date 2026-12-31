"""AgentPay Guard SDK: ask before an Agent pays, and pay only what is allowed."""

__version__ = "0.1.0"  # the one place it is set: the wheel takes it from here

from agentpay_guard.client import Guard
from agentpay_guard.errors import GuardError, KeyTooWideError
from agentpay_guard.models import LineItem, Merchant, Money, PayResult
from agentpay_guard.webhook import WebhookVerificationError, verify_webhook

__all__ = [
    "Guard",
    "GuardError",
    "KeyTooWideError",
    "LineItem",
    "Merchant",
    "Money",
    "PayResult",
    "WebhookVerificationError",
    "__version__",
    "verify_webhook",
]
