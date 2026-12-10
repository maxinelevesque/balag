# Continuous send/return gain (source v7)

Source v7 extends [shared buses](BUSES.md) with continuous gain lanes on sends
and returns. A lane replaces the corresponding static gain with absolute dB
values. It does not add an offset or change existing note-onset automation.

```toml
# balag.toml
schema_version = 7
# ... normal project settings ...
[[buses]]
id = "echo"
gain_db = -9
return_automation = [[1, -18], [3, -3], [5, -18]]
effects = [
  { id = "repeats", op = "delay", time_beats = 0.75, taps = 4, decay = 0.5, wet = 1 },
]

# arrangement.toml
[[tracks]]
id = "glass"
instrument = "glass"
sends = { echo = -12 }
send_automation = { echo = [[1, -24], [2, -6], [3, -18]] }
# ... normal track settings and regions ...
```

Every send lane must target an entry already present in that track's `sends`.
At most eight send lanes target the existing eight-bus limit. Return lanes live
on their bus. Earlier source versions reject these new fields. The v7 project,
arrangement and instrument schemas are available through `balag schema TOPIC`.

## Timing and values

Each present lane contains 1–64 `[bar_coordinate, absolute_gain_db]` points.
Coordinates must be finite, strictly increasing, and within 1..project bars+1.
The coordinate of frame zero is bar 1. Send values use −90..12 dB and returns
use −60..12 dB. Bools, nonfinite values, empty lanes, unknown fields and targets,
out-of-range values, and rounded timing collisions are rejected.

Each coordinate resolves to `round((bar - 1) * bar_seconds * sample_rate)`.
Distinct coordinates must resolve to strictly increasing frames. Values are
linearly interpolated **in dB between these frames**, with the first and last
value held outside their span. At frame `n`, the sample multiplier is
`10^(lane_db(n)/20)`. Evaluation is per sample from project time zero, rather
than per note or processing block. The last allowed coordinate may be the fixed
file's one-past-last frame. A one-point lane is constant everywhere.

The lane overrides its static gain. With no lane, the exact v6 static path is
used. Finite minimum dB values remain small nonzero gains; removing a send
requires omitting its route. No smoothing, normalization or limiting is added.

## Signal flow and contribution stages

Send gain scales complete stereo performance after track inserts and before
shared summation and bus effects. A send curve can therefore change the input
of shared nonlinear processing. Return gain scales the processed bus after
its effects, before return/direct summation and master gain/effects. A return
curve can change an already sounding tail while no new input is present.

All curves and effects run over the full project before cropping. Bar excerpts
retain the same absolute gain history as the full render. Solos retain the v6
rule: only the selected track contributes to its returns. File duration and tail
truncation remain fixed. Direct and return stems keep their v6 stages and their
combined pre-master sum guarantee; see [BUSES.md](BUSES.md).

V7 scores use schema 6 with frame-resolved lane metadata under routing. Each
resolved lane records its points, `linear_db` interpolation, held endpoints,
project time origin, per-sample evaluation and static-gain replacement policy.
The lanes create no extra note events. Render/report schema 4 remains in use,
with `source_schema_version = 7` on render manifests.

## Processing, caches and example

A separate `GainProcessor` interface processes gain independently of synthesis
and bus effects. The ffmpeg implementation streams numeric expressions with
[`aeval`](https://ffmpeg.org/ffmpeg-filters.html#aeval), using its sample counter
`n`. Project files supply bounded points, not executable expressions. Automated
sends materialize individually before bus summation, avoiding dense envelopes
or one large combined expression. Return automation materializes one audio file
that feeds both the mix and its exported return stem.

Only materialized lanes appear in `automation_cache.sends[track][bus]` and
`automation_cache.returns[bus]`. Identities bind upstream audio, resolved curves,
processor implementation/version, sample rate and fixed duration. Send edits
reuse synthesis/inserts and change bus input/effects; return edits reuse bus
input/effects. Master edits reuse both gain caches. A static gain overridden by
a lane does not affect that lane's audio or cache identity. `gain_automation_processor`
reports the processor identity, or null when no lanes are active.

`examples/routing-automation-study` is a four-bar, eight-second study with two
tracks feeding a shared saturation/full-wet-delay bus. One send grows and falls;
the return rises into the tail bars and then fades. Bars 3–4 have no new notes.

```sh
balag --project examples/routing-automation-study score --json
balag --project examples/routing-automation-study render --stems --json
balag --project examples/routing-automation-study render --solo track:glass --bars 2-3 --json
```

Remote tests compare short and maximum-length lanes with independently computed
sample curves, establish send/return placement around nonlinear processing,
verify moving tails, full/crop and repeat identity, solo/stem/master behavior,
cache granularity and omitted-lane equivalence to v6. They emit compact
`ROUTING_AUTOMATION_AUDIO_VERIFICATION` JSON records. Execution evidence is
recorded separately. Enkidu must not run these audio tests. Continuous instrument/insert
parameter lanes, master automation and gated envelopes remain later features.

Verified remotely on `fb55b97` in
CI run 33:
all 358 tests pass without skips. All three numerical audio records are retained,
and fresh Afterimage full/excerpt WAV hashes match the accepted audio exactly.
Portable results: verification.json.
