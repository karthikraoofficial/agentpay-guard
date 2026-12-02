"""The load runner's own pieces (#350): the open-loop timetable, the numbers it reports and
its verdict, and the guard that keeps it off anything but this machine. A bug here could
fake a pass, so these run in the ordinary suite, against fake senders."""

import asyncio

import pytest

from loadtest.runner import (
    BUDGET_MS,
    LoadResult,
    Sample,
    check_local,
    run_open_loop,
    summarise,
    verdict,
)
from loadtest.targets import DECISIONS_PER_MANDATE, VELOCITY_WINDOW_SECONDS, mandates_needed


def samples(latencies_ms: list[float], *, rate: float = 100, status: int = 200) -> list[Sample]:
    """Samples sent exactly on a `rate` timetable, each answered after its latency."""
    return [
        Sample(
            scheduled=i / rate,
            sent=i / rate,
            done=i / rate + ms / 1000,
            status=status,
            outcome="allow",
        )
        for i, ms in enumerate(latencies_ms)
    ]


def result(**changes: object) -> LoadResult:
    base = summarise(samples([20.0] * 1000), target_rate=100)
    return base.model_copy(update=changes)


def test_summarise_reports_percentiles_rate_errors_and_outcomes() -> None:
    got = summarise(
        samples([10.0] * 90 + [200.0] * 10) + samples([5.0], status=503), target_rate=100
    )

    assert got.count == 101
    assert got.p50_ms == pytest.approx(10.0)
    assert got.p99_ms == pytest.approx(200.0)
    assert got.errors == 1
    assert got.outcomes == {"allow": 101}
    assert got.achieved_rate == pytest.approx(100, rel=0.02)


def test_a_clean_result_passes() -> None:
    assert verdict(result()) == []


def test_p95_at_or_over_the_budget_fails() -> None:
    [problem] = verdict(result(p95_ms=BUDGET_MS))
    assert "p95" in problem


def test_any_error_fails() -> None:
    [problem] = verdict(result(errors=1))
    assert "error" in problem


def test_a_short_achieved_rate_fails() -> None:
    [problem] = verdict(result(achieved_rate=90.0))
    assert "rate" in problem


def test_nothing_sent_fails() -> None:
    assert verdict(summarise([], target_rate=100))


@pytest.mark.parametrize(
    "url",
    ["http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000", "http://127.0.0.2"],
)
def test_a_loopback_url_is_accepted(url: str) -> None:
    check_local(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://api.129-159-239-74.sslip.io",
        "http://10.0.0.5:8000",
        "http://example.com",
        "http://localhost.example.com",
        "not a url",
    ],
)
def test_any_other_url_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match="local"):
        check_local(url)


def test_a_slow_server_shows_as_latency_not_as_a_lower_rate() -> None:
    async def slow(i: int) -> tuple[int, str]:
        await asyncio.sleep(0.3)
        return 200, "allow"

    got = summarise(asyncio.run(run_open_loop(slow, rate=100, duration=0.5)), target_rate=100)

    assert got.count == 50
    assert got.p50_ms >= 300
    assert got.achieved_rate == pytest.approx(100, rel=0.1)


def test_latency_counts_from_the_scheduled_time_not_the_send() -> None:
    async def instant(i: int) -> tuple[int, str]:
        return 200, "allow"

    [sample] = asyncio.run(run_open_loop(instant, rate=10, duration=0.1))

    assert sample.latency_ms == pytest.approx((sample.done - sample.scheduled) * 1000)
    assert sample.sent >= sample.scheduled


def test_the_warm_up_is_left_out() -> None:
    sent: list[int] = []

    async def record(i: int) -> tuple[int, str]:
        sent.append(i)
        return 200, "allow"

    got = asyncio.run(run_open_loop(record, rate=100, duration=0.2, warmup=0.1))

    assert len(sent) == 30
    assert len(got) == 20
    assert min(s.scheduled for s in got) >= 0.1 - 1e-9


def test_a_send_that_raises_is_an_error() -> None:
    async def broken(i: int) -> tuple[int, str]:
        raise ConnectionError("refused")

    got = summarise(asyncio.run(run_open_loop(broken, rate=50, duration=0.1)), target_rate=50)

    assert got.errors == got.count == 5


@pytest.mark.parametrize(
    ("rate", "seconds", "tenants", "per_tenant"),
    [(500, 70, 50, 175), (500, 900, 50, 1500), (1, 1, 10, 1)],
)
def test_enough_mandates_that_velocity_never_steps_them_up(
    rate: float, seconds: float, tenants: int, per_tenant: int
) -> None:
    assert mandates_needed(rate, seconds, tenants) == per_tenant
    in_window = rate * min(seconds, VELOCITY_WINDOW_SECONDS)
    assert in_window / (tenants * per_tenant) <= DECISIONS_PER_MANDATE
