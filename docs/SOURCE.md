# Source format

Source 22 adds coupled physical banks; see [SOURCE22.md](SOURCE22.md) for controls
and qualification status.

Source21 adds explicit connected mono/poly voicing and sustain-gate allocation;
see [SOURCE21.md](SOURCE21.md) for its candidate/public qualification status.

The chronological version sections below preserve legacy semantics. Current
opt-in source15adds exact notes, phrase performance and tempo maps; opt-in
source16adds [owned multisample and synthesis hybrids](MULTISAMPLE_INSTRUMENTS.md)
while retaining source15timing. Export `project-v16`, `instrument-v16` and
`arrangement-v16` schemas for that runtime. Authoring matrices use the separate
`sample-capture` schema and compile to ordinary source; a worker then derives
owned banks from verified canonical jobs. Reference audio remains analysis-only.

A project directory contains `balag.toml`, `patterns.toml`,
`arrangement.toml`, and `instruments/*.toml`. See `examples/techno` for a
complete, sample-free 32-bar project. These are the only musical inputs.
`balag score --json` exposes the backend-independent expanded event list.

`balag schema --json` lists the machine-readable contracts. Use `schema project`
(v1), `schema project-v2`, `schema patterns`, `schema arrangement`,
`schema instrument`, or `schema targets`
to export a Draft 2020-12 JSON Schema. Source objects are validated before
compiler semantic checks; no numerical libraries load for schema/lint/score.
JSON Schema describes structure and bounds; notation parsing, graph ordering,
unique IDs, references, overlapping regions and interval ordering are checked
by the compiler. Defaults shown by schemas are applied by the compiler.

`balag.toml`: schema_version=1, tempo (BPM), bars (1..256), seed (integer),
beats_per_bar (default 4), sample_rate (default 48000), master_gain_db
(default -3), optional title. Time is in quarter-note beats. Bar ranges are
1-based and inclusive. Unknown fields fail validation; errors are actionable.

`patterns.toml` maps stable pattern IDs to mini-notation strings. Whitespace
separates equal-duration slots in **one bar**. `x` triggers a percussion hit
at the track's frequency; `C2`, `Eb3`, `F#4` trigger pitches; `~` is a rest.
`[C2 ~ C3]` subdivides one slot equally. `x*4` repeats within one slot.
For example `x x [x x] ~` has beats 1, 2, 3, 3.5 in 4/4. Groups nest;
repetition is 1..64, expansion is bounded. No implicit randomness, Euclidean
syntax, alternation, ties or swing in v1. A script may generate these files;
it never executes inside a renderer.

`arrangement.toml` contains `[[tracks]]`: id, instrument, gain_db (default
-12), pan (-1..1), frequency (default 110 Hz), and regions. Each region has
`bars=[first,last]`, a pattern ID, and optional gain_db offset. Regions on a
track cannot overlap. `gain_automation=[[1,-6],[9,0]]` adds a linear gain
offset sampled at event starts. This is event automation; sustained audio
is not ramped mid-note. Events have stable addresses like
`track:bass/bar:9/hit:2`. Event lengths are score slots, not gates; instrument
percussive envelopes determine actual sound length. Release tails outside
the project's end are truncated. Other automation remains future work.

Instruments have an id, envelope={attack,decay} in seconds, nodes, and output.
Nodes are topologically ordered, each with id, op, and named inputs. Inputs
are a number, an earlier node ID, or `$frequency` (Hz). Supported ops:

- sine/saw: frequency
- noise: seeded white noise
- add/multiply: a, b
- lowpass/highpass: input, frequency (Hz)
- tanh: input
- pitch_envelope: start/end (Hz), seconds (exponential glide)

Every voice receives the percussive amplitude envelope, event amplitude,
and constant-power mono-to-stereo pan. A sample instrument replaces nodes
and output with a `sample` ID; sample playback is mono with 440 Hz as unity
rate. Import/downmix/mangle first. Samples require immutable cached content
and provenance. Reference cache paths/content are forbidden sample sources.
Raw backend bodies are not implemented. Mix/master v1 is gain only; filters
and saturation can also live in instrument graphs. V2 adds the optional master
chain below. Effects sends, dynamics processors and continuous automation remain
future work.

