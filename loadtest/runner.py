"""Open-loop load: requests go out on a fixed timetable whatever the answers' speed, and
each one's latency counts from when it was due, not from when it was sent. So a slow server
shows up as latency, never as a lower rate the runner quietly chose (no coordinated
omission). The verdict holds the decision API's budget: p95 under 150 ms, no errors, and
the rate asked for actually sent."""

import asyncio
import ipaddress
import statistics
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

BUDGET_MS = 150.0
# The share of the asked-for rate the runner must actually send for the run to count.
RATE_TOLERANCE = 0.95

# Sends request number i; answers the HTTP status and the Decision's outcome, if any.
Send = Callable[[int], Awaitable[tuple[int, str | None]]]


@dataclass(frozen=True)
class Sample:
    """One request. Times are seconds from the start of the timetable."""

    scheduled: float
    sent: float
    done: float
    status: int | None  # None: no answer (connection error, timeout)
    outcome: str | None

    @property
    def latency_ms(self) -> float:
        return (self.done - self.scheduled) * 1000

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300


class LoadResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    target_rate: float
    count: int
    achieved_rate: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    errors: int
    outcomes: dict[str, int]


async def run_open_loop(
    send: Send, *, rate: float, duration: float, warmup: float = 0.0
) -> list[Sample]:
    """Send `rate` requests a second for `warmup` + `duration` seconds and return the
    samples due after the warm-up. Every request is started on time, however many are
    still waiting for an answer."""
    total = round((warmup + duration) * rate)
    loop = asyncio.get_running_loop()
    start = loop.time()

    async def one(i: int, due: float) -> Sample:
        sent = loop.time() - start
        try:
            status, outcome = await send(i)
        except Exception:
            status, outcome = None, None
        return Sample(due, sent, loop.time() - start, status, outcome)

    tasks: list[asyncio.Task[Sample]] = []
    for i in range(total):
        due = i / rate
        delay = start + due - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(one(i, due)))
    done = await asyncio.gather(*tasks)
    return [s for s in done if s.scheduled >= warmup - 1e-9]


def summarise(samples: list[Sample], *, target_rate: float) -> LoadResult:
    if not samples:
        return LoadResult(
            target_rate=target_rate,
            count=0,
            achieved_rate=0.0,
            p50_ms=0.0,
            p95_ms=0.0,
            p99_ms=0.0,
            errors=0,
            outcomes={},
        )
    latencies = sorted(s.latency_ms for s in samples)
    if len(latencies) > 1:
        cuts = statistics.quantiles(latencies, n=100, method="inclusive")
        p50, p95, p99 = cuts[49], cuts[94], cuts[98]
    else:
        p50 = p95 = p99 = latencies[0]
    sends = sorted(s.sent for s in samples)
    span = sends[-1] - sends[0]
    achieved = (len(sends) - 1) / span if span > 0 else 0.0
    return LoadResult(
        target_rate=target_rate,
        count=len(samples),
        achieved_rate=achieved,
        p50_ms=p50,
        p95_ms=p95,
        p99_ms=p99,
        errors=sum(not s.ok for s in samples),
        outcomes=dict(Counter(s.outcome for s in samples if s.outcome is not None)),
    )


def verdict(
    result: LoadResult, budget_ms: float = BUDGET_MS, tolerance: float = RATE_TOLERANCE
) -> list[str]:
    """What is wrong with the run; empty when it held the target."""
    if result.count == 0:
        return ["nothing was sent"]
    problems = []
    if result.p95_ms >= budget_ms:
        problems.append(f"p95 {result.p95_ms:.1f} ms is not under {budget_ms:g} ms")
    if result.errors:
        problems.append(f"{result.errors} request(s) got an error or no 2xx answer")
    if result.achieved_rate < tolerance * result.target_rate:
        problems.append(
            f"achieved rate {result.achieved_rate:.1f}/s is short of the {result.target_rate:g}/s "
            "asked for: the runner couldn't keep up, so this run says nothing about the server"
        )
    return problems


def check_local(base_url: str) -> None:
    """Refuse any base URL that isn't this machine, so a load run can never reach the
    hosted demo or a production deployment."""
    host = urlsplit(base_url).hostname
    if host == "localhost":
        return
    try:
        if host is not None and ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError(f"load runs go to this machine only (localhost or loopback): {base_url}")
