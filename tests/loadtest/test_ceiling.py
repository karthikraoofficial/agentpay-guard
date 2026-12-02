"""The single-Tenant ceiling (#352): on one load Tenant the rate goes up step by step, and
the highest step held (p95 under budget, no errors, the rate actually sent) is reported.
It stops at the first step over, and has no pass or fail of its own. Against fake steps
standing in for the server."""

import asyncio

import pytest

from loadtest.ceiling import DEFAULT_STEPS, CeilingResult, ceiling_mandates, ramp
from loadtest.runner import LoadResult
from loadtest.targets import DECISIONS_PER_MANDATE


def answered(
    rate: float, p95_ms: float, errors: int = 0, achieved: float | None = None
) -> LoadResult:
    return LoadResult(
        target_rate=rate,
        count=int(rate * 10),
        achieved_rate=rate if achieved is None else achieved,
        p50_ms=p95_ms / 2,
        p95_ms=p95_ms,
        p99_ms=p95_ms * 1.2,
        errors=errors,
        outcomes={"allow": int(rate * 10)},
    )


def run(
    server: dict[float, LoadResult], steps: tuple[float, ...] = (5, 10, 20, 40)
) -> tuple[CeilingResult, list[float]]:
    asked: list[float] = []

    async def step(rate: float) -> LoadResult:
        asked.append(rate)
        return server[rate]

    got = asyncio.run(ramp(step, steps))
    return got, asked


def test_the_highest_step_held_is_the_ceiling_and_the_ramp_stops_at_the_first_over() -> None:
    server = {5: answered(5, 40), 10: answered(10, 90), 20: answered(20, 400), 40: answered(40, 30)}

    got, asked = run(server)

    assert got.ceiling == 10
    assert asked == [5, 10, 20]  # 40 is never tried
    assert [s.target_rate for s in got.steps] == [5, 10, 20]


@pytest.mark.parametrize(
    "bad",
    [answered(20, 50, errors=1), answered(20, 50, achieved=12)],
    ids=["an error", "the rate not sent"],
)
def test_a_step_with_errors_or_short_of_its_rate_is_not_held(bad: LoadResult) -> None:
    got, _ = run({5: answered(5, 40), 10: answered(10, 50), 20: bad})

    assert got.ceiling == 10


def test_none_held_when_the_first_step_is_over() -> None:
    got, asked = run({5: answered(5, 900)})

    assert got.ceiling is None
    assert asked == [5]


def test_every_step_held_reports_the_last() -> None:
    server = {r: answered(r, 20) for r in (5, 10, 20, 40)}

    got, _ = run(server)

    assert got.ceiling == 40


def test_the_steps_must_go_up() -> None:
    with pytest.raises(ValueError, match="increasing"):
        run({}, steps=(10, 5))


def test_enough_mandates_for_the_whole_ramp() -> None:
    mandates = ceiling_mandates(DEFAULT_STEPS, step_seconds=10, warmup=1)

    decisions = sum(r * 11 for r in DEFAULT_STEPS)
    assert decisions / mandates <= DECISIONS_PER_MANDATE
