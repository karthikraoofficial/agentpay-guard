"""After the load: proof that it broke nothing (#351). Every load Tenant's Audit chain must
verify, and a sample of the Decisions the run made must replay byte-identical, through
the same endpoints a Tenant's back end would call (`GET /v1/audit-chain/verify` and
`GET /v1/audit-records/{id}/replay`, which need the tenant key's `manage` scope)."""

import asyncio
from dataclasses import dataclass, field

import httpx

from loadtest.targets import LoadTenant

# Decisions kept for replay from each load Tenant. At least one, so every Tenant's chain
# is shown to hold Decisions that replay.
REPLAYS_PER_TENANT = 2


@dataclass(frozen=True)
class ReplaySample:
    tenant: LoadTenant
    audit_record_id: str


@dataclass
class IntegrityResult:
    chains_checked: int = 0
    records: int = 0
    replays_checked: int = 0
    problems: list[str] = field(default_factory=list)


class Sampler:
    """Keeps the first `per_tenant` Decisions' Audit records from each Tenant."""

    def __init__(self, per_tenant: int = REPLAYS_PER_TENANT) -> None:
        self.per_tenant = per_tenant
        self._kept: dict[str, list[ReplaySample]] = {}

    def offer(self, tenant: LoadTenant, audit_record_id: str | None) -> None:
        kept = self._kept.setdefault(tenant.name, [])
        if audit_record_id and len(kept) < self.per_tenant:
            kept.append(ReplaySample(tenant, audit_record_id))

    @property
    def samples(self) -> list[ReplaySample]:
        return [s for kept in self._kept.values() for s in kept]


def _manage(tenant: LoadTenant) -> dict[str, str]:
    return {"Authorization": f"Bearer {tenant.tenant_key}"}


async def check_integrity(
    client: httpx.AsyncClient, tenants: list[LoadTenant], sample: list[ReplaySample]
) -> IntegrityResult:
    result = IntegrityResult()

    async def chain(tenant: LoadTenant) -> None:
        response = await client.get("/v1/audit-chain/verify", headers=_manage(tenant))
        if response.status_code != 200:
            result.problems.append(f"{tenant.name}: chain verify answered {response.status_code}")
            return
        body = response.json()
        result.chains_checked += 1
        result.records += int(body["record_count"])
        if not body["clean"]:
            result.problems.append(
                f"{tenant.name}: Audit chain broken at seq {body['first_broken_seq']}"
            )

    async def replay(s: ReplaySample) -> None:
        response = await client.get(
            f"/v1/audit-records/{s.audit_record_id}/replay", headers=_manage(s.tenant)
        )
        if response.status_code != 200:
            result.problems.append(
                f"{s.tenant.name}: replay of {s.audit_record_id} answered {response.status_code}"
            )
            return
        result.replays_checked += 1
        status = response.json()["status"]
        if status != "identical":
            result.problems.append(
                f"{s.tenant.name}: replay of {s.audit_record_id} came back {status}"
            )

    sampled = {s.tenant.name for s in sample}
    for tenant in tenants:
        if tenant.name not in sampled:
            result.problems.append(f"{tenant.name}: no Decision was kept to replay")
    await asyncio.gather(*(chain(t) for t in tenants), *(replay(s) for s in sample))
    return result
