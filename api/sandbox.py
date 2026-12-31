"""What a sandbox Tenant may reach (#386, ADR-0045): the mock rail only, whatever else this
deployment reaches, so no sandbox request can make a call to a real rail."""

from api.deps import Store
from api.errors import ApiError
from core.domain.parties import TenantId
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
