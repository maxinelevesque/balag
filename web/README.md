# Web Audio performance contract

[Proposal #1](https://github.com/maxinelevesque/balag/issues/1) starts with a portable
score. M0 provides the exporter, schema, host types, clock and random stream.
The development package now includes live and offline AudioWorklet playback.
Start with the [cross-host integration example](HANDOFF.md).

## Export

From the repository root, with balag installed, try a four-bar tempo ramp.

```sh
balag --project examples/performance-source15 export web --json > cue.balagweb.json
balag schema web-bundle --json > bundle.schema.json
```

Check the exit status before using redirected JSON. Errors also produce JSON.
The schema covers the bundle structure. The Python loader validates the original
versioned patches, lanes, effects, references and musical constraints. The
browser must check references, ordering, resource bounds and supported operations
before scheduling untrusted data. Passing schema validation alone gives no
playback guarantee.

For media, run from the directory where the bundle will live.

```sh
balag --project song export web --asset-dir assets --json > song.balagweb.json
```

The optional copy creates a new sibling directory named `assets` on Linux.
Existing directories are refused. Without a copy the host supplies the files.
Each bound sample ID maps to its SHA-256 and relative URL `assets/<sha256>`.
Resolve against the bundle URL and verify the bytes before decoding. Only
promoted media passes the existing asset checks. Paths and private provenance
stay local. Export verifies content, not browser codec support or rights.

`--score-only` marks all sample IDs `unbound` for inspection. Playback must
report these before scheduling. Four example projects reference unpublished
sample material. Their golden files use this mode, as do the other fixtures for
consistency. Existing source checks still apply, including v23 IR binding at
score time.

## Contract A · balag-web-bundle 1.0.0

Use [the TypeScript definitions](src/contracts.ts) and [example bundles](golden/)
alongside the Draft 2020-12 schema. All top-level fields are required. Empty
collections are explicit. Changes to field meaning require a major version.

- `schema_version` selects the source semantics (1–23). `content_hash` equals
  the score's `project_hash`. It excludes sidecars and media bytes. Key a cache
  of whole bundles by the complete file and include media hashes for playback.
- `project` carries meter, tempo, length, seed, rate and master gain controls.
  `time.bar_start_q` includes the exclusive end. The first entry is bar 1.
  Each knot carries exact quarters, seconds per quarter and accumulated seconds.
  Between knots integrate a linear rate using [secondsAt](src/clock.ts).
  Hold the final rate for tails. Quarter pairs are signed safe integers with
  positive denominators. Export refuses out-of-range timing instead of rounding.
- `events` preserves score order and every original field. Compare by projecting
  each row onto the keys from the corresponding score row. `at_q` and
  `duration_q` are written quarters. Add `timing_offset_q` once to obtain
  performed onset. `gate` is the performed duration in quarters. `frequency_hz`
  equals score frequency and absent touch defaults to 1. Event amplitude
  includes track, region and onset gain. Never apply those gains twice.
  Retained seconds and beat fields are score witnesses.
- From v15, schedule `tracks[].voices` in preference to separate attacks per
  event. Each voice has an attack with note IDs, updates, and pitch segments.
  Connected v21 voices include node stops and reasons. Use these resolved
  seconds for steals, pedal and glide decisions, which can fall between beat
  boundaries. A masked note still belongs in the score. Multisample tracks
  include full-track zone and round-robin choices in `sample_attacks`.
- `instruments` is keyed by patch ID. Descriptors include expanded amplitude,
  modulator and operator envelopes and resolved operator routing. Dynamic graph
  links and parameter references remain live. Hybrid multisamples retain both
  engines. Check the complete descriptor, including v17–20 circuit operations,
  v18 ladder processors, v20 variation and v22 mechanical banks. An unsupported
  patch needs an explicit fallback or a reported mute, even in a graph family.
- `tracks`, `buses` and `master_effects` preserve authored order and native
  automation coordinates. A bar coordinate b maps to (b − 1) × beats_per_bar
  quarters. Track and bus IDs have separate namespaces. An unsupported shared
  processor must block or explicitly degrade the affected route.
- `sections` uses validated context.json section IDs from `assemble_sections`.
  Otherwise composition.json form or sections supplies names and inclusive
  one-based bars. Missing legacy IDs become section-1, section-2 and so on.
  Use explicit stable IDs for game bindings. Rules and game variables belong
  in the host manifest. The contract grants no rights to demo music.

### Determinism

Humanization and note selection come from Python. Sample-and-hold and
random-linear modulation currently use a synthesis-time counter hash in
scsynth. Keep their seeds and clock policies and report the difference until
tested. Do not claim identical modulation from the following stream.

For new web noise and grain scatter use [PCG32](src/random.ts). Initialize
state with FNV-1a 64 of UTF-8 decimal project seed, slash, stable event ID,
slash, and node or grain-source ID. Use the standard FNV offset
14695981039346656037 and prime 1099511628211. For each draw apply XSH-RR to
the old state, then advance modulo 2⁶⁴ with multiplier 6364136223846793005
and increment 1442695040888963407. No warmup. Divide unsigned output by 2³²
for a unit draw. The [test vector](test.mjs) fixes the byte and rotation order.

## Contract B · host surface

`BalagWebAPI` in [contracts.ts](src/contracts.ts) defines the proposed
`BalagWeb` object. The implementation is checked against these types. Integration with the game
remains open. The host owns the context, user-gesture resume, destination, asset
resolution and game metadata. Absolute seconds use the context clock.
Quantization uses the playing cue's tempo and meter. When starting a cue
without a running transport, use its own origin at context time zero.
Ramps and fades count quarter notes. Gain controls are in dB. Loop ranges
include both bars. Restart automation at the boundary and let released
voices ring. A zero crossfade switches immediately at the quantized time.
Use camera coordinates for the API and convert imported balag metres
(x, y, z) to (−y, z, −x) once. Route null restores ordinary routing.

## Review and verification

```sh
uv run python scripts/dev.py check --suite test_web_bundle
cd web
npm ci --ignore-scripts
npm test
```

Regenerate fixtures deliberately with `uv run python web/goldens.py` from the
repository root. Review score changes separately from DSP changes.

The existing CI exercises Chrome, a real scsynth comparison, and a standalone
adaptive host. A browser profile cannot establish glitch-free playback on
physical iOS hardware.

## M1 playback preview

Build with `npm ci --ignore-scripts && npm run build`. Serve the complete dist
directory over HTTPS or localhost. After a user gesture, resume the host's
AudioContext and use the same bundle for both paths.

```js
import { BalagWeb } from './dist/index.js'
const engine = await BalagWeb.create({context})
const cue = await engine.load(bundle)
console.log(cue.capabilities)
const performance = cue.play()
const {mix, stems} = await BalagWeb.renderOffline(bundle, {stems:true})
```

The worklet reads sorted attacks directly on the audio clock. It creates
voices as their frames arrive. Continuous controls update every 32 output frames or 64 oversampled frames.
Glides are audio-rate.
Performed gain updates follow 64-frame reference block timing with the
50 ms NRT preroll accounted for. Score addresses and onset times stay intact.
Mix automation runs on AudioParams. Ramped delay times use a 1/16-quarter
grid. For legacy scores before v15, the worklet reconstructs the reference
server's 64-frame output blocks including its cropped 50 ms preroll.
Granular and performed voices retain sample offsets. The score event
timestamps do not change. The web saw, noise, random modulation, filtering
and envelope timing are independent implementations. Expect differences from scsynth.
Stems are processed tracks before sends and whole bus returns, after master gain and before master
processing. Offline output is bounded to 32 million stereo frames total.
Use trusted compiler output. Structural and timing checks do not sandbox
arbitrary DSP graphs. Run `npm run browser` on a Chrome render host after build.

## M2 adaptive host

Pass inclusive `loop: {bars: [1, 4]}` or a section ID. A 180 ms scheduling
window prepares new live iterations. Voices within each iteration start on
the audio thread. Each iteration gets its own automation and up to 32 seconds
of overlap for ringing voices and effects. Offline contexts schedule up to
256 iterations before rendering. The ordinary offline helper plays once.
Track and send gains are dB trims on the authored mix. Macro values use the
declared parameter range. Queued sections replace the loop range when looping,
or play once otherwise. Stop and transitions use the current performance clock.
Keep the context open until the end callback. See M4 for spatial routes.

The browser test exercises a standalone game-style host with loop, section
transition, trim, send, fade and live completion. Actual game integration
requires testing against the consumer and its manifest.

## M3 browser render and comparison

On a render host with Node 22+, Chrome and the Python environment, build
`web/` as above. A wheel installation also needs `BALAG_WEB_DIR` set to
the absolute path of that trusted web checkout. No browser is installed by
the Python package. From the repository root run

```sh
balag --project examples/performance-source15 render --backend web --stems --output preview.wav --json
balag --project examples/performance-source15 compare --backends python,web --json
```

Both paths schedule from zero before any bar crop. The web command returns
float WAV paths in mix, stems and bus_stems. It refreshes every time and
refuses muted or blocked parts. Each browser render starts an ephemeral
loopback module server and closes it on completion. The host verifies
asset SHA-256 before decoding. Own the rights to all supplied material.

The worklet now includes phase modulation with previous-sample feedback,
modal and plucked resonators, additive and interpolated harmonic frames,
sample loops and release selection, wave shaping, sidechain dynamics,
chorus, allpass diffusion, motion and four-line feedback reverb.
Oversampled voices use a windowed sinc filter with 32 output frames of
lookahead within the current voice. Live edits can take up to 32 additional
frames to reach the output. Browser decoding, interpolation, noise, antialiasing and
processor responses are previews. Native circuit and mechanical models
remain unsupported.

Comparison measures absolute integrated LUFS difference (≤1 LU), octave
power differences (≤2 dB, Welch estimate), first 1%-of-peak crossing
(≤2 ms) and correlation of 10 ms stereo RMS envelopes (≥0.9). A silent
or too-short comparison is inconclusive and fails. Each mix and active
stem must pass. The additional `web_minus_python_lu` and
`web_minus_python_octave_db` fields show the direction of a mismatch.
Positive values mean the web output is louder. The CLI returns the measured pass flag even on a mismatch.
CI requires all thresholds for the mix, lead and pulse of performance-source15.
First-onset alignment does not establish every later transient's timing.

On a render host, run `uv run --no-dev node web/parity.mjs` from the root after
building to compare every available example serially. On GitHub, include
`[web-corpus]` in the pushed tip commit message for the same sweep. The job
summary distinguishes unavailable examples, render errors and measured misses.
The log includes per-output metrics. Render errors fail the sweep. Tolerance
misses outside the reference study are reported for tuning.

## M4 spatial and texture preview

See [the game host handoff](HANDOFF.md) for the live integration example,
exact files to transfer and [ten-minute device audition](soak.html).
The package includes seeded stereo Hann grains, feedback tape with wow,
flutter and damping, and unnormalized owned-IR convolution. The browser
resamples decoded assets. It does not implement Python's causal sinc
conversion. Treat convolution and grain playback as previews.

Use `engine.listener.setPose` with Web Audio camera axes. A moving
`engine.spatial.emitter` accepts metres, orientation, cone and inverse
distance. Call `perf.routeTrack` or `perf.routeBus` with an emitter or null.
Only the direct route moves. Existing sends remain intact. Release routes
before disposing an emitter. Live pose updates are smoothed over 15 ms and
limited to 60 Hz. Low uses equal-power panning. Medium and auto allocate up
to four HRTF panners per engine, high up to twelve. Overlapping iterations
are counted separately and excess panners use equal power.

```js
const start = context.currentTime + 0.15
const points = engine.spatial.importScene(scene, bundle, 'head-turn', start)
const perf = cue.play({at:{seconds:start}})
for (const [id, point] of points) perf.routeTrack(id, point)
```

Import accepts matching 48 kHz balag job-track scenes. It converts camera and
source coordinates, schedules linear trajectories, and splits stereo pairs
at half gain with oriented width. Mix projections require a separate routing
policy and are refused. The browser uses its own HRTF. A shoebox preview
adds a static six-reflection convolver at the initial geometry. Trajectories
use absolute context time and run once. Head tracking comes from the host.
Physical iOS load, discontinuities and actual game compatibility need device
feedback. Browser CI cannot qualify them.
