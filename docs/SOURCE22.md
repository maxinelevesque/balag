# Source 22: coupled physical instruments

Source 22 adds explicit struck tine/bar, plucked string and struck plate banks.
It is enabled by default. Mechanics, ordinary production, workbench, finite
quality, installed-wheel/CLI/native gate 410 and full current/pinned
compatibility 414 are accepted; see [current status](STATUS.md). Earlier sources
retain their own paths. Inspect historical jobs with their pinned implementation.

```sh
balag schema instrument-v22 --json
balag --project examples/physical-keys/source context --bars 1-2 --detail notes --json
balag --project examples/physical-modal-palette/source score --json
```

Physical instruments declare a typed `mechanical` table, an envelope of
`{type = "mechanical"}` and explicit `quality.oversample` of 1, 2 or 4. There is no
amplitude ADSR resetting the resonator at each note. The instrument examples show
all controls with their units: tine,
string,
plate.

Each physical track requires an explicit policy, for example:

```toml
[tracks.voicing]
mode = "mechanical_keys"
sympathetic_keys = [57]

[[tracks.voicing.damper]]
at_q = [0, 1]
down = true

[[tracks.voicing.damper]]
at_q = [8, 1]
down = false
```

`down = true` holds the damper pedal. Keys, gates and pedal remain separate intent.
Sympathetic keys must be unstruck in the full track. One persistent bank owns the
track's resonators and shared body from project start to end. Repeating a key
retains its motion; release selects positive damping rather than freeing a voice.
Full history precedes a requested crop. Different physical tracks have separate
bodies; no coupling is inferred from proximity, pitch or a shared mix bus.

The source supports at most 32 distinct MIDI keys in 28..95, including sympathetic
keys, 4,096 performed notes and 600 seconds per bank. Tine banks have two modes per
key plus one body; string/plate banks have two to eight modes per key plus one body.
Coincident duplicate strikes and distinct updates colliding at the processing
block grid refuse. Unsupported high modes at the selected rate refuse; they are
never dropped. Touch shapes the force; zero touch produces no expected force
attack. Per-note gain, held/glide phrases and mutable physical geometry refuse.
Track gain/effects remain post-observation processing.

`output_volts_per_fs` calibrates voltage after sensing; it is not excitation force
or automatic normalization. Electrical gain remains separate. Low calibration
values can produce large outputs, so choose them explicitly and inspect headroom.
The quality evidence covers fixed cases, not every possible parameter combination.

Rendering requires a verified registered native bundle: `tine_bank_v1` uses the
accepted tine artifact; `modal_bank_v1` provides both string and plate models.
Pure schema/context/score inspection does not load DSP or native libraries. Normal
`job create --native-bundle`, remote production, workbench selection and capsule
commands carry exact required subsets and validate host/runtime identity.

The mechanical and
modal designs describe the equations and idealizations.
These are reduced models: finite applied forces, reciprocal coupling and sensing.
They do not solve hammer/pick contact, nonlinear cymbal motion, acoustic radiation
or a fitted hardware instrument. Contributions within a shared nonlinear bank
are not additive isolated-note stems. Engineering measurements and human musical
preference remain separate.
