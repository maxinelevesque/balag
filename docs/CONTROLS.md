# Named synth controls (source v3)

Set `schema_version = 3` in `balag.toml` to opt into named graph parameters
and automation sampled at note onset. Source v3 also supports v2's ordered
`master_effects` chain. Source v1/v2 grammar, source identities and serialized
scores retain their previous behavior.

An instrument declares at most 16 parameters. Each name uses the same stable-ID
grammar as graph nodes: a lowercase letter followed by up to 47 lowercase
letters, digits, underscores or hyphens. For example:

```toml
id = "grain"
output = "filter"

[parameters.cutoff]
default = 1200
min = 100
max = 8000
unit = "hz"

[parameters.decay]
default = 0.3
min = 0.05
max = 1
unit = "seconds"

[envelope]
attack = 0.003
decay = "$param:decay"

[[nodes]]
id = "osc"
op = "saw"
frequency = "$frequency"

[[nodes]]
id = "filter"
op = "lowpass"
input = "osc"
frequency = "$param:cutoff"
```

The exact declaration fields are `default`, `min`, `max`, and `unit`. Values
must be finite, within −96000..96000, and satisfy `min <= default <= max`.
Units are `hz`, `seconds`, and `dimensionless`; `hz` and `seconds` ranges
must be strictly positive. A reference in a graph's `frequency` input or a
pitch envelope's `start`/`end` input requires `hz`; a `seconds` input or
percussive envelope time requires `seconds`. Other graph inputs can consume
any declared unit. These are direct-use checks, without dimensional analysis
or range inference through graph arithmetic.

Envelope references must have their entire declared range within the existing
limits: attack 0.0001..5 seconds and decay 0.001..8 seconds. The renderer still
starts one percussive attack/decay envelope for each event and frees that
event's synth after decay. Pattern slot duration does not gate or release a
note. A long envelope can overlap following notes. There is no ADSR/gate mode.
`$frequency` retains its note-frequency meaning; graph node references still
refer to earlier nodes. Unknown and unused parameter declarations are errors.
Samples do not support named parameters in this version.

Tracks can override defaults and add automation:

```toml
[[tracks]]
id = "grain"
instrument = "grain"
gain_db = -15
parameters = { cutoff = 900, decay = 0.24 }
parameter_automation = { cutoff = [[1, 350], [5, 6000], [9, 700]], decay = [[1, 0.12], [5, 0.65], [9, 0.2]] }

[[tracks.regions]]
bars = [1, 8]
pattern = "opening"
```

Coordinates are one-based bar positions: `1` is the beginning of bar 1,
`1.5` is halfway through that bar, and `bars + 1` is the end of the project.
Each lane has 1..1024 strictly increasing finite coordinates inside that
interval. Values must fit the named declaration. Linear interpolation uses
the declared units directly: a frequency ramp is linear in hertz. The first
and last values hold beyond their coordinates.

At each note onset, resolution starts with instrument defaults, applies track
overrides, then applies each automation lane as an absolute value. An automated
lane supersedes its track override, including before its first point. For the
example above, an onset at coordinate 1.5 receives cutoff 1056.25 Hz and decay
0.18625 seconds. A sounding note keeps its onset values; a later ramp point
does not change it. Existing `gain_automation` continues independently as
additive dB offsets. Regions have no parameter overrides.

`balag score --json` emits score schema 2 with `source_schema_version: 3` and
each event's resolved `parameters` map. Legacy source v1/v2 scores remain
schema 1 and omit that map. One SynthDef per track has safe `p_NAME` controls;
each event passes its resolved values. Controls are included in track cache
hashes. A parameter change rebuilds the affected performance cache, while a
master-only change reuses it.

Render manifests keep the schema 2 master/stem contract and record
`source_schema_version: 3`. Processing runs over the full performance before
bar crops. Stems are post-master-gain, pre-master-effects and sum to `dry_mix`;
they need not sum to the processed mix. The dry render retains v3 event controls.
Revision snapshots and source diffs preserve declarations, lanes and resolved
event changes through the existing musical-source whitelist.

`examples/controls-study` is a sample-free eight-bar demonstration with one
pitched voice, a cutoff phrase and a decay phrase. Inspect it with:

```sh
balag --project examples/controls-study lint --json
balag --project examples/controls-study score --json
balag schema instrument-v3 --json
balag schema arrangement-v3 --json
balag schema project-v3 --json
```

Remote serial audio tests render this example, compare a refreshed performance,
full/cropped dry and processed mixes, and isolate cutoff band balance and decay
tail energy with deterministic noise. These numerical checks establish control
behavior, not listener preference. Continuous automation of sounding notes,
LFOs, modulation routes, effects sends, track effects, gated envelopes and
sample controls remain outside this slice.

Source v4 extends these controls with [per-note LFO routes](MODULATION.md).
Their continuous within-note motion is separate from the onset-sampled lanes
described here; it does not change v3 behavior.
