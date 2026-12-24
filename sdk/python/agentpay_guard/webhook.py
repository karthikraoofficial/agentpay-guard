"""Verify a signed AgentPay Guard webhook.

    X-AgentPay-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">

Verify the RAW request body, byte for byte, before parsing it: a re-serialised body won't match.
"""

import hashlib
import hmac
import json
import time
from typing import Any


class WebhookVerificationError(Exception):
    """The signature is missing, malformed, wrong, or too old."""


def verify_webhook(
    raw_body: bytes,
    signature_header: str,
    secret: str,
    tolerance: int = 300,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Check `signature_header` against `raw_body` and return the parsed event.

    Raises WebhookVerificationError if the signature doesn't match (a wrong secret or a
    tampered body) or its timestamp is more than `tolerance` seconds from now (a replay).
    """
    parts = dict(p.strip().split("=", 1) for p in signature_header.split(",") if "=" in p)
    try:
        sent_at = int(parts["t"])
        claimed = parts["v1"]
    except (KeyError, ValueError):
        raise WebhookVerificationError("the signature header is malformed") from None
    expected = hmac.new(secret.encode(), f"{sent_at}.".encode() + raw_body, hashlib.sha256)
    if not hmac.compare_digest(expected.hexdigest(), claimed):
        raise WebhookVerificationError("the signature doesn't match the body")
    if abs((time.time() if now is None else now) - sent_at) > tolerance:
        raise WebhookVerificationError("the signature is too old (or from the future)")
    try:
        event = json.loads(raw_body)
    except ValueError:
        raise WebhookVerificationError("the body isn't JSON") from None
    if not isinstance(event, dict):
        raise WebhookVerificationError("the body isn't a JSON object")
    return event
