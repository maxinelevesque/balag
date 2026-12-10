# Source context and bundles

`balag context` and `balag source bundle` inspect declared source using the
standard library. They never render, decode samples, load numerical/audio
libraries, contact a listener or execute evidence. Existing renderer inputs and
`project.identity` retain their meanings. `context.json` is an optional sidecar,
not a renderer input; `events.jsonl` is an exported derived artifact.

Examples:

```sh
balag context --bars 19-22 --tracks alto,copper --detail notes --max-bytes 12000 --json
balag context --detail overview --json
balag context --detail mix --json
balag source bundle --output NEW_DIRECTORY --json
balag schema context --json
```

Bar ranges are inclusive and one-based. Tracks accept a CSV string or a list in
the Python API; IDs must exist and be distinct. No filter selects all bars/tracks.
`--annotations PATH` selects a bounded explicit sidecar instead of the project's
optional `context.json`. Original files are read without modification.

Each query returns `schema_version`, `contract`, `source_id`, `music_id`,
`context_id`, `query`, `history`, `items`, `truncated` and `cursor`. Items have an
explicit `kind`. Overview progressively exposes the piece, sections and voices;
notes exposes exact events; mix exposes track inserts, shared sends/returns and
master stages. Applicable aliases, relationships and typed claims follow the
selected projection. A query never emits a legacy composition's bulk event array.
Legacy `composition.json` is streamed to retain selected small form, motif,
role, target and provenance fields while skipping expanded data.

The exact response encoding is compact UTF-8 JSON with `ensure_ascii=False`,
`allow_nan=False`, separators `,`/`:` and one terminal newline. `max_bytes` counts
all bytes, including framing and cursor. It accepts 1..1,048,576 bytes, default
12,000. A truncated page has a nonempty cursor; the last page has `cursor=null`.
Reuse the same source, context, bars, tracks and detail with that cursor. A larger
byte budget is allowed. Changed source/context/query or cursor contracts are
rejected. Pages make forward progress; if the next item cannot fit, an actionable
error states the minimum budget rather than returning a repeated empty page.
The cursor is a continuation address, not an authentication token.

The three identities are separate:

| Field | Meaning |
| --- | --- |
| `source_id` | Existing normalized `Project.identity`, including the title. Exact input-file hashes are separate provenance. |
| `music_id` | Canonical normalized config excluding title, plus declared instruments, patterns and tracks. Sidecars and descriptive metadata are excluded. |
| `context_id` | Typed annotations, selected legacy context and descriptive title, bound to the context contract. |
| `bundle_id` | Bundle contract, identities, provenance and exact exported-file inventory hashes. |

`music_id` describes declared musical inputs. It is not an audio hash or proof of
audible difference: an unused pattern or pattern name can change it without
changing the expanded notes. It does not read sample audio. Aliases, prose and
evidence edits affect context/bundle identity without masquerading as musical
changes. Existing Git/audio revision comparisons are unchanged.

Default note rows use one exact time representation: `offset_qn` and
`duration_qn` are reduced `[numerator,denominator]` pairs in quarter-note units.
Offset zero is the beginning of the project. They come directly from the
notation parser's fractions, never from float timestamps. A 32nd note in 4/4
has duration `[1,8]`. `token` retains the readable spelled source pitch or `x`.

Other stable row fields are `anchor`, `track`, `instrument`, `bar`, `pattern`,
`source_ref`, `gain_db`, `pan`, `estimated_end_qn`, `overlap` and `estimate`.
`anchor` is `note:TRACK:NUMERATOR/DENOMINATOR`, independent of the shifting
hit ordinal; `source_ref` retains the renderer's ordinal address for navigation.
Captured instrument parameters appear when declared. The shared Python helper
`iter_event_rows(project, include_derived=True)` optionally adds seconds, frames,
MIDI and frequency; these duplicate representations are absent by default.

Selection includes prior notes whose estimated dry envelope or finite track
delay overlaps the query. ADSR end bounds use the slot gate plus release captured
at note onset; percussive bounds use captured attack plus decay independently of
the slot duration. Onset parameter lanes interpolate at the actual rational bar
coordinate. `overlap` distinguishes an in-range onset, a prior held gate and a
prior tail. These are source estimates: early release level, sample completion,
backend timing, filter residuals and perceived audibility are not measured.

The `history` record always says `independent_crop=false` and requires processing
the full performance before cropping. Shared returns and stateful effects can
carry earlier history beyond the note rows. A selected note list therefore does
not promise an independently renderable clip. Mix rows identify processing
stages, gain in dB, filters in Hz, delay times in quarter-note beats and automation
coordinates in one-based bars; instrument declarations retain their units.

The optional annotations object uses `version=1` and only these fields:

```json
{
  "version": 1,
  "sections": [{"id":"opening","name":"Opening","bars":[1,8],"intent":"Leave room for the line."}],
  "aliases": {"main_theme":{"tracks":["copper"],"bars":[9,16]}},
  "relationships": [{"id":"response","kind":"answer","bars":[17,20],"tracks":["alto"],"intent":"Answer the main contour.","preparation":"main_theme","continuation":{"bars":[21,24]}}],
  "claims": [{"kind":"intent","text":"The return should feel more open."}]
}
```

Sections and aliases have distinct stable names. Alias scopes contain tracks,
bars and/or one pattern; source-aware validation checks existing IDs and requires
the pattern to occur inside the declared track/bar scope. A relationship requires
an ID, kind, bars, tracks and intent. Optional preparation/continuation endpoints
name an existing alias/section or give an explicit scope. Relationships are
authored musical descriptions, not automatically verified causal analysis.

Claims require `kind` and `text`. The kinds are `intent`, `source_fact`,
`measured_audio` and `human_feedback`. Source facts require `source_id`;
measured/human claims additionally require `render_id` and `evidence_ref`.
Source/render IDs are exact 64-character lowercase hashes. A source binding may
use the current legacy source ID or music ID. Evidence references are bounded,
normalized relative POSIX paths without traversal; they are never automatically
opened or executed. Missing bindings are rejected, not invented.

Returned claims include `stale` and `binding_status`. A different source binding
is visibly stale. A matching binding identifies a source-bound authored claim;
it does not prove the assertion. Render references remain explicitly unverified,
and evidence is labelled `reference_not_loaded`. These tools supply neither an
acoustic measurement nor human feedback. `annotation_schema()` publishes a
Draft 2020-12 structural schema; reference existence, range order and source
scope are checked by `validate_annotations(value, project)`.

Exports stage a complete new directory next to the requested destination and
publish after all files finish using atomic Linux `RENAME_NOREPLACE`. Existing
outputs, including a racing empty directory, are preserved. Symlink destination
ancestors are refused. One writer owns each export. The bundle contains:

- `manifest.json`: compact contract, separate identities/provenance, event count
  and exact SHA256/byte inventory of every other file.
- `source/`: exact renderer TOMLs, preserving their bytes.
- `context.json`: normalized typed sidecar.
- `overview.json`: the hierarchical overview and history limits.
- `events.jsonl`: one compact exact note row per line, written incrementally.

No legacy expanded event array is copied into the small manifest. The original
composition JSON hash remains provenance. Bundles are limited to 128 MiB,
100,000 expanded events, 256 renderer files and 16 MiB of source text; individual
TOMLs and sidecars are bounded to 1 MiB. Legacy composition input is streamed
under a 64 MiB bound. Regular-file, hardlink, symlink, traversal and concurrent
modification checks protect source reads. Publication failures remove only the
new staging directory and preserve original source and existing destinations.
