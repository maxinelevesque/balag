# Declarative musical authoring v1

This opt-in authoring layer compiles explicit musical data to the existing ordinary
renderer TOMLs. It adds no renderer include, executable generator or automatic
composition decision. Its schema version is independent of runtime source v14.
No command here imports DSP libraries, renders, contacts a model or uses a secret.

```sh
balag schema music --json
balag schema motif --json
balag schema music-operations --json
balag schema voiceleading --json
balag music inspect examples/musical-development/recipe.json \
  --base examples/musical-development/base --max-bytes 12000 --json
balag music compile examples/musical-development/recipe.json \
  --base examples/musical-development/base --output /existing/parent/new-song --json
balag music voicelead examples/musical-development/voiceleading.json --max-bytes 12000 --json
```

## Recipes and materialization

Input is strict JSON, at most512KiB, with duplicate keys, nonfinite values, excessive
nesting/expansion, unknown fields and unsupported versions rejected. The CLI base
argument names a materialized source palette; no old generator is called. Motifs
have explicit IDs/voices, rational quarter-note onsets and gates, note names or
unpitched `x`, and optional touch. See MOTIF_AUTHORING.md for the initial operations.

A recipe has `schema_version=1`, `id`, `mode`, named `motifs` and `placements`.
Optional config overrides are title, bars, tempo and seed; no implicit runtime
version upgrade occurs. Each placement names `id`, `motif`, absolute zero-based
`at_q`, an exact motif-voice→existing-track `voices` map, and optional ordered
`operations`/named `field`. All values are literal data, never Python expressions.

`fields` maps a harmonic name to explicit voice→pitch assignments. Only voices
with one source pitch throughout the transformed motif may receive a field;
melodic reharmonization instead uses `substitute` with explicit note-ID→pitch
assignments. A field label has no inferred scale, quality, resolution or tuning.
Operations run first, then the field, then absolute placement. Common tones and
suspensions can be described through existing typed `annotations.relationships`
with exact bar/track preparation/continuation scopes; these are source intentions,
not claims that listeners experience them.

- `replace` clears all base regions, retaining the palette and explicit controls.
- `overlay` retains all regions and refuses occupied track/bar conflicts.
- `patch` requires explicit `replace` selections: inclusive bars and optional
  tracks (omitted means all base tracks). It removes/splits those regions, then
  places new material. No replacement is inferred from a note collision.
- Optional `protect` selections compare complete compiled event records against
  the base. Timing/config overrides other than title are forbidden with protection.
  This verifies source notes, gates, onset controls/gain/seed; it is not PCM identity
  because previous changed decays/shared effects can enter a protected passage.

All output goes into a NEW directory outside the base with atomic no-overwrite
publication. Parent directories must already exist and be real directories. A
failure cannot publish a partial result or change the base. Sources load without
the recipe or this compiler; the engine still reads only balag.toml, patterns.toml,
arrangement.toml and instruments/*.toml. Promoted runtime assets are not copied
by this authoring command: use existing explicit asset/job staging and preserve
owned provenance. Compiling source does not qualify a sample for runtime use.

The output also retains `music-recipe.json`, `composition.json`, `music-compile.json`,
`context.json` and `authored-notes.json`. The latter maps placement+note identity
and original motif lineage to exact rational positions, pitches/touch and current
renderer event IDs. A renderer hit ordinal is not mistaken for a persistent
musical-note identity. Recompiles/variants retain explicit note IDs unless an
expansion supplies new IDs. The receipt binds input recipe, base/source IDs and
protected-event proof; metadata is not an audio result.

CLI compile returns a small receipt pointer. Inspect is a byte-bounded compact
JSON view (including newline); truncation is explicit and its compile_id binds
the FULL saved receipt, not the truncated view. Up to256placements,64motifs,
16384expanded notes and the ordinary source's own limits are supported.

## Substitutions and ornaments

`substitute` has `pitches` mapping existing exact note IDs to new note names or x.
It preserves onsets/gates/touch and identities. It does not perform nearest-pitch
fitting. `ornament` names one existing `note`, explicit new `ids`, `pitches` and
`durations_q` arrays of equal length1..64. The positive gates must exactly fill
the replaced gate. New notes inherit voice/touch, advance consecutively, and map
back to the parent note's original lineage. Collisions, missing selectors or lost
or extra gate time fail. Repetition remains bounded before expansion.

`music transform INPUT --output NEW.json --json` reads an object with only `motif`
and `operations`, writes the full transformation and lineage to a new JSON file
atomically, and returns a compact identity/size receipt. It never overwrites.

## Explicit voicing alternatives

`voicelead` takes ordered named voices with declared MIDI register ranges,
previous note names, allowed/required pitch classes, optional fixed pitches,
minimum/maximum adjacent spacing, maximum per-voice motion and explicit crossing
permission. It returns ranked alternatives and **selected:null**. Ranking is only
minimum summed chromatic motion then lexicographic pitches; there is no hidden
musical-quality score, chord inference, automatic choice or counterpoint claim.

At most6voices,16candidates/voice,16returned alternatives and50000search states
are explored. Wide registers/candidate sets fail with an actionable request to
narrow constraints. An exhausted search reports `search_complete:false` and
ranks only examined states. Empty exhaustive results report unresolved constraints;
they are not silently relaxed. `--max-bytes` bounds the JSON including framing;
truncated choices are explicitly marked and do not turn an incomplete search
into an exhaustive one. Choose a result explicitly and copy pitches into the
recipe's named fields/substitutions. No render occurs during search.

## Exact-time limits

For source1–14bases, the one-bar equal-subdivision notation cannot express every
rational gate or a held tie crossing a bar. This compiler rejects these cases,
rather than moving attacks, truncating gates or splitting a held note into new
attacks. Bounded binary/ternary subdivision search (depth10,20000states/bar) and
16384-character patterns are supported. A3/2-quarter gate starting halfway into
a group may require future runtime gate semantics. This is a reported limitation,
not a general lossless arbitrary-gate compiler claim. Source15nowprovides exact literal gates/cross-bar holds and independent performed
time through the same compiler, selected explicitly by a v15base. See
[Performance](PERFORMANCE.md). The frozen Phase0example/provenance stays unchanged.

Multiple motif voices may overlap on independent tracks. Mapping them to one
track is allowed only if their notes do not overlap. Touch needs at most six
exact decimal places in notation; nondefault touch requires a source-v9+ base.
Unsupported touch precision, clipping outside MIDI0..127 or excess expansion
fails instead of normalization/quantization. Gate slots are not ADSR release or
percussive-decay durations; full-context rendering still includes prior state.
