"""Sending Tenant webhook events (see core/domain/webhooks.py for the signature scheme).

The outbox relay hands each Tenant webhook event here. Delivery is at least once: a Tenant
dedupes by the event id, which is in the body and the `X-AgentPay-Event-Id` header.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from core.domain.webhooks import (
    EVENT_ID_HEADER,
    PING_EVENT_TYPE,
    SIGNATURE_HEADER,
    WebhookEndpoint,
    body,
    signature,
)
from core.ports import Clock, DomainEvent, SecretBox, UnitOfWork, WebhookSender


class WebhookRefused(Exception):
    """The endpoint answered, but not with a 2xx."""


@dataclass(frozen=True)
class TenantWebhooks:
    store: UnitOfWork
    box: SecretBox
    sender: WebhookSender
    clock: Clock

    def deliver(self, event: DomainEvent) -> bool:
        """Send the event to its Tenant's endpoint. False when the Tenant has none, so
        nothing is sent. Raises `WebhookUnreachable` or `WebhookRefused` on a failed send."""
        with self.store.transaction(event.tenant_id) as tx:
            endpoint = tx.get_webhook_endpoint()
        if endpoint is None:
            return False
        status = self._post(
            endpoint, event.event_id, event.event_type, event.occurred_at, event.payload
        )
        if not 200 <= status < 300:
            raise WebhookRefused(f"HTTP {status}")
        return True

    def ping(self, endpoint: WebhookEndpoint, event_id: str) -> int:
        """Send one `ping` straight to `endpoint`, signed as any event is, and return the
        HTTP status it answered. Raises `WebhookUnreachable`, and `RuntimeError` when the
        signing secret can't be decrypted. Nothing is stored and nothing is retried."""
        return self._post(endpoint, event_id, PING_EVENT_TYPE, self.clock.now(), {})

    def _post(
        self,
        endpoint: WebhookEndpoint,
        event_id: str,
        event_type: str,
        occurred_at: datetime,
        data: Mapping[str, object],
    ) -> int:
        raw = body(event_id, event_type, occurred_at, data)
        signed = signature(
            self.box.decrypt(endpoint.secret_ciphertext), int(self.clock.now().timestamp()), raw
        )
        return self.sender.post(
            endpoint.url,
            raw,
            {
                "Content-Type": "application/json",
                SIGNATURE_HEADER: signed,
                EVENT_ID_HEADER: event_id,
            },
        )
