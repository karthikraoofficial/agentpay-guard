"""The Load report (#353): runs merge by their setup, and the committed JSON, Markdown and
README line always agree, so the throughput the docs state is the one measured."""

from pathlib import Path

import pytest

from loadtest.__main__ import main
from loadtest.report import (
    END,
    README,
    REPORT,
    REPORT_MD,
    START,
    Ceiling,
    CeilingStep,
    LoadReport,
    Run,
    highest_held,
    load_report,
    merge,
    readme_line,
    render_json,
    render_markdown,
    splice,
    stale,
    write,
)


def _run(rate: float, *, workers: int = 4, problems: list[str] | None = None, **kw: object) -> Run:
    base: dict[str, object] = {
        "date": "2026-12-24",
        "commit": "abc1234",
        "policy_pack": "default@1.5.0",
        "tenants": 50,
        "mandates_per_tenant": 20,
        "rate": rate,
        "duration_s": 30.0,
        "warmup_s": 5.0,
        "api_workers": workers,
        "db_pool": "default",
        "host_cpus": 12,
        "host": "Windows 11 with Docker",
        "signals": "Signals as the pack runs them",
        "count": 1000,
        "achieved_rate": rate,
        "p50_ms": 30.0,
        "p95_ms": 60.0 if not problems else 9_000.0,
        "p99_ms": 80.0,
        "errors": 0,
        "outcomes": {"allow": 800, "step_up": 200},
        "integrity": "50 Audit chain(s) verified",
        "problems": problems or [],
    }
    return Run.model_validate({**base, **kw})


FAILED = ["p95 9000.0 ms is not under 150 ms"]


def test_a_run_with_the_same_setup_replaces_the_older_one_and_runs_are_listed_by_rate() -> None:
    report = merge(merge(merge(None, _run(80)), _run(60)), _run(80, p50_ms=99.0))

    assert [r.rate for r in report.runs] == [60, 80]
    assert report.runs[1].p50_ms == 99.0


def test_the_same_rate_with_other_workers_is_a_different_run() -> None:
    report = merge(merge(None, _run(80, workers=2)), _run(80, workers=4))

    assert [(r.rate, r.api_workers) for r in report.runs] == [(80, 2), (80, 4)]


def test_the_highest_rate_held_ignores_failed_runs() -> None:
    report = LoadReport(runs=[_run(60), _run(80), _run(500, problems=FAILED)])

    best = highest_held(report)

    assert best is not None and best.rate == 80


def test_the_readme_line_says_what_was_held_and_that_the_target_was_not() -> None:
    report = LoadReport(runs=[_run(80), _run(500, problems=FAILED, achieved_rate=140.0)])

    line = readme_line(report)

    assert "highest rate held on one laptop is 80 Decisions/s" in line
    assert "The run at 500/s failed" in line
    assert "loadtest/report.md" in line


def test_the_readme_line_says_so_when_the_target_was_held() -> None:
    line = readme_line(LoadReport(runs=[_run(500)]))

    assert "The target of 500/s was held" in line


def test_the_readme_line_says_so_when_nothing_was_held() -> None:
    line = readme_line(LoadReport(runs=[_run(500, problems=FAILED)]))

    assert "no rate has been held yet" in line


def test_the_single_tenant_ceiling_is_reported() -> None:
    ceiling = Ceiling(
        highest_held=40, steps=[CeilingStep(rate=40, p95_ms=50, achieved_rate=40, errors=0)]
    )
    report = LoadReport(runs=[_run(80, ceiling=ceiling)])

    assert "held 40/s" in readme_line(report)
    assert "highest step held 40/s" in render_markdown(report)


def test_splicing_replaces_only_the_marked_block() -> None:
    report = LoadReport(runs=[_run(80)])
    readme = f"before\n{START}\nold\n{END}\nafter\n"

    spliced = splice(readme, report)

    assert spliced.startswith("before\n") and spliced.endswith("\nafter\n")
    assert "old" not in spliced and readme_line(report) in spliced
    assert splice(spliced, report) == spliced


def test_a_readme_without_the_block_is_refused() -> None:
    with pytest.raises(ValueError, match="load-report"):
        splice("no markers", LoadReport(runs=[_run(80)]))


def test_stale_names_every_file_that_differs_and_write_fixes_them(tmp_path: Path) -> None:
    report = LoadReport(runs=[_run(80)])
    paths = (tmp_path / "report.json", tmp_path / "report.md", tmp_path / "README.md")
    paths[2].write_text(f"{START}\nold\n{END}\n", "utf-8")

    assert len(stale(report, *paths)) == 3
    write(report, *paths)
    assert stale(report, *paths) == []
    paths[0].write_text("{}", "utf-8")
    assert stale(report, *paths) == [str(paths[0])]


def test_the_committed_report_matches_the_json_markdown_and_readme() -> None:
    report = load_report()
    assert report is not None, f"no committed report at {REPORT}; run the load runner"

    assert stale(report, REPORT, REPORT_MD, README) == [], (
        "regenerate: " + "uv run python -m loadtest --write-report --api-workers <n> ..."
    )
    assert render_json(report) == REPORT.read_text("utf-8")


def test_write_report_needs_to_know_the_api_workers(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        main(["--write-report"])

    assert exited.value.code == 2
    assert "--api-workers" in capsys.readouterr().err
