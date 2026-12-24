"""Mandate templates: a Tenant's named caps, MCCs, validity and Agents (#382).

A template is never edited. To change one, make a new one under a new name; Mandates already
made from the old one keep the complete terms they were given (ADR-0001). Expanding a
template with a Payer and Consent evidence gives exactly the MandateTerms a full request
would have carried, so every rule about a Mandate is checked in one place.
"""

from datetime import datetime, timedelta
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from core.domain.mandates import (
    ConsentEvidence,
    MandateId,
    MandateTemplateId,
    MandateTerms,
    Mcc,
    _unique,
    check_caps,
)
from core.domain.money import CurrencyCode, Money
from core.domain.parties import AgentId, PayerId, TenantId
from core.domain.rails import RailToken

TemplateName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class MandateTemplate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    template_id: MandateTemplateId
    tenant_id: TenantId
    name: TemplateName
    currency: CurrencyCode
    per_txn_cap: Money
    monthly_cap: Money
    allowed_mccs: Annotated[tuple[Mcc, ...], Field(min_length=1), AfterValidator(_unique)]
    # At most a year, which is the longest a Mandate may last.
    validity_days: Annotated[int, Field(ge=1, le=365, strict=True)]
    allowed_agent_ids: Annotated[tuple[AgentId, ...], Field(min_length=1), AfterValidator(_unique)]
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        check_caps(self.currency, self.per_txn_cap, self.monthly_cap)
        return self

    def terms(
        self,
        *,
        payer_id: PayerId,
        valid_from: datetime,
        consent_evidence: ConsentEvidence,
        rail_token: RailToken | None,
        supersedes: MandateId | None,
    ) -> MandateTerms:
        """The terms a full request with these values would have carried. Raises
        ValidationError if they don't hold together (a Rail token that can't charge the
        template's currency, say)."""
        return MandateTerms(
            payer_id=payer_id,
            allowed_agent_ids=self.allowed_agent_ids,
            currency=self.currency,
            per_txn_cap=self.per_txn_cap,
            monthly_cap=self.monthly_cap,
            allowed_mccs=self.allowed_mccs,
            valid_from=valid_from,
            expires_at=valid_from + timedelta(days=self.validity_days),
            supersedes=supersedes,
            consent_evidence=consent_evidence,
            rail_token=rail_token,
        )
