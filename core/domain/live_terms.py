"""The live terms a Tenant's owner accepts before minting a live key (#388, ADR-0046).

Each version's text is fixed once released, like a Policy pack: new terms are a new version,
and a test pins the hash of every released one. An acceptance records the version, the
hash of the text accepted, who accepted it and when. Acceptances are only ever added.
"""

import hashlib

from pydantic import AwareDatetime, BaseModel, ConfigDict

from core.domain.console import ConsoleUserId, Email
from core.domain.parties import TenantId

LIVE_TERMS: dict[str, str] = {
    "1": (
        "AgentPay Guard live keys: terms, version 1\n"
        "\n"
        "1. Consent. For every Mandate you grant, you attest that the Payer agreed to its "
        "terms, and you keep the record of how and when. AgentPay Guard records your "
        "attestation and does not verify it (ADR-0005).\n"
        "2. Liability. If an attestation is false, or a Payer did not agree, the loss is "
        "yours. AgentPay Guard is responsible for deciding correctly against the Mandate "
        "terms you gave it.\n"
        "3. Your Agents. Payments your Agents ask for under your keys are yours. Keep your "
        "keys secret, bind each Agent's key to that Agent, and revoke a key you think is "
        "exposed.\n"
        "4. No rail yet. A live key decides, but moves no money until a live rail is "
        "connected for your Tenant; until then every payment or refund made with it is "
        "refused.\n"
    ),
}
LIVE_TERMS_VERSION = "1"  # the version an owner accepts now


def terms_hash(version: str) -> str:
    return "sha256:" + hashlib.sha256(LIVE_TERMS[version].encode()).hexdigest()


class LiveTermsAcceptance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: TenantId
    version: str
    terms_hash: str
    user_id: ConsoleUserId
    email: Email
    accepted_at: AwareDatetime
