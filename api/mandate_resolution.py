"""Which Mandate a Decision or Intent request means (#376). A request names it by id, or by
the company's own ref for the Payer, from which the server picks the one active Mandate
that fits. It never guesses between two: ADR-0042."""

from datetime import datetime

from api.errors import ApiError
from core.domain.mandates import MandateId
from core.domain.parties import AgentId
from core.ports import TenantTransaction

SHOWN = 5  # candidates listed in an ambiguity answer


def resolve_mandate(
    tx: TenantTransaction,
    mandate_id: MandateId | None,
    payer_ref: str | None,
    agent_id: AgentId,
    currency: str,
    now: datetime,
) -> MandateId:
    """The Mandate id the request means. Given an id, that id (the caller checks it
    exists). Given a ref, the single Mandate of that Payer that is active at `now`, lists
    `agent_id` and is in `currency`: 404 if none, 409 listing candidates if several."""
    if mandate_id is not None:
        return mandate_id
    if payer_ref is None:  # the request models refuse this; kept so a caller can't skip it
        raise ApiError(422, "VALIDATION_FAILED", "Send mandate_id or payer_ref.")
    found = tx.fitting_mandates(payer_ref, agent_id, currency, now, SHOWN + 1)
    if not found:
        raise ApiError(
            404,
            "MANDATE_NOT_FOUND",
            f"No active {currency} Mandate for payer_ref {payer_ref!r} that lists Agent "
            f"{agent_id}.",
        )
    if len(found) > 1:
        ids = ", ".join(m.mandate_id for m in found[:SHOWN])
        more = ", and more" if len(found) > SHOWN else ""
        raise ApiError(
            409,
            "MANDATE_AMBIGUOUS",
            f"More than one active Mandate fits payer_ref {payer_ref!r}: {ids}{more}. "
            "Send mandate_id.",
        )
    return found[0].mandate_id
