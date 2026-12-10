# Production workflow: fresh-session handoff

Start with [STATUS](STATUS.md) and [the production contract](PRODUCTION_WORKFLOW.md).
The public workflow replaces new composition-specific controller scripts; older
trilogy builders remain pinned historical reproduction tools. No conversation
history or composition generator is needed to resume an already saved job.

This page's `production status`, `resume` and `restore` recipes apply to ordinary
audition handles. For a compiled graph handle, use `production graph-inspect`
and `graph-run` as documented under
[compiled production handles](DEVELOPMENT.md#compiled-production-handles).
For an independent export handle, use `master-export-inspect` and
`master-export-run` under [saved-master exports](DEVELOPMENT.md#saved-master-exports).
Retain the original handle and use its own command family after interruption.

## What to retain

Keep the ordinary source/owned asset registry and its immutable job; the remote
handle directory (`remote.json`, attempt JSON/logs, `resume-index.json`); the exact
checkpoint capsule and its external SHA256; and the source commit/CI URL/provider
app ID. Retain the source-bound feedback, protected variant receipt and any
comparison package. The compact indexes under
`experiments/musical-workflow-phase2-v1` map actual examples to their source/CI/
capsule identities. Audio and binary capsules stay in ignored caches.

`production restore` accepts a saved handle even when its original job directory
is missing. It authenticates the selected capsule into a **new** session. Its
local locator preserves the original sealed handle and points at the imported
job. Private asset provenance and omitted earlier capsules remain at origin;
retain those original records separately if their full lineage is needed.

```sh
balag production restore SAVED_HANDLE --checkpoint SAVED.tar.gz \
  --sha256 EXTERNAL_CAPSULE_SHA256 --output NEW_SESSION --json
balag production status NEW_SESSION/remote --max-bytes 12000 --json
balag job artifacts NEW_SESSION/job --json
```

The last command exposes only freshly verified stage files. A complete job needs
no worker: `production resume NEW_SESSION/remote --json` verifies it and starts
nothing. Its audio can be packaged or inspected directly. A partial job requires
the following checks before continuation.

## Establish what is still running

```sh
balag production status NEW_SESSION/remote --live --max-bytes 12000 --json
balag production resume NEW_SESSION/remote --wait-seconds 60 --json
```

The live query uses the exact saved app ID. A still-stopping app can be polled
within the explicit bounded wait; another worker starts only after a stopped
observation is recorded. Unknown, missing, ambiguous or unavailable state is not
termination. Inspect the same handle after an observation timeout. Do not create
another run because progress stopped arriving. Source commits, controller PIDs
and saved progress are evidence, not leases. PID start/boot tokens avoid confusing
recycled processes; provider state remains authoritative for the remote app.

A stale implementation or mismatched worker runtime cannot continue partial
audio under new code. Use the pinned source/worker when that prior audio must be
reused; otherwise materialize a **new** current job. Preserve the original source,
receipts and audio. Never edit the immutable source snapshot to force a hit.

## Make a separate protected revision

Use `music compile` in patch mode to produce ordinary candidate source. Record
feedback against the exact parent audition and create a new variant with
`production revise`; declare protected bars/tracks/controls explicitly. Inspect
the resulting source proof. It does not by itself prove unchanged PCM.

For bounded remote work on any trilogy or other materialized project:

```sh
balag --project MATERIALIZED_SOURCE job create NEW_JOB --bars 1-8 --stems --json
balag production audition NEW_JOB --output NEW_REMOTE_HANDLE --stop-after render --json
balag production resume NEW_REMOTE_HANDLE --wait-seconds 60 --json
```

Choose a selection whose portable mix/stems/assets fit the documented512MiB
checkpoint limit. Source history still renders before cropping. Avoid running an
old composition builder just to reconstruct a completed audition. There is no
implicit library/API listening request or new persistent cloud storage.

## Reuse and compare honestly

`production cache-plan` shares the renderer's exact raw keys, under an explicit
worker runtime. It checks complete node bytes and stage/runtime eligibility;
equal keys without available verified WAVs are not hits. `seed-cache` optionally
copies only planned whole-source raw tracks into a fresh candidate cache. Keep
its standalone receipt with the checkpoint. Never copy partial oscillator/filter
state or assume a shared return can be assigned to a single source.

`production package-plan/package/package-inspect` derive full and selected
excerpts from existing canonical audio. Native PCM must match exact frame slices.
Matched copies have separate constant-gain and measured loudness/peak receipts.
Anonymous presentation shares only `public/`; a private mapping is not a blind
milestone. Numbers, images, source intent and hearing remain separate evidence.

Actual119→120 demonstrates saved render restoration and distinct-worker stage
reuse after a real stopping-state refusal. Actual121 demonstrates exact raw-key
preflight, two transferred-node hits and unchanged canonical PCM. See
revision recovery
and cache proof.

The full CI harness now streams bounded test diagnostics while each command
runs, rather than buffering the whole suite. Nonzero exits/timeouts retain their
partial output and kill/reap the command process group. Progress is diagnostic;
only a terminal successful suite is compatibility acceptance. Three source tests
cover streaming, failure and deadline cleanup. Archived source has no `.git`:
read-only inspection remains available, and real controller launch still requires
a committed checkout. Mocked launcher tests isolate that complete preflight.

For the spatial production candidate, [receiver checkpoint recovery](SPATIAL_PUBLIC_PRODUCTION.md) uses the same handles/capsules. `production audition/resume` accepts `--stop-after-spatial-cache N` in1..20, exclusive with stage/raw-node limits. Source and receiver compatibility are reported separately; stale partial receivers refuse before submission. Newly published block/pose progress remains diagnostic. Actual public spatial remote/installed qualification is accepted by515.
