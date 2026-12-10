# Symbolic score studies

`balag study` turns MusicXML notation into verified symbolic records and compact
composition context. It needs only Python's standard library. The renderer still
reads the existing TOML source format; study records are context for the composer.

## Commands

```sh
balag study import score.mxl --id quartet-example --measures 121-170 \
  --output .balag-cache/studies/quartet-example --json
balag study inspect .balag-cache/studies/quartet-example --json
balag study context .balag-cache/studies/quartet-example --json
balag study collate .balag-cache/studies/quartet-example --output profile.json --json
```

Plain partwise MusicXML and compressed MXL are supported. `--measures` selects
inclusive **original measure ordinals**, starting at one in each part. Printed
measure numbers can restart between movements. Inherited attributes are read
before selection. Optional `--provenance file.json` records attribution and checks
an expected `sha256` if supplied; it does not establish rights or authorship.

Each immutable study contains `score.json` (notation, provenance and implementation
identity), `analysis.json`, `context.sctx` and a hashed `receipt.json`. Reusing the
same input and implementation reuses the study; a different identity requires a
new directory. Inspection checks the actual bytes. Collation consumes those same
verified snapshots and rejects duplicate or overlapping measures from the same
notation encoding, including renamed copies. A profile's `profile_id` binds its
canonical JSON content.

## The text format

`score-context-v1` is a compact, line-oriented summary, illustrated here with
invented notes:

```text
@score-context score-context-v1
score quartet-example title="Example"
reading notated; repeats unexpanded; pitches written; time-unit quarter
selection ordinals=121-170
part P1 name="Violin 1" transpose=0
  m121[1] span=3 key={"fifths":3,"mode":null} meter={"beats":3,"beat_type":4}
    v1/s1 0+1:A4 1+1/2:B4 3/2+1/2:C#5 2+1:R
```

`m121[1]` preserves both the original ordinal and printed number. `v1/s1`
identifies the explicitly encoded voice and staff. Each token is
`onset+duration:spelled-pitch`, in exact quarter-note fractions; `R` is a rest.
Ties carry `~start`, `~stop`, or both; grace notes carry `!grace`. Simultaneous
notes retain their original onset and stream. Timed `context` records preserve
attribute changes. The canonical JSON also retains event IDs, part clocks,
repeat markers and warnings. The compact text includes at most the first four
selected measures per part, followed by statistics for the **whole selection**.

`@measured` holds computed register and interval statistics.
`@pitch-set-candidates` gives duration-weighted vertical pitch sets and matching
triad/seventh templates. Neither field infers harmonic function, tonal key or
cadence. Missing MusicXML mode stays `null`; a key signature alone is not a
major/minor decision. Human harmonic readings belong in separately attributed
composition notes.

## What the numbers mean

- Pitch-class duration counts written note segments in quarter-note units,
  including all segments of a tie. Grace notes are excluded; repeats are not
  expanded into performance order.
- Motion counts neighboring attacks within each explicit part/voice/staff.
  Tie stops are not attacks. Transitions touching simultaneous or overlapping
  ambiguous onsets are excluded, without selecting a chord note or bridging the
  ambiguity. Rests may occur between attacks. Exclusion counts are reported.
- Vertical pitch sets are enabled only when selected part measure spans align
  and transposition is zero. They include passing notes and suspensions; template
  matches are pitch-set candidates, not identified chord roots or functions.
- Register and interval observations describe the selected encodings. They do
  not constitute a composer-wide style model, performance analysis, or a test of
  musical quality.

Ornaments, articulations, dynamics and tempo are not performed. Unsafe XML/ZIP,
microtones and unsupported notation such as staff-specific key/time declarations
are rejected explicitly. The bounded importer does not fetch external entities
or follow embedded paths.

## Initial corpus and original electronic sketch

The pinned source manifest
identifies four OpenScore StringQuartets encodings, their exact repository
revision, raw/XML hashes and printed-source provenance. OpenScore declares these
encodings CC0 and is acknowledged here. Raw files stay in the ignored cache.

| Selected movement | Original measure ordinals | Written bars |
| --- | --- | ---: |
| Haydn, Hob.III:1 / Op.1 No.1, III. Adagio | 127–168 | 42 |
| Haydn, Hob.III:6 / Op.1 No.6, III. Adagio | 123–184 | 62 |
| Mozart, K.155/134a, II. Andante | 121–170 | 50 |
| Mozart, K.156/134b, II. Adagio | 181–217 | 37 |

The actual imports contain 191 written bars across four movements, four explicit
string parts per movement, 3,883 written note segments and 3,730 counted motion
intervals. Repeated pitches account for 28.12% of counted intervals; one- or
two-semitone steps account for 43.94%. Two movements per composer are a small
selected corpus. These are observations of those movements, not comparative
claims about Haydn and Mozart.

Reproduce the pinned study without downloading audio:

```sh
PYTHONPATH=src python3 scripts/fetch_classical_scores.py
PYTHONPATH=src python3 scripts/build_score_contexts.py
```

Portable contexts,
profile and
verification are tracked.
No reference audio is sampled. The original 32-bar, 126 BPM sketch in
`examples/classical-electronic` uses a manually authored harmonic arc and a
bounded voice-leading search informed by the measured interval distribution.
Its generator emits ordinary balag source, four independent pitched tracks and
electronic percussion. Composition notes identify the chosen plan, search
heuristics and symbolic results. This is an initial integration sketch; the
frozen techno milestone still requires qualified listening and three measured
iterations.

The initial sketch and an explicit source-level revision have now passed all
286 tests and real remote rendering. The final full render is 60.952375 seconds,
−20.893 LUFS and −3.4 dBTP; its bars 9–16 preview is 15.238083 seconds. Source,
study, artifact and sample-comparison evidence is in
render-verification.json.
The prototype has since received positive overall human feedback, recorded in
human-observations.json
against the exact presented audio. Qualified musical-model listening and blind
pairwise milestone comparisons remain pending.

The separate Raised Window — Afterimage
develops this context into a 64-bar, roughly two-minute arrangement, with an
independent lead motif, stereo replies, percussion-free middle, E-major return
and resolved coda. The same measured interval profile guides its structural
voicings; all melody and arrangement choices are newly authored. All 304 tests
and actual serial renders pass. Its full mix and excerpt, level edit and source
bindings are recorded in creative evidence.
That arrangement has since received positive overall human feedback, recorded
separately in its human observations.
This remains distinct from qualified model listening or blind milestone trials.
