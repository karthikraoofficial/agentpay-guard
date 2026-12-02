"""The single-Tenant ceiling (#352). A Tenant's Decisions queue on its Audit chain lock
(ADR-0004), so one Tenant can take only so many a second however many the deployment
could. On one load Tenant the rate goes up step by step, and the highest step held (p95
under budget, no errors, the rate actually sent) is the ceiling. The ramp stops at the
first step that isn't held. It is reported beside the main run and never changes the
main run's verdict."""

import itertools
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from loadtest.runner import BUDGET_MS, LoadResult, verdict
from loadtest.targets import DECISIONS_PER_MANDATE

DEFAULT_STEPS: tuple[float, ...] = (5, 10, 20, 40, 80, 160, 320)
DEFAULT_STEP_SECONDS = 10.0
STEP_WARMUP_SECONDS = 1.0

# Runs one step at a rate and reports it.
Step = Callable[[float], Awaitable[LoadResult]]


@dataclass
class CeilingResult:
    steps: list[LoadResult] = field(default_factory=list)
    ceiling: float | None = None  # None: not even the first step was held


async def ramp(step: Step, rates: Sequence[float], budget_ms: float = BUDGET_MS) -> CeilingResult:
    if any(b <= a for a, b in itertools.pairwise(rates)):
        raise ValueError(f"the ceiling's steps must be increasing: {list(rates)}")
    result = CeilingResult()
    for rate in rates:
        answer = await step(rate)
        result.steps.append(answer)
        if verdict(answer, budget_ms=budget_ms):
            break
        result.ceiling = rate
    return result


def ceiling_mandates(rates: Sequence[float], step_seconds: float, warmup: float) -> int:
    """Mandates for the ceiling's Tenant so that even the whole ramp, run to its last
    step, gives no Mandate more than `DECISIONS_PER_MANDATE` Decisions: the ramp fits in
    one Velocity window."""
    decisions = sum(r * (step_seconds + warmup) for r in rates)
    return max(1, math.ceil(decisions / DECISIONS_PER_MANDATE))


def describe(result: CeilingResult) -> list[str]:
    lines = [
        f"  {s.target_rate:g}/s: p95={s.p95_ms:.1f}ms achieved={s.achieved_rate:.1f}/s "
        f"errors={s.errors}"
        for s in result.steps
    ]
    held = "none" if result.ceiling is None else f"{result.ceiling:g}/s"
    return [f"single-Tenant ceiling (no pass or fail): highest step held {held}", *lines]
