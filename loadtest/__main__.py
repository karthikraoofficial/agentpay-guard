"""Load-test POST /v1/decisions on the local stack (#349):

    uv run python -m loadtest [--base-url http://127.0.0.1:8000] [--rate 500]
        [--duration 60] [--warmup 10] [--tenants 50] [--mandates <n>]

Makes its own load Tenants with test keys (through the admin command, so `.env` must name
the database the API uses), sets each up over HTTP, then sends Decisions open-loop at
`--rate` a second, spread over the Tenants' Mandates. Prints the setup, p50/p95/p99, the
rate achieved, errors and outcomes. Exit 0 when p95 is under 150 ms with no errors, the rate
was sent, every load Tenant's Audit chain verifies and a sample of its Decisions replays
identical; 1 otherwise. Only a loopback base URL is accepted. Never run it against the
hosted demo."""

import argparse
import asyncio
import secrets
from collections import Counter
from collections.abc import Callable

import httpx

from loadtest.integrity import Sampler, check_integrity
from loadtest.runner import BUDGET_MS, check_local, run_open_loop, summarise, verdict
from loadtest.targets import (
    TenantFactory,
    admin_tenant,
    decision_body,
    mandates_needed,
    set_up,
)

Out = Callable[[str], None]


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
) -> int:
    check_local(base_url)
    run_id = secrets.token_hex(4)
    if mandates is None:
        mandates = mandates_needed(rate, warmup + duration, tenants)
    made = [make_tenant(f"load-{run_id}-{n}") for n in range(tenants)]
    limits = httpx.Limits(max_connections=2_000, max_keepalive_connections=2_000)
    async with httpx.AsyncClient(base_url=base_url, timeout=30, limits=limits) as client:
        targets = await set_up(client, made, mandates)
        packs: set[str] = set()
        reasons: Counter[str] = Counter()
        sampler = Sampler()

        async def send(i: int) -> tuple[int, str | None]:
            target = targets[i % len(targets)]
            response = await client.post(
                "/v1/decisions",
                headers={
                    "Authorization": f"Bearer {target.tenant.agent_key}",
                    "Idempotency-Key": f"load-{run_id}-{i}",
                },
                json=decision_body(target, i),
            )
            if not response.is_success:
                return response.status_code, None
            body = response.json()
            pack = body.get("policy_pack") or {}
            packs.add(f"{pack.get('id', '?')}@{pack.get('version', '?')}")
            reasons.update(body.get("reason_codes") or ())
            sampler.offer(target.tenant, body.get("audit_record_id"))
            return response.status_code, body.get("outcome")

        samples = await run_open_loop(send, rate=rate, duration=duration, warmup=warmup)
        integrity = await check_integrity(client, made, sampler.samples)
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
    problems = verdict(result, budget_ms=budget_ms) + integrity.problems
    for problem in problems:
        out(f"FAIL: {problem}")
    if not problems:
        out(
            f"PASS: p95 under {budget_ms:g} ms at {rate:g}/s with no errors; every chain "
            "clean and every replay identical"
        )
    return 1 if problems else 0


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
    args = parser.parse_args(argv)
    try:
        check_local(args.base_url)
    except ValueError as exc:
        print(exc)
        return 2
    return asyncio.run(
        load(
            args.base_url,
            rate=args.rate,
            duration=args.duration,
            warmup=args.warmup,
            tenants=args.tenants,
            mandates=args.mandates,
            make_tenant=admin_tenant,
            out=print,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
