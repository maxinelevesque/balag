---
name: balag-workflow
description: Inspect, edit, render, compare, or review a balag TOML music project. Use when a user asks for a balag audition, source revision, patch, or mix.
---

Use the directory containing `balag.toml` as the project. Follow the user's stated
target and musical change; clarify only what is missing. Use `balag docs --json` for
the quickstart and documentation map, and `balag NOUN --help` or
`balag NOUN VERB --help` for command flags. If the executable is missing,
install the approved balag wheel or use `uv run balag` from its source
checkout. See `docs/GETTING_STARTED.md` there for system dependencies.
The workflow response includes the installed version; use guides from the
matching checkout. Local audio runs serially. Remote production follows the
worker limit frozen in its existing handle.

1. Run `balag --project SONG lint --json`. Request only the needed bars and
   track IDs with `balag --project SONG context --bars 1-4 --detail notes --json`.
   Follow the returned cursor if the view is paginated. These commands use source
   files and need no audio worker.
2. Edit the TOML source in a revision. Keep stable track IDs and original timing
   unless the user asks to change them. Use `balag source diff BEFORE AFTER --json`
   with the relevant bars or tracks to verify the change.
3. On an authorized render machine, run `balag doctor --json` and check
   `render_ready`. For a simple stereo audition, run
   `balag --project SONG render --bars 1-4 --output first.wav --json > first.json`.
   For durable remote/spatial work, use the project's existing production
   handles and documented worker. Recover finished packets before any restart.
4. Run `balag --project SONG analyze --manifest first.json --json` for
   measurements. Attach actual audio for human review and report the source
   revision, bar range, and checks performed. Only report hearing if an eligible
   audio listener actually received the clip. Ask before invoking paid services.

For MCP-only clients, the optional balag server supports read-only source
inspection. It needs a user-selected project at startup. Use the CLI for
edits, rendering and delivery.
