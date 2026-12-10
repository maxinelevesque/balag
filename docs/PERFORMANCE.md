# Exact notes and phrase performance

Source version15 is public and explicitly opt-in through `schema_version = 15`.
It requires no private environment flag. Phase1 is accepted at0d9a513/run115:775current+27historical tests and140targeted
source checks, with public114core/owned-asset production and portable recovery.
Existing sources 1–14 retain their schemas, timing and renderer path.

An ordinary source still consists of `balag.toml`, `arrangement.toml`, patterns and
instrument files. The source contains all runtime meaning. Authoring JSON,
lineage and a Python composition helper are unnecessary for playback.

```toml
# balag.toml, alongside the usual project fields
schema_version = 15
tempo = 120
bars = 4
beats_per_bar = 4
[[tempo_map]]
at_q = [0, 1]
bpm = 120
[[tempo_map]]
at_q = [8, 1]
bpm = 60
[[tempo_map]]
at_q = [16, 1]
bpm = 120
```

All `_q` coordinates are exact rational quarter notes `[numerator, denominator]`,
with zero at the start of the piece. Bar queries remain one-based. Tempo knots
interpolate **seconds per quarter**, and integration gives seconds; BPM itself
does not interpolate linearly. Maps require explicit zero and piece-end knots;
the first BPM equals `tempo`. Without a map, legacy constant-tempo arithmetic
applies. The final tempo holds for tails, and output stops at the declared piece
end. Absolute frame boundaries round once from seconds times sample rate.

```toml
# arrangement.toml
[[tracks]]
id = "lead"
instrument = "lead"
gain_db = -18
pan = 0
[[tracks.notes]]
id = "arrival"
pitch = "D4"
at_q = [1, 3]
duration_q = [13, 3]
touch = 0.8
[[tracks.notes]]
id = "answer"
pitch = "E4"
at_q = [14, 3]
duration_q = [4, 3]
[[tracks.phrases]]
id = "breath"
at_q = [0, 1]
length_q = [8, 1]
connection = "held"
glide_q = [1, 4]
[[tracks.phrases.touch_curve]]
at_q = [0, 1]
multiplier = 0.8
[[tracks.phrases.touch_curve]]
at_q = [8, 1]
multiplier = 1.2
```

Literal notes and legacy regions are additive on the same track. Omit either
collection when unused. Literal IDs are unique per track and yield stable
`track:lead/note:arrival` references; legacy region references retain their original
bar/hit shape. Simultaneous literal notes are allowed. Gates may cross bars and
need not fit the mini-notation subdivision grid. The musical compiler materializes
exact notes when its base source is version 15; older bases keep their original
mini-notation contract. Materialized IDs bind placement and authored note IDs, and
the lineage sidecar preserves their relationship.

Phrases select written onsets in their half-open bounds. They cannot overlap.
`warp` points have phrase-relative `at_q` and signed `offset_q`, linearly
interpolated in written quarters with explicit endpoints. Per-note
`timing_offset_q` and positive `gate_scale_q`, phrase gate scale, optional
`humanize` timing/touch/correlation/seed and warp resolve into a frozen performed
plan. Invalid ordering or out-of-bounds geometry fails before rendering.

Touch-curve multipliers range from 0 to 2 and require strictly increasing anchors
at both phrase endpoints. They interpolate at **written note onsets**, multiply
inherited touch, then receive seeded additive variation and explicit clipping to
0–1. The score reports clipping. This is onset expression; it does not silently
turn into continuous controller automation.

`retrigger` creates individual attacks, permitting controlled overlap.
`held` requires a note-gated amplitude envelope and compatible consecutive notes;
pitch/touch/allowed live parameter landmarks update a single voice without
restarting envelopes, grain clocks or sample cursors. Glide interpolates semitones
over resolved wall-time landmarks. Captured graph parameters cannot change while
held; captured pitch envelopes require retriggering when pitch changes. Decaying
or exhausted sample bodies remain decaying/exhausted. Legato cannot make them
implicitly loop.

The engine-neutral plan separates written onset/gate, performed onset/gate and
actual voice onset/gate. SuperCollider uses sample-offset voice output;
gate/controller updates retain its 64-processing-frame control quantum. Envelope,
delay/fade and seconds-clock controls keep wall seconds. Beat clocks follow the
inverse project map, subtracting the selected project/note origin; held retunes
do not reset them. Bar control knots use that same map and interpolate native
values in wall time. Independent phrase warps do not warp project controls.
Finite beat-delay tap k reads upstream at output beat minus k times its delay;
this explicitly time-warps delayed sound across tempo changes. Crops retain full
upstream history. See [the timing design](PERFORMANCE_TIMING_DESIGN.md) for bounds
and backend details.

Use the existing bounded public surfaces:

```sh
balag --project examples/performance-source15 lint --json
balag --project examples/performance-source15 score --json
balag --project examples/performance-source15 context --detail notes --max-bytes 4000 --json
balag schema project-v15 --json
```

Score and context retain exact written/performed pairs and actual voice landmarks.
Images use performed seconds and actual tempo-map bar positions; piano-roll
rectangles indicate target note spans, not interpolated glide curves. Numeric
onset expectations include attacks, excluding held retunes. Source tail estimates
are explicitly labelled and do not establish audibility. Raw cache identities
bind resolved execution, patch/assets/backend and continuous lanes; unrelated
source labels do not force another track's synthesis. Immutable job requests and
portable checkpoints still authenticate their complete source and implementation.

The staged fixture passes actual112's24controls and118targeted source tests:
three performances, touch/held pitch, stable pulse, mapped production, repeat/
full-context crop, portable recovery and legacy PCM. All4capsules authenticate.
Compact evidence.
Public114passes140source checks,24core and9owned-asset controls, with7verified
portable jobs and independent byte-level repeat/crop checks. Owned sample/grain/
operator consumption, two-worker recovery and corruption rejection pass without
a private flag. Public evidence.
Phase1 acceptance records
final775current+27historical compatibility and the requirement audit. Older staged
job capsules retain their pinned implementation.
