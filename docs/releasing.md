# Releasing a package

How the SDKs and the MCP server get to their registries (PRD #412, ADR-0048). Only the maintainer pushes a Release tag or approves a publish: a version, once uploaded, can never be uploaded again.

| Package | Registry | Folder | Release tag |
|---|---|---|---|
| `agentpay-guard-sdk` (Python) | PyPI | `sdk/python` | `sdk-py-v<version>` |

## One-time setup

Do this once per package, before its first Release tag.

1. **GitHub environments** (repo Settings → Environments):
   - `release`: add yourself as a required reviewer. Under deployment branches and tags, allow selected tags only, with the pattern `sdk-py-v*` (add `mcp-v*` and `sdk-ts-v*` when those packages arrive).
   - `testpypi`: no reviewer, and the same tag rule.
2. **PyPI pending publisher** (pypi.org → your account → Publishing → Add a new pending publisher):
   - PyPI project name: `agentpay-guard-sdk`
   - Owner: `karthikraoofficial`, Repository: `agentpay-guard`
   - Workflow name: `release.yml`, Environment name: `release`
3. **TestPyPI pending publisher**: the same on test.pypi.org (it is a separate account), with environment name `testpypi`.

A pending publisher reserves nothing. It becomes the project's publisher at the first upload.

## Cutting a version

1. Bump `__version__` in `sdk/python/agentpay_guard/__init__.py` (semver: a breaking change bumps the minor while the version is 0.x) and add an entry to `sdk/python/CHANGELOG.md`. Merge it to main.
2. Tag that commit on main and push the tag:

   ```bash
   git tag sdk-py-v0.1.0 && git push origin sdk-py-v0.1.0
   ```

3. The `release` workflow:
   - checks the tag;
   - builds, then checks that the build is the tag's version and that neither registry has it;
   - runs `tests/sdk` against the installed wheel;
   - publishes to TestPyPI, downloads the wheel back from there, and installs it in a clean environment;
   - then waits.
4. Optionally try the TestPyPI build yourself first:

   ```bash
   uv run --no-project --with agentpay-guard-sdk==0.1.0 --index https://test.pypi.org/simple/ --index-strategy unsafe-best-match python -c "import agentpay_guard as g; print(g.__version__)"
   ```

5. Approve the `release` deployment from the run's page. The PyPI job uploads the same files, with attestations.

If a run fails before the TestPyPI upload, fix the cause, delete the tag (`git push origin :refs/tags/sdk-py-v0.1.0`) and push it again. A run that fails after the upload needs a new version number, because TestPyPI keeps the one it received.
