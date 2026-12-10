# Continuous note modulation (source v4)

Source `schema_version = 4` extends named controls with up to eight `modulations`
on a graph instrument. The short `examples/modulation-study` voice combines
tremolo and a moving cutoff within each percussive note. Its long decay is still
an AD envelope: a pattern slot is not a gate or a sustain instruction.

```toml
[[modulations]]
id = "brightness"
target = "cutoff"
shape = "sine"
period_beats = 1
depth = 1600
phase_cycles = 0.25
reset = "note"
```

Each route targets one declared named parameter; route IDs and targets must each
be unique. `shape` defaults to `sine`, the only supported shape. `period_beats`
is 0.25–64 quarter-note beats, independent of the bar meter. Its rate in Hz is
`tempo / 60 / period_beats` (at most 20 Hz at 300 BPM). `depth` is a nonnegative
amplitude in the target's units, no larger than `max - min`. `phase_cycles` is
0–1 (default 0); a quarter cycle starts at the positive peak. `reset` is `note`
(the only supported value).

The compiler resolves each note's base using parameter defaults, track constants,
then the lane value sampled at that note's onset. While that note sounds:

```text
effective = clamp(base + depth * sin(2*pi*(elapsed_seconds*tempo/60/period_beats
                                        + phase_cycles)), min, max)
```

`elapsed_seconds` starts at the individual note's onset. Overlapping notes have
independent waves. Rate follows the project tempo, but phase is not locked to the
project timeline or bar grid. Changing an onset lane does not continuously move
the base of an already sounding note. The resulting parameter is clipped to its
declared bounds before graph evaluation; nonlinear expressions downstream may
change its audible shape. Clipping is not a proof of bounds on whole expressions.

Parameters used in ordinary graph inputs, arithmetic and oscillator/filter
frequency can be modulated. Any parameter also used by amplitude envelope attack
or decay, or by pitch-envelope start/end/seconds, is rejected as a target. This
includes indirect arithmetic dependencies feeding a pitch envelope. Those inputs
capture initial values; untargeted controls there retain v3 onset behavior.
Samples do not support modulation or named controls.

`balag schema project-v4|instrument-v4|arrangement-v4 --json` publishes structural
schemas. Source v1–v3 reject routes. Their source and score identities remain
unchanged. A v4 score has `schema_version: 3`, `source_schema_version: 4`, and
event `parameters` containing onset **base** values. Its top-level `modulations`
map is keyed by track ID and contains normalized route specifications, parameter
bounds, units and derived `rate_hz`; routes are not copied into every event.
Render manifests remain schema 2 and identify source version 4. Routes, phase and
tempo participate in stem cache identities. Crops slice the complete performance
and therefore preserve an already running note's modulation phase. Master
processing preserves the controls and routes; exported stems sum to the dry mix.

This slice adds no gated ADSR, random/triangle waves, global continuous automation,
effects sends, listener calls or sample-generation requests. Numerical audio
verification runs serially on the remote worker; measured movement does not
establish listener preference or artistic quality.
