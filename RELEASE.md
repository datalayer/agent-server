<!--
  ~ Copyright (c) 2023-2026 Datalayer, Inc.
  ~
  ~ BSD 3-Clause License
-->

# Making a release

One tag releases the Python package to PyPI and the TypeScript client to npm,
with no stored token: both registries trust `.github/workflows/release.yaml`
(OIDC trusted publishing), through the `pypi` and `npm` environments.

| Package                  | Registry | Version from                  | GitHub environment |
| ------------------------ | -------- | ----------------------------- | ------------------ |
| `datalayer_agent_server` | PyPI     | `agent_server/__version__.py` | `pypi`             |
| `@datalayer/agent-server` | npm      | `package.json`                | `npm`              |

The wheel carries the console: the workflow builds the JavaScript bundle from
`src/` into `agent_server/static`, builds the wheel and the sdist, opens both
to check the bundle is inside, and installs the wheel to check it is found.

The npm package carries the TypeScript client alone: `lib/client`, built from
`src/client`, with no dependency. The workflow type-checks, runs the client's
tests, builds it and checks the tarball (`npm run check:pack`): the client and
nothing else, every file it imports inside. The console is not in it.

Both packages carry the same version, which the tag must name. A version a
registry already has is skipped.

## What the repository needs once

- A GitHub environment named `pypi` (Settings → Environments).
- On PyPI, a trusted publisher for the project `datalayer-agent-server`:
  this repository, the workflow `release.yaml`, the environment `pypi`.
- A GitHub environment named `npm`.
- On npm, a trusted publisher for the package `@datalayer/agent-server`: this
  repository, the workflow `release.yaml`, the environment `npm`. npm sets a
  trusted publisher on a package that exists: its first version is published
  by hand (`npm publish`, which builds the client first), the following ones
  by the tag.

No secret is stored: the `pypi` and `npm` jobs ask GitHub for a short-lived
token (`id-token: write`) that the registry accepts from that workflow only. The GitHub
release is created with the workflow's own `GITHUB_TOKEN`.

## Steps

1. Bump the version in `agent_server/__version__.py` and `package.json`, add
   its section to `CHANGELOG.md`, on a branch, and open a pull request. The
   `Tests` workflow runs the Python tests on 3.10 and 3.12, type-checks and
   builds the console, and builds the wheel.

1. Merge, then tag the merge commit and push the tag:

   ```bash
   git checkout main && git pull
   git tag vX.Y.Z
   git push origin vX.Y.Z
   ```

1. The `Release` workflow checks that the tag names both versions, builds and
   checks the packages, publishes to PyPI and to npm what is not there yet,
   and creates the GitHub release.

A release that failed is not retagged: fix it and release the next patch.

## Building by hand

```bash
npm install && npm run build      # the console, into agent_server/static
python -m build                   # refuses to run without the step above
```
