# Shared send/return buses (source v6)

Source v6 extends v5 with parallel shared buses. Declare them in `balag.toml`,
then send tracks to them in `arrangement.toml`:

```toml
# balag.toml
schema_version = 6
# ... project settings ...
[[buses]]
id = "echo"
gain_db = -6
effects = [
  { id = "body", op = "saturate", drive_db = 12, output_gain_db = -6 },
  { id = "repeats", op = "delay", time_beats = 0.75, taps = 4, decay = 0.5, wet = 1 },
]

# arrangement.toml
[[tracks]]
id = "glass"
instrument = "glass"
sends = { echo = -9 }
# ... normal track settings and regions ...
```

At most eight uniquely named buses are allowed. Each bus has a stable `id`,
optional return `gain_db` (−60..12 dB, default 0), and optional ordered `effects`
(default empty). Effects use the exact [v5 insert vocabulary](INSERTS.md),
including its bounds, per-channel finite delay, and lack of normalization.
Bus and track IDs occupy separate namespaces and may be identical.

A track's optional `sends` table maps up to eight declared bus IDs to finite
send gains in −90..12 dB. An omitted entry has no send. A −90 dB entry remains
a small nonzero send. Bools, nonfinite values, unknown bus IDs, unsupported
fields and recursive bus sends are rejected. Earlier source versions reject
buses and sends. The versioned project/arrangement/instrument v6 schemas are
available through `balag schema TOPIC --json`.

## Signal flow, solo and tails

Every send taps the complete stereo track after event gain/pan and track
inserts, before master gain. A bus input is the sum of its selected tracks,
each multiplied by its send amplitude `10^(send_db/20)`. Its effects run once
on that combined input. The return is multiplied by `10^(return_db/20)` and
added alongside the direct tracks. Master gain and master effects follow.
A shared nonlinear effect therefore differs from processing every sender
separately and summing their effects.

Direct track audio always remains in the mix. Bus effects retain their declared
wet setting; choose delay `wet = 1` for an echo-only return. Bus input and output
are stereo, and the existing effects do not crossfeed channels. This version
adds no bus-to-bus sends, feedback, pre-insert taps, direct muting, return panning,
or insert/send automation. There is no implicit limiter or level compensation.

`render --solo track:glass` includes that track and only its own bus inputs.
Other tracks cannot appear in the solo's returns. The solo generally differs
from the exported direct track stem. Return-only solo selection is not added;
listen to exported return WAVs directly. A declared bus with no selected senders
is inactive and does not need a rendered audio file.

All routing processes full-project performances from time zero, before crops.
Delay and filter history therefore survives a later bar crop. Duration stays
exactly the project length: reserve empty bars for tails, which otherwise
truncate at the project end. The finite-delay formula and rounding remain
those in [INSERTS.md](INSERTS.md).

## Scores, contributions and perception

V6 scores use schema 5 / `source_schema_version = 6`. The explicit `routing`
metadata gives canonical bus effects, resolved delay timing, send amplitudes,
signal stages and solo/tail policies. Routes create no synthetic note events.

V6 render manifests and numerical reports use schema 4. Two separate groups
export with `render --stems`:

| Group | Contribution and stage |
| --- | --- |
| `stems` | Direct tracks after track inserts and master gain, before master effects |
| `bus_stems` | Shared returns after bus effects, return gain and master gain, before master effects |

The **combined** groups sum to `dry_mix` / `pre_master_mix`, within floating-point
rounding. `stem_sum_members = ["stems", "bus_stems"]` declares that membership.
Sum guarantees refer to this combined set. Track stems alone are not promised
to sum when a bus is active. A nonempty master chain still means the stems do
not sum to the final processed mix. Shared nonlinear return output is not
attributed back to individual tracks.

Analysis and energy/masking views include direct tracks and returns with
`track:` / `bus:` labels, preserving names even if IDs collide. Shared-return
timing has no per-track score attribution. Spectral overlap and score timing
remain proxies rather than listener judgments. Revision comparisons retain
separate `stem_delta` and `bus_stem_delta` maps, so matching IDs do not collide.

## Caches and verification example

Raw synthesis, inserted tracks, summed bus inputs and processed returns have
separate cache identities. Bus-effect edits reuse summed input; send edits reuse
raw/inserted tracks; return/master gain edits reuse processed returns. Bus input
keys bind selected senders, send gains and the summing ffmpeg version, including
buses with empty effect chains. Sender/bus order is deterministic. Processing
keys also bind canonical
and resolved effects, processor/routing implementations, timing and fixed length.
Provenance is checked before downstream sample-cache reuse.

`examples/buses-study` is a four-bar, eight-second example with two stereo parts
feeding a shared saturation/full-wet delay return. Events occupy bars 1–2;
bars 3–4 leave room for tails. Bus `glass` and track `glass` intentionally share
an ID, while bus `unused` has no senders.

```sh
balag --project examples/buses-study score --json
balag --project examples/buses-study render --stems --json
balag --project examples/buses-study render --solo track:glass --bars 2-3 --json
```

Source tests cover validation, legacy identities, revision changes, lightweight
CLI operation and downstream sample-provenance checks. Remote audio tests compare
weighted stereo input and shared nonlinearity against analytic results, check
finite delay/tails, NRT stems/solos/crops/master/cache behavior, namespace-safe
analysis/images and exact empty-routing equivalence to v5. They emit compact
`BUS_AUDIO_VERIFICATION` JSON records. Completed execution evidence is recorded
separately; no audio tests should run on a small shared development machine.

Verified remotely on `a6ed1b1` in
CI run 31:
all 345 tests pass without skips, including the three real-audio bus checks.
Fresh legacy Afterimage full/excerpt WAV hashes remain unchanged. Portable
results: verification.json.
