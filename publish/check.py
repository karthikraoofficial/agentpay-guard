"""The release check (#413, ADR-0048): run by the release workflow before anything is uploaded.

A Release tag (`sdk-py-v0.1.0`) names one package and one version. The build that the workflow
tested must be that package at that version, a wheel and an sdist, and the registry must not
have that version yet: an uploaded version can never be uploaded again.

    python -m publish.check package <tag> [--github-output <file>]
    python -m publish.check dist <tag> <dist-dir> [--registry pypi] [--registry testpypi]
        [--github-output <file>]

Exit 0 when the check passes, 1 with the reason when it doesn't.
"""

import argparse
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx


class ReleaseError(Exception):
    """A release that must not go ahead."""


@dataclass(frozen=True)
class Package:
    tag_prefix: str
    dist_name: str
    path: str  # the package's folder, from the repo root


PACKAGES = (Package("sdk-py-v", "agentpay-guard-sdk", "sdk/python"),)

REGISTRIES = {
    "pypi": "https://pypi.org/pypi/{name}/{version}/json",
    "testpypi": "https://test.pypi.org/pypi/{name}/{version}/json",
}

VERSION = re.compile(r"\d+(\.\d+)*((a|b|rc)\d+)?")


def package_for_tag(tag: str) -> Package:
    for package in PACKAGES:
        if tag.startswith(package.tag_prefix):
            if not VERSION.fullmatch(tag.removeprefix(package.tag_prefix)):
                example = f"{package.tag_prefix}0.1.0"
                raise ReleaseError(f"tag {tag} doesn't end in a version, as in {example}")
            return package
    prefixes = ", ".join(f"{p.tag_prefix}<version>" for p in PACKAGES)
    raise ReleaseError(f"no package is released by tag {tag}: release tags are {prefixes}")


def check_dist(tag: str, dist_dir: Path) -> str:
    """The version in `dist_dir`, which must hold exactly a wheel and an sdist of the tag's
    package at the tag's version."""
    package = package_for_tag(tag)
    version = tag.removeprefix(package.tag_prefix)
    stem = package.dist_name.replace("-", "_")
    files = sorted(p.name for p in dist_dir.iterdir() if p.is_file() and p.name != ".gitignore")
    others = [f for f in files if not f.startswith(f"{stem}-")]
    if others:
        raise ReleaseError(f"the build holds files of another package: {', '.join(others)}")
    built = {f.removeprefix(f"{stem}-").split("-")[0].removesuffix(".tar.gz") for f in files}
    if built != {version}:
        found = ", ".join(sorted(built)) or "nothing"
        raise ReleaseError(f"tag {tag} names version {version}, but the build is {found}")
    if not any(f.endswith(".whl") for f in files):
        raise ReleaseError(f"the build has no wheel of {package.dist_name} {version}")
    if f"{stem}-{version}.tar.gz" not in files:
        raise ReleaseError(f"the build has no sdist of {package.dist_name} {version}")
    return version


def check_unpublished(name: str, version: str, registry: str, status: Callable[[str], int]) -> None:
    """Refuse a version the registry already has. `status` gets the registry's JSON URL for
    the version and returns the HTTP status: 404 is the only answer that lets it through."""
    code = status(REGISTRIES[registry].format(name=name, version=version))
    if code == 200:
        raise ReleaseError(f"{name} {version} is already on {registry}: bump the version")
    if code != 404:
        raise ReleaseError(f"{registry} answered {code} when asked for {name} {version}; try again")


def http_status(url: str) -> int:
    return httpx.get(url, timeout=10, follow_redirects=True).status_code


def _emit(pairs: dict[str, str], github_output: Path | None) -> None:
    lines = "".join(f"{k}={v}\n" for k, v in pairs.items())
    if github_output is None:
        sys.stdout.write(lines)
    else:
        with github_output.open("a", encoding="utf-8") as out:
            out.write(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m publish.check")
    parser.add_argument("--github-output", type=Path)
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("package").add_argument("tag")
    dist = steps.add_parser("dist")
    dist.add_argument("tag")
    dist.add_argument("dist_dir", type=Path)
    dist.add_argument("--registry", action="append", choices=sorted(REGISTRIES), default=[])
    args = parser.parse_args(argv)
    try:
        package = package_for_tag(args.tag)
        if args.step == "package":
            _emit({"path": package.path, "dist_name": package.dist_name}, args.github_output)
            return 0
        version = check_dist(args.tag, args.dist_dir)
        for registry in args.registry:
            check_unpublished(package.dist_name, version, registry, http_status)
        _emit({"version": version}, args.github_output)
        return 0
    except ReleaseError as e:
        sys.stderr.write(f"release refused: {e}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
