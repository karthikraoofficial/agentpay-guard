# Packages publish from a Release tag, with trusted publishing, after approval

The Console's snippets and the quickstart say `pip install agentpay-guard-sdk`, `npm install agentpay-guard-sdk` and `uvx agentpay-guard-mcp`, but none of the three packages was on a registry (PRD #412). A version uploaded to PyPI or npm can never be uploaded again, even after it is deleted, so a bad release is permanent. The design is about making each upload deliberate, and making sure the thing uploaded is the thing that was tested.

- **A Release tag starts a publish.** Each package has its own tag, `<prefix><version>`: `sdk-py-v` for the Python SDK (#413), with `mcp-v` and `sdk-ts-v` to follow (#414, #415). Merging to main never publishes. The tags are separate from the repo's `v1.x` release tags, and each package keeps its own semver.
- **The release workflow is separate from CI.** A trusted publisher names one workflow file, and keeping publishing out of `ci.yml` means no pull request job can ever ask for a publishing token.
- **Build once, test the artifact, publish that artifact.** The workflow builds the wheel and sdist once. It runs the package's existing tests against the installed wheel, not the source (`--sdk-from-wheel`, and a test that fails if the import came from the source), and passes the same files on to the publish jobs. CI runs the same artifact tests on every pull request.
- **The release check refuses before anything is uploaded** (`python -m publish.check`). It fails if the tag names no package, if the build isn't exactly a wheel and an sdist of that package at the tag's version, or if either registry already has that version.
- **TestPyPI on every release, then approval.** The artifact goes to TestPyPI first. A job downloads it back, checks it is byte-identical to the tested wheel, and installs it in a clean environment. Only then does the PyPI job start, and it waits in the protected `release` environment for the maintainer's approval.
- **Trusted publishing (OIDC).** No registry token is stored in the repo or its secrets. PyPI and TestPyPI trust this repo's `release.yml` in the `release` and `testpypi` environments. Only the two publish jobs have `id-token: write`, and the PyPI publish action also uploads attestations.
- **One version source.** The Python SDK's version is `agentpay_guard.__version__`, and the wheel's metadata takes it from there.

## Considered options

- **API tokens stored as GitHub secrets.** Rejected: they are long-lived credentials that can leak and need rotating. OIDC tokens last minutes and only exist inside an approved job.
- **Publish on merge, or with release-please.** Rejected: a permanent, outward-facing upload should be an act the maintainer chooses, not a side effect of merging.
- **A manual `workflow_dispatch` button.** Rejected: a tag records in git which commit each version came from, and the approval gate already gives the manual step.
- **TestPyPI by hand, once.** Rejected: rehearsing on every release costs nothing and catches a broken upload before the approval request even arrives.
- **Rebuild in the publish job.** Rejected: whatever is uploaded must be the bytes that were tested.

## Consequences

- The maintainer sets up, once per package, a pending publisher on pypi.org and on test.pypi.org, plus the `release` environment (required reviewer, Release tags only) and the `testpypi` environment. `docs/releasing.md` lists the steps.
- Cutting a version means bumping `__version__`, adding a changelog entry, merging, pushing the tag, and approving the `release` deployment.
- TestPyPI keeps every rehearsed version, so a version that fails after TestPyPI but before PyPI needs a new number.
- `publish.check` lists the packages a tag can name. The MCP server and the TypeScript SDK add their rows in #414 and #415. npm's trusted publisher and provenance are #415's to record here.
