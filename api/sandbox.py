"""What a request may reach. A sandbox Tenant reaches the mock rail only, whatever else
this deployment reaches, so no sandbox request can make a call to a real rail (#386,
ADR-0045). A live key reaches no rail at all until one is connected for its Tenant (#388,
ADR-0046)."""

from typing import Annotated

from fastapi import Depends, Header

from api.deps import Store, authenticated_key
from api.errors import ApiError
from core.domain.parties import ApiKeyGrant, TenantId, is_live_key
from core.domain.rails import RailName, RailToken
from core.domain.sandbox import SANDBOX_RAILS
from core.settings import Settings


def reachable_rails(store: Store, tenant: TenantId, settings: Settings) -> frozenset[RailName]:
    """The rails this Tenant's Payments may go to."""
    profile = store.tenant_profile(tenant)
    if profile is not None and profile.sandbox:
        return settings.reachable_rails & SANDBOX_RAILS
    return settings.reachable_rails


def refuse_real_rail(store: Store, tenant: TenantId, rail_token: RailToken | None) -> None:
    """A sandbox's Mandate can't name a real rail's token: refused before it is stored."""
    if rail_token is None or rail_token.rail in SANDBOX_RAILS:
        return
    profile = store.tenant_profile(tenant)
    if profile is not None and profile.sandbox:
        raise ApiError(
            409,
            "SANDBOX_MOCK_RAIL_ONLY",
            f"A sandbox Tenant pays on the mock rail only, not {rail_token.rail}.",
        )


def signed_with_live_key(
    _grant: Annotated[ApiKeyGrant, Depends(authenticated_key)],
    authorization: Annotated[str | None, Header()] = None,
) -> bool:
    """Whether the request was signed with a live key. After authentication, so a key that
    merely looks live is a 401."""
    scheme, _, key = (authorization or "").partition(" ")
    return scheme == "Bearer" and is_live_key(key)


LiveKey = Annotated[bool, Depends(signed_with_live_key)]


def refuse_live_key(live: bool) -> None:
    """No live rail is connected for any Tenant yet, and this deployment reaches only the
    mock and Razorpay test rails: a live key's payment or refund would move pretend money
    under a live label. Refused before anything is read or written, so the Decision stays
    free to be paid with a test key."""
    if live:
        raise ApiError(
            409,
            "TENANT_RAIL_NOT_CONNECTED",
            "Live keys move no money until a live rail is connected for this Tenant.",
        )
