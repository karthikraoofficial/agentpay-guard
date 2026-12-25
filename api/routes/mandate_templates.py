"""/v1/mandate-templates: a Tenant's named Mandate terms, made once and used to grant many
Mandates (#382). There is no update route: a template is replaced by making a new one under
a new name, and Mandates already granted keep the terms they were given (ADR-0001)."""

from datetime import datetime

from fastapi import APIRouter, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

from api.deps import ClockDep, IdemKey, ManageTenant, PackDep, StoreDep
from api.errors import ApiError
from api.idempotency import request_hash, run_idempotent
from core.domain.mandate_templates import MandateTemplate, TemplateName
from core.domain.mandates import MandateTemplateId, Mcc
from core.domain.money import CurrencyCode, Money
from core.domain.parties import AgentId, new_id

router = APIRouter(prefix="/v1/mandate-templates", tags=["mandate-templates"])


class TemplateCreate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: TemplateName
    currency: CurrencyCode
    per_txn_cap: Money
    monthly_cap: Money
    allowed_mccs: tuple[Mcc, ...]
    validity_days: int
    allowed_agent_ids: tuple[AgentId, ...]


class TemplateOut(BaseModel):
    template_id: MandateTemplateId
    name: str
    currency: str
    per_txn_cap: Money
    monthly_cap: Money
    allowed_mccs: tuple[str, ...]
    validity_days: int
    allowed_agent_ids: tuple[AgentId, ...]
    created_at: AwareDatetime


class TemplatePage(BaseModel):
    data: list[TemplateOut]


def _out(template: MandateTemplate) -> TemplateOut:
    return TemplateOut.model_validate(template.model_dump(exclude={"tenant_id"}))


@router.post("", status_code=201, response_model=TemplateOut)
def create_template(
    request: Request,
    body: TemplateCreate,
    tenant: ManageTenant,
    store: StoreDep,
    clock: ClockDep,
    pack: PackDep,
    key: IdemKey,
) -> Response:
    if body.currency not in pack.pack.currencies:
        raise ApiError(
            422,
            "VALIDATION_FAILED",
            f"Currency {body.currency} is not supported by the active Policy pack.",
        )

    def write(now: datetime) -> tuple[int, TemplateOut]:
        missing = [a for a in body.allowed_agent_ids if tx.get_agent(a) is None]
        if missing:
            raise ApiError(
                422, "VALIDATION_FAILED", f"No Agent {', '.join(missing)} in this Tenant."
            )
        try:
            template = MandateTemplate(
                **body.model_dump(),
                template_id=MandateTemplateId(new_id("mtp")),
                tenant_id=tenant,
                created_at=now,
            )
        except ValidationError as exc:
            raise ApiError(422, "VALIDATION_FAILED", describe(exc)) from exc
        if not tx.add_mandate_template(template):
            raise ApiError(
                409,
                "TEMPLATE_EXISTS",
                f"A template named {body.name!r} exists. Templates are never edited: use a "
                "new name for new terms.",
            )
        return 201, _out(template)

    with store.transaction(tenant) as tx:
        return run_idempotent(tx, key, request_hash(request, body), clock, write)


@router.get("/{template_id}", response_model=TemplateOut)
def get_template(template_id: str, tenant: ManageTenant, store: StoreDep) -> TemplateOut:
    with store.transaction(tenant) as tx:
        template = tx.get_mandate_template(MandateTemplateId(template_id))
    if template is None:
        raise ApiError(404, "TEMPLATE_NOT_FOUND", f"No Mandate template {template_id}.")
    return _out(template)


@router.get("", response_model=TemplatePage)
def list_templates(tenant: ManageTenant, store: StoreDep) -> TemplatePage:
    with store.transaction(tenant) as tx:
        templates = tx.list_mandate_templates()
    return TemplatePage(data=[_out(t) for t in templates])


def describe(exc: ValidationError) -> str:
    """A validation error as one line naming each field that failed."""
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'request'}: {e['msg']}" for e in exc.errors()
    )
