"""The release check (#413): a Release tag publishes only the version it names, only of the
package it names, and never one the registry already has."""

from pathlib import Path

import pytest

from publish.check import ReleaseError, check_dist, check_unpublished, package_for_tag

WHEEL = "agentpay_guard_sdk-0.4.2-py3-none-any.whl"
SDIST = "agentpay_guard_sdk-0.4.2.tar.gz"


def dist(tmp_path: Path, *names: str) -> Path:
    for name in names:
        (tmp_path / name).write_bytes(b"")
    return tmp_path


def test_a_tag_names_its_package() -> None:
    package = package_for_tag("sdk-py-v0.4.2")
    assert (package.dist_name, package.path) == ("agentpay-guard-sdk", "sdk/python")


def test_an_unknown_tag_is_refused() -> None:
    with pytest.raises(ReleaseError, match=r"no package is released by tag v1\.3\.0"):
        package_for_tag("v1.3.0")


def test_a_tag_without_a_version_is_refused() -> None:
    with pytest.raises(ReleaseError, match="sdk-py-vlatest"):
        package_for_tag("sdk-py-vlatest")


def test_the_built_version_matches_the_tag(tmp_path: Path) -> None:
    built = dist(tmp_path, WHEEL, SDIST)
    assert check_dist("sdk-py-v0.4.2", built) == "0.4.2"


def test_a_build_of_another_version_is_refused(tmp_path: Path) -> None:
    built = dist(tmp_path, WHEEL, SDIST)
    with pytest.raises(ReleaseError, match=r"tag sdk-py-v0\.4\.3 .* 0\.4\.2"):
        check_dist("sdk-py-v0.4.3", built)


def test_a_build_without_its_sdist_is_refused(tmp_path: Path) -> None:
    built = dist(tmp_path, WHEEL)
    with pytest.raises(ReleaseError, match="sdist"):
        check_dist("sdk-py-v0.4.2", built)


def test_a_build_holding_another_package_is_refused(tmp_path: Path) -> None:
    built = dist(
        tmp_path,
        WHEEL,
        SDIST,
        "agentpay_guard_mcp-0.4.2-py3-none-any.whl",
    )
    with pytest.raises(ReleaseError, match="agentpay_guard_mcp"):
        check_dist("sdk-py-v0.4.2", built)


def test_a_version_the_registry_lacks_may_be_published() -> None:
    asked: list[str] = []

    def status(url: str) -> int:
        asked.append(url)
        return 404

    check_unpublished("agentpay-guard-sdk", "0.4.2", "testpypi", status)
    assert asked == ["https://test.pypi.org/pypi/agentpay-guard-sdk/0.4.2/json"]


def test_a_version_the_registry_has_is_refused() -> None:
    with pytest.raises(ReleaseError, match=r"agentpay-guard-sdk 0\.4\.2 is already on pypi"):
        check_unpublished("agentpay-guard-sdk", "0.4.2", "pypi", lambda url: 200)


def test_a_registry_that_does_not_answer_clearly_is_refused() -> None:
    with pytest.raises(ReleaseError, match="503"):
        check_unpublished("agentpay-guard-sdk", "0.4.2", "pypi", lambda url: 503)


def test_the_gitignore_uv_build_writes_is_not_part_of_the_build(tmp_path: Path) -> None:
    built = dist(tmp_path, WHEEL, SDIST, ".gitignore")
    assert check_dist("sdk-py-v0.4.2", built) == "0.4.2"
