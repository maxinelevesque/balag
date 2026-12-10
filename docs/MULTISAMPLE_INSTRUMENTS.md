# Multisample instruments: source16

Public opt-in **source16** provides multisample loading, pure score selection,
owned asset/attack inspection and source staging. Sixteen adapter/asset tests and
12symbolic map tests pass. Actual128/ce47cf7passes7fixed raw audio tests and33source
checks. Independent authentication verifies15finite WAVs, fresh NRT/canonical crop
PCM and whole-file hybrid gains (max error5.13e-9). See the raw index.

Public source16musical jobs, an owned multi-register instrument/hybrid phrase,
cross-worker recovery and full compatibility remain before Phase4acceptance.
These are implemented playback primitives, not an acoustic-realism or hearing claim.

```sh
balag schema project-v16 --json
balag schema instrument-v16 --json
balag schema sample-map --json
balag schema sample-selection --json
balag sampler plan examples/sample-map/map.json \
  --attacks examples/sample-map/attacks.json --json
balag sampler plan MAP.json --attacks ATTACKS.json --output NEW_SELECTION.json --json
balag --project OWNED_SOURCE sampler inspect --track keys --json
balag --project OWNED_SOURCE sampler inspect --track keys --bars 3-4 --detail attacks --json
balag sampler stage COMPILED_SOURCE --assets-from OWNED_POOL --output NEW_SOURCE --json
```

An ordinary source explicitly opts into `schema_version = 16` in `balag.toml`.
Its sampler instrument declares `id`, a note-gated `envelope`, a `multisample` map,
and optional `sample_gain` (default1). Existing voice expression/macros, ordered
body/wave processors, musical time and post-track routing still apply. Legacy
sample and source1–15behavior retains its own path.

The standalone sample-map JSON schema is also the inline `multisample` TOML shape.
It declares version1, stable `id`, `seed`, `interpolation: "linear"` and at most
32zones. Each zone declares stable `id`, inclusive integer MIDI `keys`, `touches`,
`root_midi`,1–8body `samples` and optional1–8`release_samples`. Optional body/
release gains are explicit dB, default0. Release gain without release material
is refused. Sample IDs refer to promoted owned material under the existing
provenance/reference-exclusion policy, not reference audio or scratch candidates.

Key selection uses the floor of the attack's nominal MIDI value. Touch is0..1;
ranges include their lower bound and exclude their upper bound, except that an
upper bound1includes touch1. Zones overlapping in both key and touch are refused;
uncovered attacks fail. Pitch ratio is `2 ** ((midi - root_midi) / 12)` before
sample-rate conversion. There is no normalization or nearest-zone fitting.
Linear interpolation is not an anti-aliasing guarantee.

Standalone selection requests declare version1, `track_id` and at most4096unique
attacks with `id`, rational quarter-note `onset_q`, nominal `midi` and performed
initial `touch`. Full-track attacks sort by exact score onset then ID. Each zone's
body and release lists cycle using the same zone-local counter and a phase from
map ID/seed/track/zone. Unrelated zones do not advance that counter. Selection
happens **before cropping**, once per genuinely held voice. Pitch/touch updates do
not reselect. Protected performance compares resolved choices as well as notes:
an earlier insertion can change a later round-robin member.

`score` and musical compilation validate nominal selection without an asset
cache and label asset binding deferred. `sampler inspect`, snapshots and rendering
verify promoted ownership, exact bytes, headers, loop geometry and lineage before
using cached audio. Full selection provenance remains source-bound; a separate
raw execution ID permits unchanged tracks to reuse keys after unrelated edits.
Inspection imports no DSP and provides summary/attacks detail, inclusive bar
windows and1024..131072byte budgets. Continuing held voices/release bounds are
included. Source facts and conservative tails do not establish measured audibility.
Large standalone selections can publish a complete new JSON file with a byte/SHA
receipt; output is never silently truncated or overwritten.

Owned WAVs must be mono/stereo PCM16/24/32 or float32,8..192kHz,2frames..32seconds.
The runtime allows64distinct body/release assets,32MiBper file,128MiBstereo-adapted
pool and512simultaneous body/release voices per track. Every looped round-robin
body must contain the declared loop. Header facts alone do not prove ownership.

Loop bounds are source frames `start_frame, end_frame)`. Crossfade is nonnegative
with `2*crossfade < end-start`. A linear two-head crossfade mixes the last frames
with the beginning, then wraps to `start+crossfade`; repeat period is
`end-start-crossfade`. Zero crossfade is an explicit hard seam. The original
prelude is retained, and held pitch/glide integrates the read rate. Nonloop bodies
remain silent after EOF. Mono buffers are read twice with-3.0103dB/channel;
stereo channels retain their gains before the standard stereo balance pan.

A sampler can also declare a graph/operator/resonant/spectral body with required
`hybrid_gain`. Sample/hybrid gains accept dimensionless literals or named
parameters. Both bodies share voice expression, envelope and ordered processors;
no automatic layer normalization occurs. Separately sampled physical excitations
and granular bodies use their own tracks rather than sharing the sampler buffer.

A release sample plays once at nominal note-off, independently of the body
envelope. It captures the last nominal held pitch/amplitude and literal zone
release gain. Body timbre/pitch modulation and voice processors do not reprocess
that independent layer; post-track chains apply to both. It stops at its own EOF
or the existing project-end truncation. Existing backend gate quantum limits
remain explicit; the raw probe verifies release surviving the body envelope.

