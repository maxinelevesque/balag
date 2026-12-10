# Per-track inserts (source v5)

Source v5 extends v4 with an optional ordered `effects` array on each track.
It adds no new synth graph operations or backend-specific source. Existing v1–v4
syntax, source identities, score shapes and audio semantics remain unchanged.
The `project-v5`, `instrument-v5` and `arrangement-v5` schemas are available via
`balag schema TOPIC --json`; instrument v5 has the same capabilities as v4.

```toml
# balag.toml
schema_version = 5
# ... existing project settings ...

# arrangement.toml
[[tracks]]
id = "glass"
instrument = "glass"
effects = [
  { id = "body", op = "saturate", drive_db = 6, output_gain_db = -3 },
  { id = "echo", op = "delay", time_beats = 0.75, taps = 4, decay = 0.55, wet = 0.35 },
  { id = "air", op = "lowpass", frequency = 5000 },
]
# ... regions ...
```

Each track allows at most eight effects, evaluated in written order. Every
effect needs a stable ID, unique within its track. Reusing an ID on another
track is allowed. Unknown fields, unsupported operations, nonfinite numbers,
bools used as numbers, and out-of-range values are rejected.

| Operation | Arguments and bounds |
| --- | --- |
| `highpass`, `lowpass` | Required `frequency`: 10–20000 Hz, strictly below project Nyquist |
| `saturate` | `drive_db`: 0–36, default 0; `output_gain_db`: −60–12, default 0 |
| `delay` | Required `time_beats`: 0.125–8 quarter-note beats; integer `taps`: 1–8, default 3; `decay`: 0–1, default 0.5; `wet`: 0–1, default 0.25 |

The filters and saturation use the exact existing master vocabulary and
bounds. Filters are causal second-order filters. Saturation is independent
`tanh(x * 10^(drive_db/20)) * 10^(output_gain_db/20)` per channel. Operations can
change the level; there is no implicit normalization, limiter or gain correction.
Delay is track-only; master chains still reject it.

## Signal flow and tails

The synthesis backend renders complete raw tracks with existing per-event gain
and pan already applied. Inserts then process each complete stereo track from
project time zero. Master gain applies **after** all track inserts. These
contributions sum to `pre_master_mix`; the ordered master chain processes that
sum. Solo renders follow the same path for the selected track. Bar crops are
slices of the complete performance after all processing, preserving delay and
filter state from earlier bars.

Delay is finite feedforward processing, with no feedback or ping-pong. For a
sample rate `R`, tempo `T` and quarter-note delay `b`, its actual offset is
`D = round(b * 60 / T * R)` frames. Each stereo channel separately obeys:

```text
y[n] = (1 - wet) * x[n]
       + wet * sum(decay^(k - 1) * x[n - k*D], k = 1..taps)
```

Input before project time zero is silence. The first delayed tap has gain
`wet`, even when decay is zero; later taps then vanish. Wet=1 removes the
original signal; wet=0 preserves it. The channels never feed one another.
Several taps can increase the peak level above the input level.

Output length stays exactly the project duration. Tails continue across bar
boundaries within that duration and truncate at the project end. Reserve empty
end bars if tails should finish audibly. There are no shared buses, sends or
returns in this version. Source onset automation and per-note LFOs keep their
existing meanings; inserts add no continuously automated controls or echo
score events.

## Scores, stems and caches

V5 scores use score schema 4 / `source_schema_version=5`. Events retain their
v4 onset bases and the existing `modulations` map. `track_effects` maps every
track to its canonical `chain`, `resolved_chain` (including delay frames and
actual rounded `time_seconds`), stage, time origin, finite delay mode and tail
policy. Derived metadata is not synth graph data.

V5 render manifests use schema 3 / source 5. Exported `stems` are processed
track contributions **after inserts and master gain, before master effects**.
They sum to `dry_mix`, whose alias is `pre_master_mix`, within floating-point
rounding. This name does not imply absence of track effects. The manifest
explicitly reports `stem_stage`, `stem_sum_target`,
`stem_sum_to_pre_master_mix_guaranteed` and `stem_sum_to_mix_guaranteed`.
With a nonempty master chain the stems do not sum to the processed `mix`.
There is no claimed attribution of nonlinear master output to individual tracks
and no raw-stem export in this slice. Analysis and stem views use these same
stages; original note-onset timing diagnostics do not predict echo taps.

`track_cache` always identifies raw performances. `insert_cache` identifies
processed tracks; empty chains bypass processing exactly and use the raw hash.
Insert edits reuse synthesis. Master gain or master effect edits reuse both raw
and inserted tracks. Note, modulation or other performance edits invalidate the
relevant raw track and its downstream inserts. Insert identities bind the raw
hash, canonical/resolved chain, tempo, sample rate, project frame count and
processor identity/implementation. The synthesis backend remains replaceable
behind its existing interface; `TrackProcessor` is a separate protocol.

The ffmpeg implementation streams each operation serially, keeps intermediate
PCM in double precision, and writes final float32 tracks. Delay taps share
successive one-step delays to keep memory bounded by `taps * D`, avoiding long
impulse arrays or the sum of all chain delay buffers.

## Verification example

`examples/inserts-study` has two short stereo parts: one with an ordered
saturation/delay/filter chain and one dry. Events occupy only bars 1–2, leaving
bars 3–4 for tails. It is independent of the accepted Afterimage composition.

```sh
balag --project examples/inserts-study score --json
balag --project examples/inserts-study render --stems --json
balag --project examples/inserts-study render --solo glass --bars 2-3 --json
```

Source tests verify typed bounds, version rejection, frame rounding, old
source/score goldens and cache granularity with no audio imports. Remote serial
audio tests verify known stereo impulse taps, truncation, numerical operation
order, real NRT stems/solos/crops, exact repeated PCM, v4 empty-chain identity
and cache reuse. They emit compact `INSERTS_AUDIO_VERIFICATION` JSON records.
Implementation tests describe checks; completed remote results are recorded
separately in project status/evidence. Enkidu must not run these audio tests.

Verified remotely on `f85362e` in
CI run 30:
all 332 tests pass without skips, including these three real-audio checks.
The accepted legacy Afterimage full/excerpt WAV hashes remain unchanged.
Portable results: verification.json.
