"""Key introspection (any key can read its own non-secret details, #244) and revocation
(#375)."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Header
from pydantic import BaseModel

from api.deps import ClockDep, ManageTenant, StoreDep, Tenant, bearer_key_hash
from api.errors import ApiError
from core.domain.parties import ApiKeyScope

router = APIRouter(prefix="/v1/api-keys", tags=["api-keys"])


class ApiKeySelfOut(BaseModel):
    tenant_id: str
    key_prefix: str
    scopes: list[ApiKeyScope]
    agent_id: str | None
    created_at: datetime


@router.get("/self", response_model=ApiKeySelfOut)
def get_own_key(
    tenant: Tenant,
    store: StoreDep,
    authorization: Annotated[str | None, Header()] = None,
) -> ApiKeySelfOut:
    """The key that signed this request: its prefix, scopes and when it was made. Never
    the secret or its hash. Works with a key of any scope (ADR-0011)."""
    details = store.api_key_details(tenant, bearer_key_hash(authorization))
    if details is None:  # revoked between authentication and this read
        raise ApiError(401, "UNAUTHENTICATED", "Send a valid API key as `Authorization: Bearer`.")
    return ApiKeySelfOut(
        tenant_id=details.tenant_id,
        key_prefix=details.key_prefix,
        scopes=sorted(details.scopes),
        agent_id=details.agent_id,
        created_at=details.created_at,
    )


class ApiKeyRevoked(BaseModel):
    key_prefix: str
    revoked_at: datetime


@router.post("/{key_prefix}/revoke", response_model=ApiKeyRevoked)
def revoke_key(
    key_prefix: str, tenant: ManageTenant, store: StoreDep, clock: ClockDep
) -> ApiKeyRevoked:
    """Revoke one of the Tenant's keys, by the prefix `GET /v1/api-keys/self` shows. The key
    stops working at once. Revoking again answers the same, so a retry is safe; a key may
    revoke itself. Only the key's own Tenant can reach it (#375)."""
    now = clock.now()
    result = store.revoke_api_key(tenant, key_prefix, now)
    if result == "not_found":
        raise ApiError(404, "API_KEY_NOT_FOUND", f"No API key with prefix {key_prefix}.")
    if result == "ambiguous":
        raise ApiError(409, "API_KEY_AMBIGUOUS", f"More than one key has prefix {key_prefix}.")
    return ApiKeyRevoked(key_prefix=result.key_prefix, revoked_at=result.revoked_at or now)
