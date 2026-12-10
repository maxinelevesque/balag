# Spectral instruments and shaping (source v12)

The source/schema/backend path and five source checks are implemented. Seven
actual audio checks are ready for the serial worker; none has executed yet.
Phase4is not accepted. See examples/waveform-controls-study for a complete tree.

A spectral instrument replaces graph/sample/operator/excitation bodies with
`spectrum`. It retains the v9amplitude envelopes, touch/modulation/macros, typed
controls and1/2/4×quality options. It supports up to64declared/live parameters.

```toml
[spectrum]
kind = "wavetable"
frames = ["round", "hollow"]
position = "$param:color"
gain = 0.7

[wavetables.round]
partials = [{harmonic = 1, level = 1.0}]

[wavetables.hollow]
partials = [
  {harmonic = 1, level = 0.6},
  {harmonic = 3, level = 0.3, phase_cycles = 0.25},
  {harmonic = 5, level = 0.1},
]
```

Declare1–8named frames and reference every frame once in the intended order.
Each recipe has1–64unique integer harmonics1–64, signed levels with absolute
sum in(0,1], and phase in cycles(default0). Position0–1morphs the frame sequence.
`tuning_ratio` defaults1and follows the note, including pitch modulation; gain
is a normalized factor. Tuning, gain and position accept typed references.

The renderer constructs2048sample float32periods plus64/32/16/8/4/2/1harmonic
mips. It retains absolute partial levels across mips, without normalization.
Immutable generated assets carry recipe/construction/library IDs, original owned
recipe provenance, raw sample hashes, geometry and measured mean/peak. Buffer
container derivatives are separately bound. Corrupt cache bytes are refused. Render output includes a bounded deterministic
asset capsule containing actual canonical float periods and backend buffer bytes.
Durable jobs publish/transfer that capsule alongside audio; optional AssetBackend
methods preserve the replaceable WAV backend interface. Portable receipts use the
exported capsule filename, not an ephemeral worker path.
These are owned mathematical tables, separate from samples/reference recordings.

Seven phase-coherent mip oscillators use triangular weights(two active at once).
A conservative continuous mip coordinate `log2(128*f/(0.45*R))`, clipped0–6,
crossfades away from high partials before they become unsafe. Fixed mip buffer
indices avoid a hidden sweep through unrelated frames when a mip changes. Frame
morphing uses adjacent equal-size buffers, with an endpoint sentinel. Out-of-band
fundamentals are muted. The finite lookup/quality/register limits still require
actual measurements; this is not an alias-free guarantee.

`kind="additive"` instead declares1–64partials as `{ratio, level, phase_cycles}`.
Ratios0.0625–64may be inharmonic; levels may reference typed controls. The sum of
worst-case absolute levels is at most1. Each sinusoid rolls off between0.4and
0.45of the processing sample rate. No wavetable recipes accompany this body.

Every v12body may add up to4ordered `[[wave_processors]]`, after literal modal
processors and before overall amplitude/event gain/pan. Their IDs are unique:

- `kind="tanh"` or `"fold"`: drive factor0.25–32(default1), bias-1–1(default0).
  `dc_block=true`(default) applies an explicit20Hz block with a sample-rate-aware
  coefficient. Disable it to inspect a raw transfer curve when appropriate.
- `kind="lowpass"` or `"highpass"`: resonant filtering with frequency20–20000Hz
  and reciprocal Q`rq`0.05–1(default1). Cutoff is bounded below0.45processing rate.
- All processors have wet/gain factors0–1(default1). These fields except dc_block
  can reference typed controls; processor-only parameters need no dummy graph node.
  Legacy graph/sample/parameter caps remain; new spectral bodies have64controls.

Resonance can boost peaks; no hidden AGC is added. Shape drive affects the voice
before its overall amplitude envelope. Quality1/2/4processes the entire voice at
that rate, then resamples deterministically to project frames. Full processing
precedes crop. Actual transfer/DC/filter/alias tests and bank/fixed-note auditions
are required before acceptingPhase4. Bounded context shows recipe IDs/counts and
processor settings, never generated sample arrays. Render receipts report actual
neutral assets and backend buffer hashes.

The first actual run67passed morph/crop, mip guard, shaping/DC, resonant/live
filter and alias cases. Raw table/native-sine comparisons differed by7.48e-5
(single sine) and1.59e-4(two partials), exceeding a guessed5e-5limit. Pinned
SC3.13uses a table-size-dependent integer phase clock: float32coefficient
`N*65536/R`, float32frequency product truncated to a phase increment. The native
sine has8192samples; our table2048. Requested440Hz becomes439.9999827and
439.9999380Hz, respectively. This predicts the small accumulating sample drift.
Clock-aware retest keeps the raw differences, bounds them from the primary code,
and independently verifies strict analytic residual, amplitude and initial/relative
phase. Portable asset/immutability checks were beyond the early failure and still
need execution. See backend-clock-research.json/intermediate-ci.json.

The severe2351Hz,drive8fold case measured unwanted power0.85555/0.05804/0.02187
at1/2/4× and magnitude errors2.5068/0.3057/0.2360against a384kHzreference.
Higher quality improves that case substantially but still leaves measurable
residue. Use these as declared limits, not a guarantee for arbitrary high drive.
