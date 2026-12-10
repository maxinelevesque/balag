# Ensemble diagnostic contract v1

Public source preflight and worker measurements are implemented. Actual125passes
8predeclared known-signal tests and21integration controls with3canonical musical
windows,5channels and6figures. Independent stdlib authentication reproduces the
plan and checks all15whole-window mean squares against canonical PCM; maximum
error2.17e-19. See actual index.
Phase3is accepted at831d60b/actual126:832current,27historical and204fast source
checks pass; all8requirements are audited in musical-workflow-phase3-v1.
See acceptance.

```sh
balag schema ensemble --json
balag ensemble plan examples/ensemble-workflow/three-performances.json \
  --job CANONICAL_JOB --max-bytes 12000 --json
```

Input is strict bounded JSON with `schema_version: 1`, `id`, `channels` and
`windows`. Channels are `mix`, `track:ID` or `bus:ID`; at most16unique references
are selected. Each of at most8unique windows names an `id` and inclusive
`bars: [first, last]`. Optional `roles` maps at most8author-defined role IDs to
selected channels. Roles declare intent; the tool does not infer orchestration.

The job must have a verified canonical render. Unknown sources and known but
unexported channels fail clearly; no stem separation is invented. Every requested
WAV header must match canonical rate/stereo/float32/frame geometry. Available
producer metadata supplies direct/return stages; legacy missing stage labels are
explicitly unknown. Unrelated source metadata fails. Windows must lie within the
saved selection, including cropped jobs. Absolute source seconds and exact
canonical file frames are both retained.

Nominal activity counts intersecting source events and merges their performed
landmark gates to calculate occupied duration. Pitched note targets provide MIDI
register bounds/gate-weighted mean. Unpitched `x` events are counted separately,
and octave-wide MIDI bins retain gate-duration fractions of pitched targets.
even if a synth happens to have a tonal fundamental. These are source facts, not
spectral pitch extraction, continuous glide trajectories, envelopes, audibility
or prominence. Mix/shared returns have no uniquely attributable source register.

Plan IDs bind exact source/render/mix/channel hashes and selected frames. They
remain identical after authenticated job transport. Inspection is byte bounded;
it asks for a larger budget rather than silently omitting requested windows.
Five source-only tests use explicitly silent control-plane fixtures and import no
numerical/audio stack. The actual three-performance job can be preflighted, but
this is not numerical/audio acceptance.

## Worker reports and lightweight hierarchy

```sh
# On the existing authorized audio worker only:
balag ensemble build SPEC.json --job CANONICAL_JOB --output NEW_REPORT --json
# Source-only, safe on a small development machine:
balag ensemble inspect NEW_REPORT --json
balag ensemble inspect NEW_REPORT --window held-answer --max-bytes 48000 --json
balag ensemble inspect NEW_REPORT --window held-answer --channel track:lead --json
```

`scripts/modal_ensemble.py --job JOB --spec SPEC --output PACK` uses the existing
serial3GiB/2CPU image and checkpoint transport. It accepts any valid public spec;
`--controls` selects the separate fixed Phase3engineering screen. No synthesis is
needed. The source jobs are hash-verified before and after measurement. A complete
report is reused only for the same canonical plan and numerical runtime/helper
hashes. New reports publish atomically; incomplete per-window derivations do not
claim resume. The immutable inputs and any returned partial control pack remain.

Each selected window provides measured whole-window RMS, BS.1770integrated LUFS,
energy-rise candidate density, level-aware simultaneous log-band pairs and a
direct-stem energy-share proxy. Mix is excluded from automatic pairs. Direct
shares divide each stem's mean square by the sum of selected direct stems: phase,
returns and nonlinear processing mean this is not an additive allocation of the
canonical mix or a measure of audibility. Role mappings remain author metadata.
Two figures per window compare channel RMS/spectral power, source register and
the absolute shared-energy matrix. All time traces use absolute source seconds;
reports retain source bars and canonical frame bounds.

Each report seals its canonical plan, implementation/library versions and exact
JSON/PNG inventory. `inspect` verifies all bytes, refuses missing/unknown artifacts,
links or path escapes and loads no numerical library. Defaults are bounded to
12000bytes; explicit1024..131072budgets select a larger report or fail clearly.
Worker bounds:120seconds/8192hops per window,131072selected channel-time cells
overall,32output files/128MiB and2MiBmetadata. Source register and gated occupancy
remain separate from the measured envelopes and release tails.

## Measured method and screens

The verified method uses all hop positions rather than thinning away brief events:
2048sample periodic Hann windows,512sample hops,64log-frequency power bands,
at most8192time cells/120seconds per requested window. Stereo channel powers are
averaged without waveform downmix cancellation. A -100dBFS floor and undefined/
silent cases must be explicit. Canonical full-context audio is the input; analysis
window padding is a measurement boundary, not an independently rendered crop.

Pair reports compare simultaneous **absolute** band power and shared/
exclusive energy fractions. Attenuating a competitor must reduce the appropriate
competition proxy; separating it in time must remove simultaneous overlap within
the declared time resolution. Normalized spectral shape alone is insufficient.
These are engineering proxies, not perceptual masking or judgments of a melody.
The canonical mix is excluded from automatic independent-source pairs because it
contains those sources. Shared/nonlinear returns retain their collective stage
attribution and cannot be uniquely allocated back to a voice.

The committed known-signal screens verify gain scaling, simultaneous versus
separated tones/clicks and silence/nullability. Actual125also verifies stage/file
binding, complete report reuse, no synthesis and three musical passage reports/
images. Source register remains distinct from spectral inference. Existing analysis
fields and their limitations remain unchanged.
