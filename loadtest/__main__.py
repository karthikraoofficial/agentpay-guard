"""Load-test POST /v1/decisions on the local stack (#349):

    uv run python -m loadtest [--base-url http://127.0.0.1:8000] [--rate 500]
        [--duration 60] [--warmup 10] [--tenants 50] [--mandates <n>]
        [--single-tenant-ceiling [--ceiling-steps 5,10,20,...] [--ceiling-step-seconds 10]]

Makes its own load Tenants with test keys (through the admin command, so `.env` must name
the database the API uses), sets each up over HTTP, then sends Decisions open-loop at
`--rate` a second, spread over the Tenants' Mandates. Prints the setup, p50/p95/p99, the
rate achieved, errors and outcomes. Exit 0 when p95 is under 150 ms with no errors, the rate
was sent, every load Tenant's Audit chain verifies and a sample of its Decisions replays
identical; 1 otherwise. With `--single-tenant-ceiling`, it then ramps one more load Tenant
up step by step and reports the highest rate it holds, which never changes the exit code.
Only a loopback base URL is accepted. Never run it against the hosted demo."""

import argparse
import asyncio
import itertools
import os
import platform
import secrets
import subprocess
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime

import httpx

from loadtest.ceiling import (
    DEFAULT_STEP_SECONDS,
    DEFAULT_STEPS,
    STEP_WARMUP_SECONDS,
    CeilingResult,
    ceiling_mandates,
    describe,
    ramp,
)
from loadtest.integrity import Sampler, check_integrity
from loadtest.report import (
    DEFAULT_DB_POOL,
    README,
    REPORT,
    REPORT_MD,
    Ceiling,
    CeilingStep,
    LoadReport,
    Run,
    RunSetup,
    load_report,
    merge,
    stale,
    write,
)
from loadtest.runner import (
    BUDGET_MS,
    LoadResult,
    check_local,
    run_open_loop,
    summarise,
    verdict,
)
from loadtest.targets import (
    Target,
    TenantFactory,
    admin_tenant,
    decision_body,
    mandates_needed,
    set_up,
)

Out = Callable[[str], None]
Answer = tuple[int, str | None]


