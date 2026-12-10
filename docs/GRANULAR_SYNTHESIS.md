# Granular instruments (source v13)

Implementation is a remote-test candidate. Source checks pass; actual grain/audio
behavior is not verified yet. Own-render resampling is implemented but awaits
actual verification; the musical palette is still required before acceptance.

A `granular` body replaces graph/operators/spectrum/excitation. It consumes one
immutable promoted mono sample. Never use reference audio or its derivatives.
Shared expression, macros, body/wave processors and1/2/4×quality remain available.
Inspect `balag schema instrument-v13 --json` and `balag context --view voices`.
The source-only `examples/granular-controls-study` uses a placeholder sample ID;
prepare owned sample bytes before rendering it. Worker tests do that explicitly.

```toml
id = "halo"
[envelope]
type = "adsr"
attack = 0.1
decay = 0.3
sustain = 0.8
release = 1.0
[granular]
sample = "YOUR-PROMOTED-SAMPLE-ID"
root_frequency_hz = 440
envelope = "hann"
seed = 73
max_grains = 32
density_hz = 12
duration_seconds = 0.2
position = 0.3
scan_cycles_per_second = 0.03
position_spread = 0.15
pitch_ratio = 1
pitch_spread_semitones = 0.5
output_channels = 2
pan_spread = 0.7
gain = 0.25
interpolation = "cubic"
[quality]
oversample = 2
```

The sample's declared root controls note transposition, independently from
`pitch_ratio`. Playback ratio is guarded to1/64–64; cubic interpolation is not
an anti-alias guarantee. The backend compensates the source/server sample-rate
ratio exactly once. The source sample must be mono,4+frames,≤384kHz,≤120seconds
and≤32MiB. References are rejected by existing immutable sample policy.

All numerical controls except root/seed/capacity/channel count accept `$param:id`
references with bounded shared modulation and continuous lanes. Parameter units:
density=`hz`, duration=`seconds`, pitch spread=`semitones`; other controls use
`dimensionless`. Scan's number means normalized sample cycles per second,
including negative values. Position and position spread are normalized fractions.
Raw controls remain available alongside author-defined musical macros.

Regular audio impulses begin at each note's onset, with sample-offset aligned
output. Density changes retain phase. Gate/control changes retain the declared
backend control quantum; the creation offset is applied to the voice output.
Controls latch at grain creation; position combines the base position, integrated
note-local scan and signed seeded spread, then wraps0–1. Each grain's sample read
also wraps. Independent position/pitch/pan hash streams use the actual grain
counter and exact bounded per-event seeds; they repeat after1,048,573grains.
No hidden random scheduling or overlap loudness normalization is applied.

The worst-case density×duration, including parameter extrema, plus two spare
slots must fit literal `max_grains`8–128. Gated amplitude envelopes are required.
Gate-off stops new grains; existing grains finish under the global release.
Short releases deliberately crop them. Finite project/tail geometry still applies.
Mono output uses existing track pan; explicit stereo uses equal-power per-grain
pan followed by stereo balance. Nonzero per-grain pan spread requires stereo.
Every crop is taken after full prior voice/effect state, preserving source history.

Primary engine capability references: [GrainBuf](https://doc.sccode.org/Classes/GrainBuf.html)
and [Hasher](https://doc.sccode.org/Classes/Hasher.html). Source exposes balag
semantics; engine unit names and the small counter wrapper stay in backend code.

## Own rendered material

On the authorized serial worker:

```sh
balag --project granular-project sample resample own-source-project \
  --bars 1-2 --solo piano --root-frequency-hz 440 --sample-rate 24000 --json
```

This requires the worker opt-in `BALAG_AUDIO_WORKER=1`. The selected own source is
frozen into a durable render job; existing sample/reference exclusions run before
cache hits. Its runtime, implementation, selection, canonical audio hash and
render receipt bind the promoted sample. Stereo arithmetic mean is converted to
mono float32 with fixed soxr resampling; no loudness normalization is applied.
`root-frequency-hz` is your declared musical root, not an inferred pitch estimate.

The ignored `.balag-cache/resampling/<id>` retains frozen source/job, canonical
render, completed raw work, portable checkpoint, converted mono and receipt.
A repeated identical request verifies and reuses these bytes/receipts. Failed
renders retain completed work for retry. Recipe/source/runtime/conversion edits
create a distinct identity. Returned `sample_id` can enter the granular body;
portable jobs carry its authorized sample bytes and hashed private lineage.
No listener, sample-generation API or new cloud resource is involved.
