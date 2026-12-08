# SDK workflows

GitHub Actions workflows for the SDKs. They live here because they were written together with the SDKs; move them to `.github/workflows/` to enable them (they already use paths relative to the repository root).

| File | Trigger | What it does |
| --- | --- | --- |
| `sdks.yml` | pull requests and pushes touching `sdks/` or `spec/` | lint, type-check and test both SDKs (Python 3.10 to 3.13, Node.js 22 and 24, plus a Node.js 20.19 smoke test of the built package), cross-SDK fixtures and spec vectors |
| `release-sdk-python.yml` | tag `sdk-python-v*` | builds and publishes `undenia` to PyPI with trusted publishing (OIDC): no token is stored anywhere |
| `release-sdk-typescript.yml` | tag `sdk-typescript-v*` | builds and publishes `@undenia/sdk` to npm with trusted publishing (OIDC) and provenance: no token is stored anywhere |

Before the first release:

1. On PyPI, add a trusted publisher for project `undenia`: repository `undenia/undenia`, workflow `release-sdk-python.yml`, environment `pypi`.
2. On npm, add a trusted publisher for `@undenia/sdk`: repository `undenia/undenia`, workflow `release-sdk-typescript.yml`, environment `npm`.
3. Create the GitHub environments `pypi` and `npm` with required reviewers and a tag rule (`sdk-python-v*`, `sdk-typescript-v*`).
4. Pin every action to a full commit SHA (Dependabot keeps them current).