async def load(
    base_url: str,
    *,
    rate: float,
    duration: float,
    warmup: float,
    tenants: int,
    mandates: int | None,
    make_tenant: TenantFactory,
    out: Out,
    budget_ms: float = BUDGET_MS,
    ceiling_steps: Sequence[float] | None = None,
    ceiling_step_seconds: float = DEFAULT_STEP_SECONDS,
    setup: RunSetup | None = None,
    record: Callable[[Run], None] | None = None,
) -> int:
    check_local(base_url)
    run_id = secrets.token_hex(4)
    if mandates is None:
        mandates = mandates_needed(rate, warmup + duration, tenants)
    made = [make_tenant(f"load-{run_id}-{n}") for n in range(tenants)]
    alone = make_tenant(f"load-{run_id}-ceiling") if ceiling_steps else None
    limits = httpx.Limits(max_connections=2_000, max_keepalive_connections=2_000)
    async with httpx.AsyncClient(base_url=base_url, timeout=30, limits=limits) as client:
        targets = await set_up(client, made, mandates)
        alone_targets: list[Target] = []
        if alone is not None and ceiling_steps:
            needed = ceiling_mandates(ceiling_steps, ceiling_step_seconds, STEP_WARMUP_SECONDS)
            alone_targets = await set_up(client, [alone], needed)
        packs: set[str] = set()
        reasons: Counter[str] = Counter()
        sampler = Sampler()

        def sender(on: list[Target], prefix: str) -> Callable[[int], Awaitable[Answer]]:
            async def send(i: int) -> Answer:
                target = on[i % len(on)]
                response = await client.post(
                    "/v1/decisions",
                    headers={
                        "Authorization": f"Bearer {target.tenant.agent_key}",
                        "Idempotency-Key": f"{prefix}-{i}",
                    },
                    json=decision_body(target, i),
                )
                if not response.is_success:
                    return response.status_code, None
                body = response.json()
                pack = body.get("policy_pack") or {}
                packs.add(f"{pack.get('id', '?')}@{pack.get('version', '?')}")
                if prefix == f"load-{run_id}":  # the main run's mix only
                    reasons.update(body.get("reason_codes") or ())
                sampler.offer(target.tenant, body.get("audit_record_id"))
                return response.status_code, body.get("outcome")

            return send

        samples = await run_open_loop(
            sender(targets, f"load-{run_id}"), rate=rate, duration=duration, warmup=warmup
        )
        ceiling: CeilingResult | None = None
        if alone is not None and ceiling_steps:

            async def step(at: float) -> LoadResult:
                done = await run_open_loop(
                    sender(alone_targets, f"load-{run_id}-ceiling-{at:g}"),
                    rate=at,
                    duration=ceiling_step_seconds,
                    warmup=STEP_WARMUP_SECONDS,
                )
                return summarise(done, target_rate=at)

            ceiling = await ramp(step, ceiling_steps, budget_ms=budget_ms)
        checked = made if alone is None else [*made, alone]
        integrity = await check_integrity(client, checked, sampler.samples)
    result = summarise(samples, target_rate=rate)
    out(
        f"setup: {tenants} Tenant(s) x {mandates} Mandate(s), {rate:g}/s for {duration:g} s "
        f"after a {warmup:g} s warm-up, Policy pack {', '.join(sorted(packs)) or '?'}, "
        "Signals as the pack runs them, no Intent check cited (no model reached)"
    )
    out(
        f"POST /v1/decisions: n={result.count} achieved={result.achieved_rate:.1f}/s "
        f"p50={result.p50_ms:.1f}ms p95={result.p95_ms:.1f}ms p99={result.p99_ms:.1f}ms "
        f"errors={result.errors}"
    )
    out("outcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(result.outcomes.items())))
    failed = Counter(
        "no answer" if s.status is None else str(s.status) for s in samples if not s.ok
    )
    if failed:
        out("errors: " + ", ".join(f"{k}={v}" for k, v in failed.most_common()))
    out("reason codes: " + (", ".join(f"{k}={v}" for k, v in reasons.most_common()) or "none"))
    out(
        f"integrity: {integrity.chains_checked} Audit chain(s) verified "
        f"({integrity.records} records), {integrity.replays_checked} Decision(s) replayed"
    )
    if ceiling is not None:
        for line in describe(ceiling):
            out(line)
    problems = verdict(result, budget_ms=budget_ms) + integrity.problems
    for problem in problems:
        out(f"FAIL: {problem}")
    if not problems:
        out(
            f"PASS: p95 under {budget_ms:g} ms at {rate:g}/s with no errors; every chain "
            "clean and every replay identical"
        )
    if record is not None and setup is not None:
        record(
            Run(
                date=setup.date,
                commit=setup.commit,
                policy_pack=", ".join(sorted(packs)) or "?",
                tenants=tenants,
                mandates_per_tenant=mandates,
                rate=rate,
                duration_s=duration,
                warmup_s=warmup,
                api_workers=setup.api_workers,
                db_pool=setup.db_pool,
                host_cpus=setup.host_cpus,
                host=setup.host,
                signals="Signals as the pack runs them, no Intent check cited (no model reached)",
                count=result.count,
                achieved_rate=round(result.achieved_rate, 1),
                p50_ms=round(result.p50_ms, 1),
                p95_ms=round(result.p95_ms, 1),
                p99_ms=round(result.p99_ms, 1),
                errors=result.errors,
                outcomes=dict(sorted(result.outcomes.items())),
                integrity=(
                    f"{integrity.chains_checked} Audit chain(s) verified ({integrity.records} "
                    f"records), {integrity.replays_checked} Decision(s) replayed"
                ),
                problems=problems,
                ceiling=None
                if ceiling is None
                else Ceiling(
                    highest_held=ceiling.ceiling,
                    steps=[
                        CeilingStep(
                            rate=s.target_rate,
                            p95_ms=round(s.p95_ms, 1),
                            achieved_rate=round(s.achieved_rate, 1),
                            errors=s.errors,
                        )
                        for s in ceiling.steps
                    ],
                ),
            )
        )
    return 1 if problems else 0


def _rates(value: str) -> tuple[float, ...]:
    try:
        rates = tuple(float(v) for v in value.split(",") if v.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"rates must be numbers: {value}") from exc
    if not rates or any(b <= a for a, b in itertools.pairwise(rates)):
        raise argparse.ArgumentTypeError(f"rates must be increasing: {value}")
    return rates


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m loadtest", description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--rate", type=float, default=500)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--warmup", type=float, default=10)
    parser.add_argument("--tenants", type=int, default=50)
    parser.add_argument(
        "--mandates",
        type=int,
        default=None,
        help="Mandates per Tenant (default: enough that Velocity doesn't step them up)",
    )
    parser.add_argument(
        "--single-tenant-ceiling",
        action="store_true",
        help="then ramp one more Tenant up and report the highest rate it holds (no pass/fail)",
    )
    parser.add_argument(
        "--ceiling-steps",
        type=_rates,
        default=DEFAULT_STEPS,
        help="the ramp's rates, increasing, comma-separated (default: 5,10,20,40,80,160,320)",
    )
    parser.add_argument("--ceiling-step-seconds", type=float, default=DEFAULT_STEP_SECONDS)
    parser.add_argument(
        "--write-report",
        action="store_true",
        help="add this run to loadtest/report.json and rebuild report.md and the README line",
    )
    parser.add_argument(
        "--api-workers",
        type=int,
        help="how many API workers the API under test runs (WEB_CONCURRENCY); "
        "recorded in the report, so required with --write-report",
    )
    parser.add_argument(
        "--db-pool",
        default=DEFAULT_DB_POOL,
        help="the API's database pool, as the report should say it",
    )
    args = parser.parse_args(argv)
    if args.write_report and args.api_workers is None:
        parser.error("--write-report needs --api-workers")
    try:
        check_local(args.base_url)
    except ValueError as exc:
        print(exc)
        return 2
    runs: list[Run] = []
    code = asyncio.run(
        load(
            args.base_url,
            rate=args.rate,
            duration=args.duration,
            warmup=args.warmup,
            tenants=args.tenants,
            mandates=args.mandates,
            make_tenant=admin_tenant,
            out=print,
            ceiling_steps=args.ceiling_steps if args.single_tenant_ceiling else None,
            ceiling_step_seconds=args.ceiling_step_seconds,
            setup=RunSetup(
                date=datetime.now(UTC).date().isoformat(),
                commit=_commit(),
                host_cpus=os.cpu_count() or 0,
                host=f"{platform.system()} {platform.release()} with Docker",
                api_workers=args.api_workers or 0,
                db_pool=args.db_pool,
            ),
            record=runs.append,
        )
    )
    if args.write_report and runs:
        report: LoadReport = merge(load_report(), runs[0])
        write(report)
        print(f"wrote {REPORT}, {REPORT_MD} and the README line ({len(report.runs)} run(s))")
        stale_now = stale(report, REPORT, REPORT_MD, README)
        if stale_now:  # can't happen unless a write failed half way
            print("still stale: " + ", ".join(stale_now))
            return 1
    return code


def _commit() -> str:
    """The short commit the runner was started from, or `unknown` outside a clone."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip() or "unknown"


if __name__ == "__main__":
    raise SystemExit(main())
