# Independent source authoring

`balag.authoring` works with the existing materialized TOML source contract.
It imports no numerical or audio libraries, executes no old generator, and never
renders. Python's standard library handles serialization and filesystem work;
the existing source compiler supplies schema and semantic validation.

The renderer still reads only `balag.toml`, `patterns.toml`,
`arrangement.toml`, and `instruments/*.toml`. Sections, descriptions and stable
aliases are authoring/context data. No renderer include, patch or module language
has been added.

## Read a materialized base

```python
from balag.authoring import read_source

base = read_source("examples/gold-soft-entry")
```

The result is an independent, mutable dictionary with four keys:

| Key | Value |
| --- | --- |
| `config` | Decoded `balag.toml`, retaining its explicit fields |
| `instruments` | Instrument ID to decoded instrument dictionary |
| `patterns` | Pattern ID to its exact notation string |
| `tracks` | Ordinary track dictionaries, including regions |

The reader validates a bounded snapshot with the installed compiler. It preserves
source values rather than filling the returned snapshot with compiler defaults.
Editing this dictionary never changes the input files. Instrument filenames do
not determine their declared IDs. The section assembler writes each instrument
to `instruments/ID.toml`.

## Assemble sections

```python
from balag.authoring import assemble_sections

track_settings = [
    {key: value for key, value in track.items() if key != "regions"}
    for track in base["tracks"]
]
sections = [{
    "id": "opening",
    "name": "First light",
    "bars": [1, 8],
    "intent": "Separated gestures gather into a pulse.",
    "patterns": {"opening-cell": "[D4 ~ A4] ~ F#4 ~"},
    "regions": {
        "melody": [{"bars": [1, 8], "pattern": "opening-cell"}]
    },
}]
files = assemble_sections(
    base["config"], base["instruments"], track_settings, sections,
    metadata={
        "windows": {"quiet": [1, 4]},
        "targets": {"integrated_lufs": [-25, -18]},
        "aliases": {"opening-gesture": {"tracks": ["melody"], "bars": [1, 8]}},
        "generator": {"module": "my_composer", "version": "1"},
    },
)
```

Here `melody` must be an existing track ID, and the project must contain at least
eight bars. `files` maps safe relative paths to UTF-8 text. The caller publishes
that mapping to a new source directory; these are literal files that work without
the authoring Python code. Instrument input can be an ID mapping or a list of
ordinary instrument dictionaries. None of the arguments is mutated.

Each section requires `id`, inclusive integer `bars`, a `patterns` mapping and a
`regions` mapping from track IDs to lists of ordinary regions. Region bars are
**absolute project bars**. Section ranges cannot overlap; gaps are allowed.
`name` and `intent` are optional. Identical pattern definitions may be shared
between sections; conflicting definitions require distinct IDs. Regions can use
any pattern in the assembled global mapping. The assembler rejects unknown
tracks, patterns or instruments, duplicate IDs, regions outside their section,
overlapping track regions and invalid ordinary source settings.

The result includes `context.json` with the stable section IDs. Optional metadata
`aliases`, `relationships` and `claims` use the version-1 annotation schema in
CONTEXT_QOL_PLAN.md, validated against the compiled project.
Intent does not alter sound. Source facts and measured/human evidence need their
explicit source/render/evidence bindings; supplying a claim does not verify it.

## Small composition manifests

Passing `metadata` to the assembler also emits `composition.json`. Alternatively:

```python
from balag.authoring import make_manifest

manifest = make_manifest(
    files,
    form=[{"name": "Opening", "bars": [1, 8]}],
    windows={"quiet": [1, 4]},
    targets={"integrated_lufs": [-25, -18]},
    study_context_bindings={"experiments/study/context.sctx": "a" * 64},
    generator={"module": "my_composer", "version": "1"},
    provenance={"kind": "original composition"},
)
```

This example hash is a placeholder: actual study bindings must contain the
SHA256 of the exact context bytes. The helper records literal renderer TOML
hashes as `renderer_source_files_sha256`, their canonical inventory digest as
`renderer_source_inventory_sha256`, and hashes the rest of the manifest into
`composition_id`. A supplied context sidecar has its own annotation hash.
The friendly arguments above become `form`, `technical_windows`,
`technical_targets` and `study_context_files_sha256`, preserving compatibility
with existing render preparation tools. This helper hashes declared bindings;
it does not read or certify external study files or execute a generator.

The helper accepts legacy metadata but emits only basic source geometry, the
fields above, generator/provenance and selected small descriptive fields:
`status`, `intent`, `limitations`, `study_bindings`, `baseline_composition_id`,
`original_composition_id`, `headroom_reserve`, and `approved_reference`.
It does not embed resolved `events`, harmonic-plan expansions or diagnostics.
Those belong in separate context/bundle exports. Explicit helper arguments take
precedence over legacy metadata. Geometry comes from the literal project config.
The resulting manifest is limited to 256 KiB.

## Format a source copy

```sh
balag --project examples/gold-woven-light source format --output /existing/parent/new-copy --json
```

The Python API is `format_project(directory, output) -> dict`. The output must
be a new directory outside the input project, with an existing real parent.
Accepted projects are never rewritten in place. On Linux the final publication
uses atomic `renameat2(RENAME_NOREPLACE)`, so even an empty destination created
concurrently is preserved. A failed check leaves no partial output project.

Formatting uses readable tables and nested array tables. Every region occupies
one line inside a multiline `regions` array. Pattern strings, array order, source
numeric values and accepted processing settings round-trip through `tomllib`.
The formatter checks the compiled config, instruments, patterns and tracks, plus
the existing `Project.identity`, before publication. No audio is rendered or
used to claim acoustic equivalence.

Renderer text hashes can change while the compiled project and separate music
identity remain equal. A new small `composition.json` therefore binds the new
TOML bytes and has a new provenance-dependent composition ID. The exact original
`composition.json` and `COMPOSITION.md`, when present, survive under `history/`.
Their old IDs and audio assertions are explicitly historical. The new author
notes explain this distinction. The formatter reports missing/stale original
self-digests and source bindings rather than describing them as current.

`source-format.json` and the returned receipt contain before/after renderer file
hashes, inventory digests, equal project identities, the music identity, current
composition ID, historical file hashes and a self-bound `format_id`. Context
annotations are validated and copied unchanged. This changes text/artifact
identity without presenting metadata changes as a musical revision.

Reads are bounded to 256 renderer files and 8 MiB total renderer text; legacy
metadata/notes are bounded to 16 MiB each, context to 512 KiB. Primitive data is
bounded in depth/node count and must be finite. Symlink source files/directories,
unsafe paths, overwrites and nonprimitive TOML values are rejected. Unrelated
files, audio, sample caches and generator programs are not copied. Sample-based
projects still require their existing verified sample cache to render.


For large literal scores, `balag --project SOURCE source format --compact-notes
--output NEW_SOURCE --json` writes one dense inline table per note. It preserves
exact decoded values, rational positions and compiled identity; source/metadata
history and separate output rules are unchanged. Default formatting stays readable
array tables. Dense note text helps remain within the job/context per-file bound;
it is not a new renderer format or audio-equivalence certification.
