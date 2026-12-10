# Continuous voice controls and gated envelopes (source v8)

The four-bar `examples/voice-controls-study` combines a held saw voice, a moving
filter, project-time level controls, note-local tremolo and ADSR releases. Source
v1–v7 retain their earlier source and sound contracts.

```toml
continuous_parameters = { cutoff = [[1, 500], [3, 6000], [5, 900]] }
```

A track may continuously control its graph instrument's declared parameters.
Each lane contains 1–64 absolute `[bar_coordinate, value]` points in declared
units and bounds. Coordinates must increase and round to distinct project sample
frames. The curve holds its first/last values outside the knots and interpolates
linearly in native units. A lane overrides parameter defaults and track constants.
An existing sine LFO then adds to that moving base and clamps the result to the
declared range. The LFO still restarts independently for each note.

Continuous lanes follow project time: every active voice reads the same track
curve, including overlapping releases and voices that began before a requested
crop. Onset `parameter_automation` and continuous control cannot target the same
parameter. Amplitude-envelope inputs and pitch-envelope inputs capture their
values at onset, so they cannot be continuous targets. This restriction includes
indirect arithmetic dependencies feeding a pitch envelope. Sample instruments
do not support continuous parameter lanes.

The first backend uses one shared control-bus writer per automated track, before
its voices, and `In.kr` reads in each voice. It rounds compiled frame knots to
the nearest 64-frame control block; when knots collide, the later source knot
wins. A held initial value is inserted at project frame zero when needed.
Source metadata retains the original rounded sample frames. Backend timing
metadata reports 64-frame blocks and up to two control blocks of timing tolerance,
including NRT event dispatch. Synth control and gate timing are not sample
accurate. Full performances run before cropping so crops retain control state.

```toml
[envelope]
type = "adsr"
attack = 0.02
decay = 0.15
sustain = 0.65
release = 0.7
```

Source v8 graph and sample instruments may opt into ADSR. Attack is 0.0001–5
seconds, decay 0.001–8 seconds, sustain 0–1, and release 0.001–16 seconds. Named
parameter references on graphs retain the declared units/ranges and onset behavior;
samples use literal envelope values. The
peak is 1 and the envelope curve is explicitly -4.

Each pattern event creates an independent voice. Its gate closes at note onset
plus that pattern slot's `duration_beats`, converted through project tempo. A
held gate remains at the sustain level after attack and decay. Early gate-off
releases from the current envelope level; it does not finish the attack first.
Releases can cross bars and overlap later voices. Audio still truncates at the
fixed project end, and sample playback still ends when the sample data ends.

The old attack/decay envelope keeps its percussive behavior and ignores slot
duration. Source v8 can explicitly name `type = "percussive"`; omission remains
the compatible syntax. ADSR gate controls and scheduled gate-off messages are
created only for ADSR instruments.

Scores expose continuous source curves separately from onset event parameter
values and include envelope/gate-off metadata. Render reports identify actual
backend timing. Source curves, tempo, envelope definitions and implementation
identities participate in raw synthesis caches. Downstream inserts, buses,
master processing and exported contributions retain the full controlled voice
performance. Real audio verification runs serially on the remote worker;
numerical movement and envelope checks do not establish musical preference.

Verified remotely on `4e6647c` in
CI run 34:
all 389 tests pass without skips, including nine real-audio v8 records. Fresh
Afterimage full/excerpt WAV hashes remain unchanged. Portable results:
verification.json.
