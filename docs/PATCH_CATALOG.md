# Verified patch catalog

`balag patches list --json` returns compact families without loading audio libraries,
rendering or networking. Filter with `--family operator` (also expression, resonant,
spectral, granular, effects). `balag patches show operator-electric-piano --json`
returns its literal backend-neutral declaration, controls/macros, minimum source
version, exact Git/source SHA and phase evidence. The bundled catalog has 23 recipes.
Each entry distinguishes accepted gates from an audition awaiting full compatibility.

Copy an instrument declaration into a new `instruments/ID.toml`, or copy an effects
list into a track's `effects`; set the project's source version to at least the
entry's minimum. Preserve the declaration's own parameter bounds, units, envelopes
and macro mappings. These are recipes, not hidden engine presets. Use
`balag.authoring._dump_toml` for a literal programmatic copy, then lint/score/context.
Changing a recipe creates new source and needs its own verification; catalog evidence
does not automatically apply to edited patches or arbitrary parameter combinations.

Granular recipes intentionally require an immutable promoted mono sample binding.
Their placeholder is not playable. Use `sample resample` on your own synthesis, or
copy a verified owned-material job's source sample registry and exact bound bytes
into the new project's ignored cache. Retain provenance and archive receipts. Never
substitute reference-analysis audio. Effects with `sidechain_track` require a real
acyclic detector-track binding; this track can be detector-only in solo renders.

Inspect controls via `context --detail mix`, create a durable `job`, and execute the
existing serial remote worker. Follow SOUND_DESIGN_WORKFLOW.md and AGENT_ROLES.md.
Catalog reads do not need a project directory. No command implicitly renders or
promotes assets. Recipe IDs and catalog/declaration digests bind immutable metadata;
they do not assert acoustic realism, hearing, preference or the listener milestone.

Workbench selections use separate portable directories: `balag patches
inspect-saved DIRECTORY --json` verifies their literal ordinary bank, controls,
owned/native bytes and recorded audition chain. `workbench promote` requires
all three scene jobs and an attributed reason. The original audio remains in
those jobs; saved receipts cannot verify absent audio. This does not change the
bundled catalog. See [instrument workbench](INSTRUMENT_WORKBENCH.md).

Maintainers regenerate `src/balag/data/patch_catalog.json` with
`python scripts/build_patch_catalog.py`; `--check` rejects source/evidence drift.
The generator checks each exact pinned Git file before publishing its recipe. It
is source-only; rendering still belongs to the remote worker. The JSON ships with
the Python package, so listing does not require a Git checkout or sample cache.