`sampler stage` preserves exact renderer TOML and bounded composition/context/
authoring sidecars. It copies only consumed promoted assets into a new ordinary
source using the existing portable registry policy. Inputs/existing outputs are
never overwritten. Private provenance is represented by stable hashes; private
registries/reference caches are not copied. Reference exclusions apply at source,
pool and destination ancestors. Repeated portable snapshots retain original
lineage. The resulting source/owned pool can enter existing public jobs.

The retained [failed127attempt
caught a skipped prelude and scalar-zero panner input. The fixed followup keeps
all original targets and adds exact silence. Diagnosis uses actual WAVs/compiled
SynthDefs alongside SuperCollider's primary [Phasor/Sweep](https://raw.githubusercontent.com/supercollider/supercollider/develop/server/plugins/TriggerUGens.cpp)
and [panner](https://raw.githubusercontent.com/supercollider/supercollider/develop/server/plugins/PanUGens.cpp)
implementations. This raw gate is distinct from the remaining complete Phase4
musical/production/recovery and Phase5integration gates.

Owned capture matrices are source-only authoring:

```sh
balag schema sample-capture --json
balag --project examples/resonant-palette-study sampler capture-plan examples/sample-capture/keys.json --json
balag --project examples/resonant-palette-study sampler capture-source examples/sample-capture/keys.json --output NEW_CAPTURE --json
```

Version1specifies register/key zones, half-open touch layers, seeded take count
and optional touch spread, exact quarter-note body gate, explicit output rate,
release slice, edge fade and root-cycle loop cues. Limits are8registers,4layers,
8takes,64body/release assets and256capture bars. The selected patch must be gated;
each isolated cell reserves its full source envelope release at fixed120tempo.
Original arrangement, tempo maps, track and master effects are excluded; voice
processors remain. `capture.json` binds source hashes and exact source-frame cues.
No audio is rendered by these commands. Sources referencing owned assets need
`sampler stage` before an ordinary public job; it preserves `capture.json`.
After the ordinary capture source has a full verified canonical job:

```sh
balag sampler bank-plan examples/sample-capture/keys.json --job CAPTURE_JOB --json
# On the authorized serial audio worker only:
balag sampler bank-build examples/sample-capture/keys.json --job CAPTURE_JOB --output NEW_BANK --json
balag sampler bank-inspect NEW_BANK --json
```

The bank is ordinary source16 plus a promoted owned registry, reusable instrument,
map/spec and sealed sample-bank.json. The audition plays every register/layer/take;
it is not a compositional generator. Stable IDs bind the exact spec, canonical job,
render runtime and cell. Body/release slices carry original canonical PCM and
processed PCM hashes. The only processing is the declared linear edge fade:
`min(1, i/fade_frames, (frames-1-i)/fade_frames)`, or identity when fade is zero.
Loops retain the declared frame/crossfade geometry; cycle-aligned cues do not
promise seamless arbitrary FM/resonant textures. Stereo pool bound is128MiB.
Sample-level parameter is explicit with default0.7, not an inferred mix target.

Completed bank reuse authenticates every inventoried file and owned asset before
comparing exact plan and derivation helper identities. Corrupt/stale banks refuse;
partial unpublished derivations can be rebuilt from the retained canonical job.
Existing job export/import makes consumed assets portable with stable lineage;
its source can then be passed to the normal music compiler and sampler stage.
Bank receipts describe their original directory; staging carries the map/spec,
while its own receipt describes the new portable asset registry.
Ten small declared source/byte-fixture tests verify these boundaries and the
44note authored hybrid installation. Actual owned
capture/bank/musical playback and different-worker recovery remain pending.


The serial `bank.yml` gate runs ordinary capture jobs, retains their canonical
checkpoint before derivation, builds the bank, renders its register/touch audition
and the saved eight-bar JSON study, and exports owned job capsules. A second
worker imports them, verifies exact sample selections/lineage, reuses the canonical
render, completes analysis/audition, and compares fresh/cropped musical PCM.
A separate known-sine fixture tests48000Hz body/release inputs at24000Hz playback.
`public-targets.json` fixes the engineering screens before the first execution.
Full/partial boundary packs and individual checkpoints survive later measurement
failures; they are not replaced by a successful status label. Controller-only
continuations may reuse an explicitly SHA-bound completed boundary with equal
fixed targets and renderer implementation; no automatic redispatch on timeout.


Actual134retains a complete capture/bank/musical boundary and completed canonical
bank/music jobs. A later expected corruption refusal escaped the old harness.
The pinned partial index records all handles/hashes; do not repeat capture or
canonical audio. `prepare_owned_bank_continuation.py` authenticates the explicit
saved run/source/pack and its completed jobs. The bank workflow's saved-input
mode then runs a different worker with synthesis blocked (version queries remain
available for exact runtime checking), preserves all completed stages and finishes
only the remaining corruption/asset checks. Prior repeat/crop assertions remain
source-bound inherited evidence, not newly measured WAVs; the old harness omitted
those derivative files. The current harness now retains them on future full runs.

Actual136finishes19controls in a third worker under that synthesis guard. Both
completed jobs reuse all three stages with no execution;24asset/selection/lineage
bindings and all4canonical musical WAVs verify unchanged. See the
current public index
and audition/recovery paths.
Full current/historical compatibility137now passes883current/27historical and
248source tests. Phase4is accepted at0fe2a3e; see
acceptance.
