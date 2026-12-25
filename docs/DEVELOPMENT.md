# Development

## Setup

Python 3.11+ and [uv](https://docs.astral.sh/uv/). For rendering, install
SuperCollider's server and FFmpeg (`sudo apt-get install --no-install-recommends
supercollider-server ffmpeg` on Debian/Ubuntu), or run `scripts/bootstrap.sh`.

```sh
uv sync --locked
uv run python scripts/dev.py check        # Ruff plus the lightweight source suites
uv run python scripts/dev.py preflight -h # static worker capture checks; runs nothing
```

`scripts/fast_checks.json` lists the suites `check` runs. Each test module runs
in a fresh process, serially, so numerical audio imports cannot contaminate
source-only purity checks. Audio-rendering tests are heavier; run them one at a
time on a machine with at least 1.5 GiB free memory.

## Continuous integration

Public CI (`.github/workflows/ci.yml`) runs on every push and pull request,
forks included, with no secrets: the source suites, a wheel/sdist build installed
outside the checkout, the site build and a four-bar local stereo render.
Credentialed smokes (Modal and a tiny Atmos encode) are planned as separate,
approval-gated workflows alongside the 1.0 self-host backend; they never run on
pull requests.

## Distributed rendering on Modal

The production commands (`balag production graph-create`, `master-export-create`
and related) run on [Modal](https://modal.com) from a committed Git checkout of
this repository: capture archives the engine scripts from that commit.

1. `uv run --with modal==1.6.4 modal setup` to authenticate your own workspace.
2. The workers create the Volume `balag-render-artifacts-v1` and the Dict
   `balag-render-owners-v1` on first use.
3. Commit before capturing a handle; dirty implementation files are refused.
4. Never restart a live or unknown worker. Recover from the saved handle, and
   only redispatch after the previous app is observed stopped
   (`modal app info APP --json`).

Modal and AWS usage are billed to your own accounts. Atmos delivery is
optional; see [Atmos setup](AWS_ATMOS_SETUP.md).

## Saved-master exports

Start from a completed graph or an authenticated programme manifest. For
[Atmos delivery](AWS_ATMOS_SETUP.md), use `production atmos-request`, then
`master-export-create` with the request. Only `master-export-run` dispatches
the export. Keep the handle for `master-export-inspect` and offline
`master-export-extract`. These commands need the engine checkout. Song sources
and render metadata are separate from the audio saved on Modal.

## Conventions

- Keep credentials in the environment or named secrets; never in source, logs,
  command arguments or commits.
- No personal data in outbound requests or User-Agent strings.
- Label previews and unverified results honestly; report measurements and
  listening as separate evidence.