The backend interface takes validated music/graphs, not SuperCollider source.
Supriya lowers those to SynthDefs and OSC NRT scores. No `sclang`, soundcard,
JACK server, or realtime process is used. Track renders are serial and cached
by events, instrument graph, sample bytes, sample rate, duration and engine
identity. Master edits reuse track audio. Full stems are rendered before
cropping bar ranges, so excerpts keep earlier note tails and seeded noise.
V1 stems include master gain and sum to the full mix (within floating-point
rounding). Output is stereo 32-bit float WAV; overload is reported, not hidden
by normalization. Render hashes are specific to the engine/library versions;
bit identity across operating systems or scsynth versions is not promised.

## Opt-in named controls: source v3

Source v3 extends v2 with named graph parameters and track automation sampled
at note onset. Parameter declarations specify defaults, bounds and units;
`$param:NAME` references work in graph inputs and attack/decay times. V3 scores
use schema 2 and expose resolved per-event values. Legacy scores remain schema 1.
The renderer uses native synth controls and hashes resolved values into caches.
This does not add continuous modulation, gated notes or effects routing.
Full syntax, precedence and example: [CONTROLS.md](CONTROLS.md).

## Opt-in within-note modulation: source v4

V4 extends v3 with bounded per-note sine LFO routes targeting named graph
parameters. Rates derive from quarter-note beat periods and project tempo;
phase resets at each note onset. Target values are clamped to declared bounds.
Base parameter lanes remain onset-sampled. V4 scores use schema 3 with explicit
track-level route/rate/bounds metadata, while legacy score shapes stay unchanged.
Full syntax and timing limits: [MODULATION.md](MODULATION.md).

## Opt-in track inserts: source v5

V5 extends v4 with ordered per-track filter, saturation and finite tempo-delay
chains, after per-event gain/pan and before master gain and effects. Whole-track
processing preserves state across bar crops; output stays the exact project
length. V5 scores use schema 4 with resolved insert timing. Render manifests use
schema 3: processed track stems sum to `dry_mix` / `pre_master_mix`, before
master effects. Raw synthesis and inserted tracks have separate caches.
Full syntax, delay formula, stage and tail rules: [INSERTS.md](INSERTS.md).

## Opt-in shared send/return buses: source v6

V6 adds `[[buses]]` in project settings and `sends = { bus_id = gain_db }` on
tracks. Sends tap after track inserts; bus effects process the combined weighted
input once, then returns mix alongside direct tracks before master processing.
A track solo supplies only that track to the shared buses. V6 score schema 5
exposes routing; render/report schema 4 separates direct `stems` and shared
`bus_stems`. Their combined sum is the pre-master-effects mix. Effects, crops
and tails retain the v5 contract. Full syntax/stages: [BUSES.md](BUSES.md).

## Opt-in continuous routing gain: source v7

V7 adds track `send_automation` and bus `return_automation`. These absolute dB
lanes replace static routing gains, interpolate linearly at resolved sample
frames and hold their endpoints. Sends change before shared processing; returns
change after it. Full-performance evaluation preserves curves and effect history
across crops. V7 score schema 6 exposes frame-resolved lanes; render/report schema
4 retains the existing direct/return contribution stages and adds gain-cache
metadata to render manifests. Old note-onset automation keeps its meaning.
Syntax, sample timing and limits: [ROUTING_AUTOMATION.md](ROUTING_AUTOMATION.md).

## Production controls: source v8

