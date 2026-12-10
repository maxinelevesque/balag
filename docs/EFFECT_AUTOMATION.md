# Continuous effect controls (source v8)

Source v8 allows absolute value lanes on track inserts, shared bus effects and
master effects. Existing source versions and static effect processing keep their
previous behavior. A chain with an active effect lane uses the separate
`AutomatedEffectProcessor`; static operations within that chain preserve their
written order and use the same mathematical vocabulary.

```toml
# Inside a track's effects array (source v8)
effects = [
  { id = "color", op = "lowpass", frequency = 1200, automation = { frequency = [[1, 600], [3, 5000], [5, 900]] } },
  { id = "echo", op = "delay", time_beats = 0.75, taps = 3, automation = { wet = [[1, 0.1], [5, 0.5]], decay = [[1, 0.2], [5, 0.7]] } },
]
```

Every lane contains 1–64 `[bar_coordinate, value]` points. Coordinates are
strictly increasing, finite and within 1 through project bars + 1. Each maps to
`round((bar_coordinate - 1) * bar_seconds * sample_rate)`; distinct coordinates
must also resolve to strictly increasing frames. The last point may be at the
one-past-last frame. Values interpolate linearly in native units between resolved
frames and hold the first/last value outside their interval. A lane replaces its
static value. It does not add an offset or change source note onsets.

| Operation | Continuous fields | Bounds |
| --- | --- | --- |
| `lowpass`, `highpass` | `frequency` | 10–20000 Hz, strictly below project Nyquist |
| `saturate` | `drive_db`, `output_gain_db` | 0–36 dB; −60–12 dB respectively |
| `delay` | `wet`, `decay` | 0–1 each |

Operation, delay time and tap count remain structural. Delay remains unavailable
on master chains. Unsupported fields, unknown operations, booleans used as
numbers and nonfinite values are rejected. This introduces no feedback, implicit
normalization, limiter, coefficient smoothing or additional wet/dry compensation.

## Sample levels and output-time delay

Saturation evaluates each output sample and channel independently:

```text
y[n] = tanh(x[n] * 10^(drive_db[n]/20)) * 10^(output_gain_db[n]/20)
```

For a delay with fixed offset `D` and finite tap count, controls apply at the
**output** sample, including already sounding tails:

```text
y[n] = (1 - wet[n]) * x[n]
       + wet[n] * sum(decay[n]^(k - 1) * x[n - k*D], k = 1..taps)
```

The source input at each delayed position remains unmodified history, so this is
feedforward processing. The first delayed tap has coefficient `wet[n]`, including
when decay is zero. Stereo channels do not feed one another.

## Filter timing and state

Automated filters are causal second-order Butterworth biquads with
`Q = 1/sqrt(2)`, in transposed direct form II. Frequency is sampled at project
frames 0, 64, 128, …; coefficients remain fixed for the following 64 frames.
The two state values per channel persist across coefficient changes. Large
frequency changes can produce transients; no smoothing is implied. Other effect
levels are evaluated per sample rather than at these filter control boundaries.

Processing always begins at project frame zero, over the complete stereo
performance, before bar cropping. Track, shared-return and master stages retain
their routing order. Output length remains exactly the project frame count;
tails cross internal bar boundaries and truncate at the project end. Empty end
bars reserve audible tail space. Solos and master/stem sums follow the source-v8
render contract, including any master gain curve before master effects.

## Implementation and verification

The first `StreamingEffectProcessor` streams one effect at a time in bounded
8192-frame blocks. Intermediate files retain float64 PCM; the final file uses
float32 PCM. A delay holds at most `taps * D` stereo samples, further bounded by
the fixed project length. It allocates no whole-project envelopes or audio
arrays. Cache identity binds processor and lane-helper source hashes, numerical
library versions, block size and filter control interval; orchestration also
binds upstream audio, resolved curves, sample timing and fixed length. Entirely
static chains retain their existing ffmpeg processor.

Lightweight tests validate field bounds, frame rounding, the 64-point limit,
structural-field rejection and numerical-import boundaries. Three remote serial
audio tests compare sample-varying saturation and delay against independently
calculated curves, demonstrate output-time coefficients, measure filter sweep
rejection, verify preserved filter state against a Butterworth impulse response,
and check ordered mixed chains against an independent SOS/tap reference. They
also check constant-lane parity with the static backend and exact repeats.
Numerical records use `EFFECTS8_AUDIO_VERIFICATION` JSON. Completed remote results
belong in project status/evidence; source tests alone do not verify audio. Do not
run the audio tests on a small shared development machine.

Verified remotely on `4e6647c` in
CI run 34:
all 389 tests pass without skips, including nine real-audio v8 records. Fresh
Afterimage full/excerpt WAV hashes remain unchanged. Portable results:
verification.json.
