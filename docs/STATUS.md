# Status: 1.0.0 beta 2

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
- [Saved-master Atmos delivery](AWS_ATMOS_SETUP.md) with `balag atmos`.
  Beta 2 supports offline planning and extraction in the wheel. Git checkouts
  can dispatch original-zero 7.1.4 programmes through Modal and your AWS
  MediaConvert account. The new general workflow has offline validation.
  Previous live encodes used the same codec profile on specific demo masters.

## Experimental or limited

- [Web Audio M0](../web/README.md) exports portable performance data. The
  next milestone is live and offline graph playback. Audio parity is untested.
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
