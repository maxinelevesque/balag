# balag

balag turns a TOML music project into offline audio. Agents can inspect a few
bars, revise patterns and patches in Git, and produce an audition for a human
listener. The source tree holds the score, instruments, arrangement and mix.

**Start with [install to first render](docs/GETTING_STARTED.md).** For Codex,
Claude Code, Copilot, Grok Build and local MCP clients, see
[agent installation](docs/AGENT_INSTALL.md).

```sh
balag init song --json
balag --project song lint --json
balag --project song context --bars 1-4 --json
balag docs --json
```

## Workflows

- **Export a portable score.** Try the experimental [Web Audio bundle](web/README.md).
- **Write and revise.** Start with [task recipes](docs/AGENT_ROLES.md),
  [authoring and formatting](docs/AUTHORING.md) and
  [bounded context](docs/CONTEXT_FORMAT.md).
- **Render and review.** Use the [production workflow](docs/PRODUCTION_WORKFLOW.md)
  for durable jobs and the [processed-spatial execution guide](docs/SPATIAL_PROCESSED_EXECUTION.md)
  for established spatial worker and recovery commands.
- **Deliver Dolby Atmos.** Run `balag atmos check --json` and follow the
  [saved-master workflow](docs/AWS_ATMOS_SETUP.md). Plan and extract offline
  with the wheel. Capture and dispatch from a Git checkout using Modal and AWS MediaConvert.
- **Look up a contract.** Use `balag --help`, `balag NOUN VERB --help` and
  `balag schema --json`. The [source reference](docs/SOURCE.md) covers TOML
  semantics, and the [patch catalog](docs/PATCH_CATALOG.md) covers pinned recipes.
- **Develop balag.** Read [design](docs/DESIGN.md), [current status](docs/STATUS.md)
  and [development](docs/DEVELOPMENT.md). Recorded experiments and prior
  acceptance evidence live under [experiments](experiments/) and in the
  status history.

The stereo workflow and established 5.1 delivery have rendered-audio evidence.
An owned pilot encoded through AWS MediaConvert's channel-based Atmos path
played audibly on iPhone with AirPods. Native Linux Atmos playback remains
unqualified. All three movements of the demo trilogy have official Atmos finals
from the Modal pipeline, each passing a final-media audit. The finished demo
songs and their recordings live in
[balag-demos](https://github.com/maxinelevesque/balag-demos). The original
milestone for listener-guided musical improvement remains uncertified.

## License

balag is released under the [MIT License](LICENSE). The SuperCollider plugin
sources under `native/circuits` and `native/mechanics` are GPL-3.0-or-later
(see the `COPYING` file in each), so the wheel's license expression is
`MIT AND GPL-3.0-or-later`. The demo songs in
[balag-demos](https://github.com/maxinelevesque/balag-demos), scores and
recordings alike, are licensed separately under
[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/); other media is
not covered by either license unless stated.
