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

## Compiled production handles

From a committed engine checkout, supply a processed spatial session, its
recorded ID and the exact unrendered source job intended for that session.
Choose a new directory for `GRAPH`. Capture packages the inputs locally.

```sh
uv run --locked balag production graph-create "$SESSION" --session-id "$SESSION_ID" \
  --source-job "$SOURCE_JOB" --compiled --output "$GRAPH" --json
```

Keep the returned `handle_id` as `GRAPH_HANDLE_ID`. Inspection reads local
metadata. The run command can incur Modal charges. Check your allocation and
the previous app's status before dispatch.

```sh
uv run --locked balag production graph-inspect "$GRAPH" --handle-id "$GRAPH_HANDLE_ID" --json
uv run --locked balag production graph-run "$GRAPH" --handle-id "$GRAPH_HANDLE_ID" --json
```

Once complete, keep the graph directory, its ID and the returned
`programme.programme_id`. You can pass these directly to `balag atmos plan`.
The saved master stays in the workspace that rendered it.

## Saved-master exports

For an ordinary export from a saved remote programme, capture with
`balag production master-export-create --programme-id "$PROGRAMME_ID" --output "$EXPORT" --json`.
Use `master-export-inspect` and `master-export-run` with the export directory
and its own `--handle-id`. The latter can incur Modal charges.

Start from a completed graph or authenticated programme manifest. See the
[Atmos CLI](AWS_ATMOS_SETUP.md) for `balag atmos check`, `plan`, `create`, `run`,
`inspect` and `extract`. Only `run` dispatches an export. The wheel supports
offline planning, inspection and extraction. Use the committed engine checkout
for capture and dispatch. The saved PCM stays on the original Modal Volume.

## Conventions

- Keep credentials in the environment or named secrets; never in source, logs,
  command arguments or commits.
- No personal data in outbound requests or User-Agent strings.
- Label previews and unverified results honestly; report measurements and
  listening as separate evidence.
