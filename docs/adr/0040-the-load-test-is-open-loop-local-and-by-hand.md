# The load test is open-loop, local and by hand, and its report is committed

The go-live checklist asks for the decision API at a stated throughput with p95 under 150 ms. Until #349 the budget had only been measured one request at a time, with the test client and the app in one process (#353).

**The target** is 500 Decisions/s in total over about 50 Tenants, p95 under 150 ms, no errors, and every load Tenant's Audit chain clean with a sample of its Decisions replayed byte for byte. A single Tenant's ceiling is measured apart and has no target: Decisions in one Tenant queue on its chain lock (ADR-0004), so it is a property to know, not a bar to pass.

**Open loop.** The runner sends on a fixed timetable whatever the answers' speed, and counts each request's latency from when it was due. A slow server then shows as latency and never as a lower rate the runner quietly chose, which closed-loop tools hide (coordinated omission). The achieved rate is checked too: a run that couldn't send the asked-for rate fails.

**Local only.** The runner refuses any base URL that isn't loopback and makes its Tenants with test keys. It never loads the hosted demo, a production deployment or a real rail.

**By hand, never in CI.** A throughput number depends on the machine, so a CI runner's would say little and flake often, and a load test costs minutes of the whole machine. CI runs the runner's own pieces (rate control, percentiles, the verdict, the report) and a tiny smoke run. The real run is by hand before a release.

**The report is committed.** `loadtest/report.json` holds each real run with its setup (commit, Policy pack, Tenants, Mandates, API workers, database pool, CPUs, duration), `loadtest/report.md` renders it, and the README's throughput line is generated from it. A test fails when any of the three differs from what the JSON renders, as the Eval report does. A run with the same rate, Tenants and API workers replaces the older one, so a sweep over rates builds the report one invocation at a time.

**The bar is not lowered to fit the machine.** If 500/s isn't held, the report keeps the failed 500/s run beside the highest rate that was, and the README says both.

## Considered Options

- **Run it in CI.** Rejected above: shared runners give numbers nobody can compare.
- **A closed-loop tool such as `wrk` or `locust`.** Simpler, but it slows its senders when the server slows, so p95 flatters the server exactly when it matters.
- **Load the hosted demo.** It is one Always Free VM that real visitors use (ADR-0021).

## Consequences

- The numbers in the README are of one laptop at one time. Re-run and `--write-report` after a change that should move them, and read the trend, not one run: the host's CPU swings by about 30% between runs.
- A new load run needs `--api-workers` because the runner can't see how the API was started.
