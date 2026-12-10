# Dynamics and depth (source v14)

The implementation now includes compression, detector routing/reduction traces,
chorus, stereo motion, allpass diffusion and a small feedback reverb. Six source
checks pass; nine actual audio cases are written but have not executed yet.
Phase6 acceptance is still pending behind the active Phase5full compatibility run.

```toml
[[tracks.effects]]
id = "breathing"
op = "compressor"
sidechain_track = "kick"
threshold_dbfs = -28
ratio = 6
knee_db = 3
attack_seconds = 0.003
release_seconds = 0.18
makeup_gain_db = 0
wet = 1
```

The detector reads the named track after its complete insert chain, before master
gain. Omitting `sidechain_track` uses this effect's own input. One linked stereo
peak envelope controls both channels. Attack/release coefficients are
`exp(-1/(seconds*sample_rate))`, with separate rising/falling branches. The level
curve has hard or quadratic soft knee, then explicit makeup and linear dry/wet.
No lookahead, auto gain, hidden limiter or true-peak guarantee is implied.

All seven numeric fields support existing source-native continuous effect lanes.
Bounds: threshold-60–0dBFS, ratio1–20, knee0–24dB, attack0.1ms–1s,
release1ms–5s, makeup-24–24dB and wet0–1. Geometry/topology is fixed; changing
sidechain identity requires a source revision. References must name tracks, with
no explicit self-reference/cycle; omit the field for self input detection.

Dependencies process in a deterministic topological order. Solo keeps selected
audible contributions while rendering required detector-only tracks. Bus/master
compression may also use post-insert track detectors. Detector hashes invalidate
target caches; input/control/runtime/geometry, output and trace hashes bind each
stage. Full-state rendering precedes crops; detector state is not restarted at
bar boundaries. Original source versions retain their renderer paths.

`balag score --json` exposes `dynamics`; `balag context --detail mix --json` shows
the graph and effect controls. Render receipts expose `dynamics.selection` and
per-stage summaries. `dynamics_artifacts` points to gain-reduction JSON; durable
jobs export those files with portable names and source/runtime/byte receipts.
Traces contain min/mean/max dB before makeup/wet in explicit frame windows:
nominal100Hz, adaptively coarser to stay within2048rows. At most32compressors per
project keep traces/stems inside existing stage bounds.

Cache hits verify both audio and trace bytes against a sealed binding. A partial
raw-cache return that lacks its trace sidecar must recompute that audit stage;
a completed render-stage checkpoint retains trace bytes directly. This is not an
arbitrary saved detector/oscillator-state checkpoint.

Shared bus/master nonlinear processing does not decompose into independent wet
track stems. Existing track-plus-bus contributions still sum to the pre-master
mix; a processed master is not promised to equal that additive decomposition.
See `examples/dynamics-controls-study` for the first source-only sidechain study.

## Spatial effects

All are source-native ordered effects on tracks, buses or master. The live fields
are `wet`/`output_gain_db` for chorus/diffuser/reverb, and `position`/`depth`/`wet`
for motion. Delay geometry, modulation rate/phase and feedback geometry remain
literal; source revisions change them. Stateful processing always begins at
project time zero before cropping. No new server/plugin is required.

| op | Declared controls | Semantics |
|---|---|---|
| `chorus` | voices1–4, delay_seconds1–100ms, depth_seconds0–30ms, rate_hz0.01–8, stereo_phase_cycles0–1, wet, output_gain_db | Mean of per-voice feedforward fractional delays; fixed voice phases and project clock, linear interpolation. Delay extrema remain positive and≤150ms. |
| `stereo_motion` | position-1–1, depth0–1, rate_hz0.01–8, phase_cycles0–1, wet | Project-time sine balance trajectory; sqrt(2)-normalized equal-power channel gains, unity at center. |
| `diffuser` | delays_seconds1–8values within1–200ms, coefficient-0.8–0.8, stereo_offset_seconds0–10ms, wet, output_gain_db | Ordered allpass bank: y=-g*x+delayed_state, new_state=x+g*y. Integer rounded delays and independent stereo state. |
| `reverb` | room_size0.5–2, predelay_seconds0–100ms, decay_seconds0.1–12, damping_hz100–20000/below0.45rate, wet, output_gain_db | Four-line orthogonal feedback network; nominal per-line decay, nonexpansive damping and explicit dry/wet/output. |

The reverb's base delays are29.7/37.1/41.1/43.7ms, scaled and rounded to actual
sample frames. Hadamard/2mixing is orthogonal. Per-line gains are
`exp(-ln(1000)*actual_delay_seconds/decay_seconds)`; each is below1. The damping
pole is `exp(-2*pi*damping_hz/sample_rate)`. Receipts expose actual delay frames,
feedback gains and output peak; nominal per-line decay is not a promise of every
frequency's whole-room T60. Predelay affects the wet input only.

Default spatial output gain is0dB. Chorus uses a static average of its voices;
there is no dynamic loudness normalization. Motion can boost one channel by up
to sqrt(2). Feedback/allpass energy behavior does not guarantee peak headroom.
Linear interpolation is not an anti-alias guarantee. Finite project geometry
truncates tails; provide silence/fades in the arrangement when needed. No acoustic
realism or artistic preference is inferred from these algorithms or tests.
