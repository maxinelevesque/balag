# Excitation, ringing bodies and plucked strings (source v11)

Targeted run61/b3ff12d passes seven source/component and six actual audio tests.
Musical auditions and full compatibility are accepted at258a8f2/runs65–66:
635current+27pinned tests and all serial musical jobs pass. See
synthesis-phase3-v1/ACCEPTANCE.md.
This is physically motivated synthesis, without an acoustic-realism claim.

A body instrument declares the usual v9 amplitude envelope/controls plus separate
`excitation` and `resonator` tables. See `examples/resonant-controls-study`.

```toml
[excitation]
kind = "impulse"
level = 0.3

[resonator]
kind = "modal"
gain = 0.5
modes = [
  {ratio = 1.0, level = 0.6, decay_seconds = 1.5},
  {ratio = 2.76, level = 0.4, decay_seconds = 0.7},
]
```

Excitation may be an impulse, seeded noise burst, or registered promoted mono
`sample`. Noise/sample require `seconds` (0.0001–0.1); optional `cutoff_hz`
filters before excitation. Level is0–1, multiplied by per-note touch raised to
`touch_curve` (default1), separately from event gain. Duration captures at onset;
its parameter cannot be driven by a held-note lane. Level/cutoff can vary live.
Sample excitation plays at its own rate/pitch through the finite burst envelope.
Only the declared burst prefix plus interpolation guard frames is loaded;
nonempty mono material is limited to384kHz. Sample bytes/provenance bind raw
caches and portable jobs. Candidates and
analysis-only references, including copied reference bytes, are rejected.

A modal bank has1–16positive-ratio modes, normalized nonnegative weights with a
positive sum at most1, and individual60dB ring times0.02–16seconds. Overall
`tuning_ratio`, `decay_scale` and `gain` accept typed parameters. Ratio follows
the note including pitch modulation. Modes above0.45of the processing sample
rate are muted; their internal frequencies are bounded to keep filters stable.
Core response is impulse-normalized. Noise/sample and continuous processor input
use an explicit24000/processing-rate scale; this avoids accidental growth with
quality setting. It does not promise equal stochastic spectra at every rate.

`resonator = {kind = "pluck", decay_seconds = 3, damping = 0.5}` selects the
plucked model. Damping is a stable0–0.95loop-filter coefficient; gain defaults0.5.
Tuning follows the note and optional ratio, bounded20Hz to one quarter of the
processing rate. The lowering subtracts the loop filter's analytic phase delay
at the requested fundamental. Actual tuning across220/440/880Hz and damping0/.5/.8 measures
within8.9cents in run61; this finite set is not a universal accuracy guarantee. The pinned SC3.13source captures one delay period of excitation on
its initial trigger; later control changes do not retrigger it. Decay describes
feedback echoes; damping removes high frequencies and can shorten actual rings.

Any v11graph/sample/operator body may add up to two `[[body_processors]]` literal
modal banks, each with a unique ID and optional `wet` (default1). They apply in
order before the overall amplitude. Processor fields are literal in this slice;
body-instrument controls can be typed/live. Wet0must preserve bypass audio.

Quality accepts integer1/2/4processing, with explicit resampling to project frames.
The overall amplitude owns voice lifetime; its release and the fixed project end
can truncate a nominal model tail. Budget tail bars deliberately. No resonator
state is restarted for a requested crop: the full performance runs first.
`score`, bounded `context` and render receipts expose bodies, guards and actual
processing rates. The underlying engine remains replaceable.

Actual known-signal evidence: single mode440.00136Hz, a half-second decay of
-30.0000067dB for a declared1second60dB ring; weighted330/660/990Hz modes agree
within0.00063and above-band muting is bit-exact. Seeded noise repeats/crops are
bit-exact and changed seed changes samples. Initial pluck capture admits frame40
but rejects frame100at a54.55sample period. Registered own-sample excitation and
a modal processor run; wet0is a bit-exact bypass. Live damping changes audio
inside a held note. See synthesis-phase3-v1/known-signal-ci.json. The next actual
run also checks pluck echo decay/tail behavior and delivers the musical palette.
