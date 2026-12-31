"""The SDK as a package (#413): the version it reports, and, in CI's artifact run
(`--sdk-from-wheel`), that the tests ran against the built wheel and not the source."""

import re
from importlib.metadata import version
from pathlib import Path

import agentpay_guard
import pytest

SOURCE = Path(__file__).resolve().parents[2] / "sdk" / "python"


def test_the_sdk_reports_a_semver_version() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", agentpay_guard.__version__)


def test_the_installed_wheel_is_what_the_tests_ran(request: pytest.FixtureRequest) -> None:
    if not request.config.getoption("--sdk-from-wheel"):
        pytest.skip("only in the artifact run, against an installed wheel")
    assert not Path(agentpay_guard.__file__).resolve().is_relative_to(SOURCE)
    assert version("agentpay-guard-sdk") == agentpay_guard.__version__
