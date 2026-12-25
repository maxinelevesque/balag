# Install to first render

Use the CLI for source, render and review. Start with the bundled 32-bar
study before choosing a larger composition or a remote workflow.

## Install

On a Debian render machine with Python 3.11+ and
[uv on PATH](https://docs.astral.sh/uv/getting-started/installation/), install
SuperCollider's server and FFmpeg:

```sh
sudo apt-get install --no-install-recommends supercollider-server ffmpeg
```

Skip the system audio tools if you only need source inspection. Stereo
rendering uses `scsynth` in non-realtime mode, with no soundcard, JACK, `sclang`
or server process to maintain. Use an authorized audio machine with at least
1,500 MiB available memory. Keep heavy runs serial.

Choose one install source:

- **Matching source checkout:** From its root, run
  `UV_CONCURRENT_DOWNLOADS=1 UV_CONCURRENT_BUILDS=1 uv sync --locked --no-dev`.
  Then use `uv run --locked --no-dev balag` wherever these recipes show
  `balag`. Pass absolute paths for projects and outputs if working from a
  different directory.
- **Trusted wheel:** Download the wheel for the approved release and verify it
  against its published SHA256. Run
  `uv tool install /absolute/path/to/balag-1.0.0b2-py3-none-any.whl`
  and add the uv tool bin directory to PATH if needed. Check the actual wheel
  filename for the version you're installing. The package is available from
  source or a supplied wheel during release preparation.

The wheel includes [offline Atmos tools](AWS_ATMOS_SETUP.md) for planning,
inspection and extraction. Run `balag atmos check --json` to see local capabilities.
To capture and dispatch remote production handles use the CLI from a committed
matching Git checkout. Keep each captured handle for subsequent recovery.

`balag doctor --json` reports dependency discovery. `render_ready` checks
the Python dependencies and the two programs above. The older `ready` field
also checks `uv`. Program discovery does not exercise the renderer.

## First project

Run from a directory where you can write the new project and audition files.

```sh
balag doctor --json
balag init song --json
balag --project song lint --json
balag --project song context --bars 1-4 --detail notes --max-bytes 12000 --json

balag --project song render --bars 1-4 --output first.wav --json > first.json
balag --project song analyze --manifest first.json --json
```

`song/` holds `balag.toml`, `arrangement.toml`, `patterns.toml`, and
`instruments/`. Check for `"ok": true` in lint, then listen to `first.wav`.
Bar ranges are inclusive, and rendering preserves the original clock and
required effect history. Add `--stems` when the review needs separate tracks.
The render result locates the actual mix, stems when requested, and saved
manifest. A command with `--json` can also return an error object; check its
exit code before treating redirected stdout as a manifest.

## Make a focused revision

Save the original in Git or a separate project directory. Inspect the target
passage with `context`, make one change in the TOML, then run lint and compare
the source before making two comparable auditions.

```sh
balag patches list --json
balag schema instrument --json
balag source diff before after --bars 1-4 --max-bytes 12000 --json
```

Use the same bars and analysis conditions for the two renders. Report
measurements and human listening observations as separate pieces of evidence.
See [agent task recipes](AGENT_ROLES.md) for designing instruments, arranging,
mixing and independent review. Keep source-owned samples and their provenance
available to reproduce a project. Follow the [asset contract](ASSETS.md) for
analysis-only references.

## Where to go next

- `balag docs --json` returns starter commands and documentation paths in the
  matching source checkout. `balag schema --json` and subcommand `--help`
  work from the installed CLI.
- [Agent installation](AGENT_INSTALL.md) covers plugin discovery and local
  read-only MCP.
- [Production workflow](PRODUCTION_WORKFLOW.md) covers durable job and
  audition state. [Processed spatial execution](SPATIAL_PROCESSED_EXECUTION.md)
  covers the existing remote handle and recovery commands.
- [Render compiler](RENDER_COMPILER.md) covers the new compiled production path,
  captured worker limits, native runtime, per-node reuse and saved masters.
  Use [compiled production handles](DEVELOPMENT.md#compiled-production-handles)
  for its capture/run/inspect commands. Qualify a short study before a complete
  arrangement. Independent [saved-master exports](DEVELOPMENT.md#saved-master-exports)
  encode a retained programme without source DSP.
- [Development](DEVELOPMENT.md) covers repository checks. Use its lightweight
  suite on small shared machines, with the audio regression bank run separately.
