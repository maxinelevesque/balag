# Continuous production controls and gates (source v8)

Source v8 extends v7 with continuous instrument bases, automated effect fields,
master gain curves and gated ADSR voices. The declarative source remains backend
neutral. Older source versions keep their previous syntax, score shapes and
audio behavior; these additions require `schema_version = 8`.

All new lanes contain 1–64 absolute `[bar_coordinate, value]` points. Resolve
coordinates to `round((bar - 1) * bar_seconds * sample_rate)` and interpolate
linearly in native units between strictly increasing frames, holding endpoints.
Coordinates range from 1 through project bars+1. Distinct coordinates that round
to the same frame are rejected. Lanes replace the corresponding static value.
The existing note-onset parameter/gain lanes and v7 dB routing curves retain
their meanings.

## Instrument bases while notes sound

```toml
# arrangement.toml, on a graph-instrument track
continuous_parameters = { cutoff = [[1, 300], [2, 6500], [3, 800]] }
```

Each target must be a declared graph parameter, with lane values inside its
full declared bounds. Continuous bases override defaults and track constants.
Existing sine LFO routes add afterward, with the result clamped to parameter
bounds. All active voices follow project time, including overlapping voices
and notes begun before a crop.

Samples cannot have continuous graph controls. Unknown parameters, overlap with
an onset `parameter_automation` lane, and parameters captured by amplitude or
pitch envelopes are rejected, including transitive graph dependencies. Envelope
parameters remain fixed at note onset.

The first SuperCollider backend uses per-track control buses and control-rate
curves at a fixed 64-frame block size. Source knots are frame resolved; actual
synth controls and note/gate timing are block quantized. This does not promise
sample-accurate synthesis control. Source/score metadata and backend timing
metadata retain that distinction.

## Ordered effect curves

Effect tables on tracks, buses and the master can add an `automation` table:

```toml
effects = [
  { id = "edge", op = "saturate", drive_db = 3, output_gain_db = -3, automation = { drive_db = [[1, 0], [2, 12], [3, 3]] } },
]
```

| Operation | Automated fields and bounds |
| --- | --- |
| `highpass`, `lowpass` | `frequency`: 10..20000 Hz and strictly below project Nyquist |
| `saturate` | `drive_db`: 0..36; `output_gain_db`: −60..12 |
| Finite `delay` on tracks/buses | `wet`, `decay`: 0..1 |

Operation, delay time and tap count remain structural. Master delay is still
unsupported. Saturation and delay gains are evaluated per sample. Delay uses
output-time values:

```text
y[n] = (1 - wet[n]) * x[n]
       + wet[n] * sum(decay[n]^(k - 1) * x[n - kD], k=1..taps)
```

Automated filters use causal second-order Butterworth biquads with transposed
DF-II state. Coefficients update every 64 project frames, preserving state
between updates and across crops. There is no implicit smoothing,
normalization or limiter. A separate `AutomatedEffectProcessor` streams one
operation at a time with bounded state; static chains retain the old processor.

## Master gain and contribution stems

```toml
# balag.toml
master_gain_automation = [[1, -12], [2, -3], [3, -9], [5, -12]]
```

This lane replaces static master gain with absolute −60..12 dB values and v7
per-sample dB interpolation. It scales the direct/return sum before master
effects. The same full-project curve scales every exported contribution.
Combined direct and return stems therefore still sum to `pre_master_mix` /
`dry_mix`, within floating-point rounding. A nonlinear master chain prevents
attributing final processed output back to individual tracks.

All processing starts at project time zero before crops. Solos retain selected
sender isolation. Output length remains fixed, including truncation of effect
and envelope tails. Master edits reuse raw/inserted tracks and processed buses.
Cache identities bind upstream audio, resolved curves, timing, processor
implementation and relevant library versions. Sample provenance remains checked
before downstream cache reuse.

## Gated ADSR envelopes

```toml
# instrument file
[envelope]
type = "adsr"
attack = 0.02
decay = 0.12
sustain = 0.45
release = 0.7
```

ADSR requires attack 0.0001..5 seconds, decay 0.001..8 seconds, sustain 0..1 and
release 0.001..16 seconds. Declared parameter references can supply values in
the corresponding units/ranges and remain onset captured. Peak is 1 and curve
is explicitly −4. Graphs and samples may use ADSR.

Each event is an independent polyphonic voice. Its pattern-slot `duration_beats`
sets gate-off relative to note start, converted through tempo. Early gate-off
releases from the current envelope level. Releases may overlap later notes or
cross bar boundaries, and truncate at the fixed project end. Backend gate timing
shares SuperCollider's 64-frame quantization. The legacy attack/decay envelope
is unchanged; v8 may explicitly name it `type = "percussive"`.

## Example and verification

V8 scores use schema 7 with resolved control, gate/envelope, effect and master
metadata. Render/report schema 4 retains separate direct and return groups and
adds the new processing/control/master metadata.

`examples/production-controls-study` has two tracks and a shared bus over four
bars at 24 kHz. Its held voice uses ADSR and project-time cutoff/level movement;
track saturation, bus delay/filter fields, routing gains and master gain/effects
all change. Bars 3–4 leave time for release and echo tails. It is an isolated
integration study; accepted compositions stay unchanged.

```sh
balag --project examples/production-controls-study score --json
balag --project examples/production-controls-study render --stems --json
balag --project examples/production-controls-study render --solo track:glass --bars 2-3 --json
```

Layer-specific audio tests establish held-note control movement, ADSR behavior
and dynamic effect math/state. Integration tests verify known-stream master
order, full/crop and repeat identity, solos, contribution sums and cache
separation. They emit compact `PRODUCTION8_AUDIO_VERIFICATION` records. Execution
evidence is recorded separately; no audio tests should run on a small shared development machine. These
measure processing behavior, not listener preference or milestone qualification.

Verified remotely on `4e6647c` in
CI run 34:
all 389 tests pass without skips, including nine real-audio v8 records. Fresh
Afterimage full/excerpt WAV hashes remain unchanged. Portable results:
verification.json.
