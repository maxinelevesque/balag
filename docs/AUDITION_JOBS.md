# Durable audition jobs

Source-only commands snapshot, verify and transport audition work. The explicit
remote runner executes three independently receipted stages: render, analysis,
audition. Run49 demonstrates an actual render-stage stop and continuation in a
different container, with the identical retained render receipt. Download/import
verification is recorded in
stage-recovery-ci.json.
Phase0 is accepted onf5ddbb0/run51: actual owned-sample raw-node recovery,
exact historical recipe reproduction and the fresh-agent source-to-audition
workflow also pass. See synthesis-phase0-v1/ACCEPTANCE.md and acceptance-ci.json.

```sh
balag --project examples/production-controls-study job create /existing/parent/new-job --bars 1-2 --stems --json
balag job status /existing/parent/new-job --json
balag job artifacts /existing/parent/new-job --json
balag job plan /existing/parent/new-job --json
balag job export /existing/parent/new-job --output NEW_CHECKPOINT.tar.gz --json
balag job import NEW_CHECKPOINT.tar.gz --output NEW_JOB --job-id JOB_SHA256 --sha256 ARCHIVE_SHA256 --json
```

Creation snapshots validated renderer TOMLs without running a composition generator.
The sealed request binds literal source hashes, normalized source identity, selected
bars/solo/stems/gain processor, exact stereo frame geometry and implementation
hashes. Directory location does not enter identity. Source edits create a new job;
editing the original project cannot mutate its saved request. Source status,
planning and transfer import no numerical/audio libraries. `plan` is explicitly
`plan_only`, and refuses stale implementation reuse. Old v1 graph requests remain
inspectable; v2 adds an asset inventory without rewriting old request identities.

Promoted samples are now copied into a hash-bound portable runtime registry. Only
consumed sample IDs/blobs are transferred. Creation runs the existing reference
exclusion policy, including matching bytes copied from a reference cache. Candidates
and reference material are refused. These are reference checks at snapshot time;
registration elsewhere after a frozen job was created is not a distributed policy
update. Create a new snapshot when the source's asset eligibility changes.

Full original provenance/processing records stay in the controller's
`private-assets.json`, excluded by the checkpoint allowlist. Portable records carry
hashes of the original record, provenance and processing chain, plus exact content
hash/size; paths and free-form prompts are not sent. An empty portable processing
chain does not claim the material was unprocessed: its lineage is explicitly
hash-bound to the retained private record. Never delete that private record if
full local provenance is required. No sample generation API is called.

## Execution and recovery

```sh
# Enkidu runs only this lightweight controller; audio runs on the existing worker.
uv run --with 'modal>=1.0,<2' modal run scripts/modal_audition_job.py \
  --project examples/production-controls-study --job .balag-cache/NEW_JOB --bars 1-2 --stems \
  --verify-recovery --output .balag-cache/NEW_AUDITION.tar.gz
# Stricter control: interrupt after the first completed raw cache node:
# use --verify-raw-recovery instead of --verify-recovery, with a NEW job directory.
```

`job work` refuses unless `BALAG_AUDIO_WORKER=1`. It uses the existing renderer,
serial/memory guards and full-source-before-crop semantics. Worker-only
`--stop-after render|analysis|audition` and `--stop-after-cache N` are explicit
checkpoint controls, not changes to musical source identity. A completed-node stop
is not a saved oscillator/filter state partway through a note. A returned worker
result says `stopped_at_stage`, `stopped_at_checkpoint`, `complete` or `failed`.

The controller retains each boundary checkpoint before starting the next cloud
call. The next invocation imports it into a new directory/container. The stage
control requires `reused=[render]`, `executed=[analysis,audition]`, distinct actual
container IDs and the unchanged render receipt. The raw control additionally
requires retained verified raw nodes and actual cache-hit events while completing
the render. These are controlled completed-audio interruptions, not injected
provider crashes or guaranteed delivery after a killed provider process.

Raw-node transfer uses the existing RenderJournal: complete float32 WAVs, exact
full-source rate/frame geometry and freshly checked content hashes. Cache binding
includes request/implementation identity and actual worker runtime. Incomplete or
corrupt nodes are omitted, and originals remain untouched by export. Transfer
rebuilds the index from verified nodes; the worker verifies it again before use.
A changed runtime cannot reuse retained audio. Optimistic dispatch tokens reject
returns after the local stage chain or raw index advances. Once the canonical
render stage exists, it subsumes raw nodes, so those nodes need not be transferred.

Checkpoints are bounded to512MiB,256MiB per file and512members. Raw nodes are
best-effort within the remaining transfer budget; omitted nodes are recomputed.
The full-source render itself still has its existing geometry/memory limits.
No Modal Volume or other persistent cloud resource is created. Archives are disk
streamed with externally required archive SHA256 and expected job ID. A bounded
USTAR reader rejects traversal, links, GNU/PAX extensions, duplicates and oversized
expansion. Import atomically creates a new directory and never overwrites a job.

The CI workflow `audition.yml` offers the short path through `workflow_dispatch`.
It tests job contracts, performs raw recovery on the selected graph fixture, then
on a generated owned sample fixture, serially. It does not prepare historical
music packs. Regular CI retains the render-stage control and full compatibility
suite. Do not dispatch another heavy workflow while an audio job is live; cloud
scheduling across workflows is not a distributed lock. Preserve the workflow run
ID/URL when dispatching; after an observation timeout inspect that existing handle.
Manual dispatch and graph raw-node recovery pass on run50. The owned-sample
fixture path fix and its actual recovery pass on run51, with an authenticated
downloaded boundary/raw WAV and final checkpoint.

## Receipts and status

Each stage publishes a new immutable `objects/UUID` generation and an atomic
small receipt binding its parent, job, runtime and file inventory. Required files
are `mix.wav`, `analysis.json` and `listening.mp3` respectively. Render WAV headers
must match the requested stereo float32 geometry. Publication is a byte receipt;
it does not alone prove how the file was produced, a target pass, or preference.
Worker runtime identities bind scsynth/Supriya, ffmpeg, numerical/plot libraries
and worker code. Corrupt stage generations stay as evidence and cannot be hits.
Changing a parent invalidates descendants until rebuilt under that parent/runtime.

`status` derives ready/partial/complete/invalid from fresh source/stage verification.
Here complete means all three artifact stages verify. It reports
`process_liveness=unknown`; saved metadata and old container IDs are not leases.
`last_attempt` records verified-shape worker outcome metadata, without treating it
as proof of liveness. `artifacts` exposes paths/hashes/sizes only for verified stage
objects. `plan` does not execute DSP. Import and stage publication use bounded
regular-file reads, no symlinks/devices, locks, streamed copies and atomic publish.
Old generations and source-bound receipts are retained; no eviction is implemented.
