# Status: 1.0.0 beta 1

## Works today

- Authoring, linting, context and source diffs for plain-text TOML projects,
  through the CLI and the optional MCP server.
- Local stereo rendering and analysis with `scsynth` on Linux: the bundled
  32-bar study renders on a standard GitHub runner in CI.
- The instrument families, patch catalog, effects, automation and mix
  controls documented in `balag docs`.
- Distributed rendering of long immersive pieces on **Modal**, with
  content-addressed caching, recovery and continuous 7.1.4 masters, plus 5.1 and
  stereo exports. The demo trilogy *Copper and Air* in
  [balag-demos](https://github.com/maxinelevesque/balag-demos) was rendered this way.
- Optional Dolby Atmos delivery through **your own AWS MediaConvert** account.

## Experimental or limited

- [Web Audio M4](../web/README.md) adds live and offline graph playback.
  Adaptive controls, rich voices and browser WAV comparison are available.
  Spatial and texture previews include a [device audition](../web/HANDOFF.md).
  The [first full sweep](https://github.com/maxinelevesque/balag/actions/runs/49458705093/job/152250241598)
  passed all thresholds on one of 23 rendered projects. Five lacked public assets
  or a supported voice. The [timing and dynamics corrections](https://github.com/maxinelevesque/balag/actions/runs/49460159521/job/152254957551)
  brought four mixes within tolerance, including Passing Current. Only
  performance-source15 passed on every stem too. Treat these renders as
  previews. Physical iOS playback
  and game integration remain unverified.
- Distributed rendering requires your own Modal account; a self-host backend
  arrives with 1.0.
- Atmos delivery needs AWS; there is no local Atmos encoder. Height and object
  fidelity are checked numerically, not certified on playback hardware.
- AI listeners are experimental and opt-in. No model has passed balag's fixed
  music-listening screen, so listener-guided improvement is not certified;
  human listening through `balag feedback` is the supported loop.

## Next, toward 1.0

- Pluggable render backends: Modal as one adapter, plus a local self-host
  reference backend, verified to produce identical masters.
- CI tiers that run the self-host smoke on every push and approval-gated Modal
  and tiny-Atmos smokes before releases.
- Render instrumentation, then further speed work.