V8 adds graph `continuous_parameters`, effect-table `automation`, project
`master_gain_automation`, and opt-in ADSR envelopes. Continuous instrument lanes
use shared project-time control buses with 64-frame SC control blocks; saturation,
delay levels and master gain evaluate per sample, while automated filter
coefficients update every 64 frames with state retained. Pattern-slot duration
sets ADSR gate-off; releases can cross bars and truncate at the project end.
Scores use schema 7; render/report schema 4 retains direct/return contribution
stages and adds v8 controls/processor/master metadata. Old source remains unchanged.
See [VOICE_CONTROLS.md](VOICE_CONTROLS.md), [EFFECT_AUTOMATION.md](EFFECT_AUTOMATION.md)
and the [combined contract](PRODUCTION_CONTROLS.md).

## Opt-in master processing: source v2

Keep existing projects at `schema_version = 1` for their gain-only behavior.
To add master processing, change that field in `balag.toml` to `2` and append
ordered effect tables, for example:

```toml
[[master_effects]]
id = "rumble"
op = "highpass"
frequency = 25

[[master_effects]]
id = "body"
op = "saturate"
drive_db = 6
output_gain_db = -3
```

V2 retains all other source files, notation and instrument operations. Each
effect has a unique stable `id`; at most eight effects run in array order.
`master_effects` defaults to an empty array. V1 rejects this field.

| Operation | Parameters and behavior |
|---|---|
| `highpass`, `lowpass` | `frequency` in Hz, 10..20000 and strictly below project Nyquist. Causal two-pole Butterworth, Q = 1/√2. |
| `saturate` | `drive_db` 0..36, default 0; `output_gain_db` -60..12, default 0. Per channel: `10^(output_gain_db/20) * tanh(10^(drive_db/20) * x)`. |

Master gain applies before the chain. Saturation is a waveshaper without
oversampling or automatic level compensation; even zero drive applies `tanh`.
No limiter or normalization is implicit. Measure the resulting peak/loudness;
this feature does not certify musical quality or anti-aliasing performance.

Processing runs over the complete performance before cropping, preserving
filter state for bar excerpts. A solo render processes the soloed performance.
Effects edits reuse the unchanged track cache; processed cache identity includes
the dry render, canonical chain, processor implementation and ffmpeg version.
The `MixProcessor` interface owns this lowering separately from the synthesis
backend. The initial implementation uses bounded offline ffmpeg jobs.

V2 render manifests explicitly separate `mix` (processed) and `dry_mix` (after
master gain, before effects). Stems are at `post_master_gain_pre_effects` and
sum to `dry_mix`, within floating-point rounding. A nonempty chain declares
`stem_sum_to_mix_guaranteed = false`; no processed per-track attribution is
invented for nonlinear effects. With an empty chain, dry and processed audio
are identical and the flag is true. Manifest schema version 2 carries these
fields; v1 manifests and valid v1 source identities retain their old shape.


## Exact material and phrase performance: source v15

V15opts into literal rational note onsets/gates alongside existing regions,
independent phrase warp/touch/articulation/humanization and explicit held retuning.
Optional project tempo maps integrate linear seconds-per-quarter and supply the
shared beat/time/frame boundaries, clocks, production controls and delay reads.
Score schema14retains written/performed/held landmarks; render schema10binds the
resolved performance. Old1–14inputs retain their behavior. No environment flag
is required. `schema project-v15`, `arrangement-v15` and `instrument-v15` expose
strict schemas. [Performance](PERFORMANCE.md) defines bounds, controls, geometry,
tails and examples. Bounded context and semantic diff preserve stable note IDs.
The musical compiler emits exact literal notes when its base isv15, including
cross-bar and non-mini-notation gates; its older-base contract is unchanged.

## Source17: circuit-derived OTA filter

Opt in with `schema_version = 17` and a backend-neutral circuit wave processor.
Controls, physical units, fixed quality, per-note/channel state and immutable
native job inputs are described in [CIRCUIT_SOURCE17.md](CIRCUIT_SOURCE17.md).
Rendering uses an explicit registered binary and matching remote worker; ordinary
inspection is source-only. The public candidate has fixed model/quality/lifecycle
proofs; serial public recovery and final Phase1compatibility acceptance are pending.
Earlier source1–16 retain their semantics and accepted pinned checkouts.
