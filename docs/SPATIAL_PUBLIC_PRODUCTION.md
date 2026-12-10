# Spatial production and recovery

Phase4faccepted by515:
12fixed/15independent checks plus1,387current/27historical tests. Actual public
remote/session recovery, isolated installed current/pinned engines and unchanged
audio verify. The full spatial goal still requires speaker/Ambisonic and validated
Atmos/iPhone delivery.

## Explicit job, ordinary session

An explicit scene is the public opt-in. No preview environment variable is needed.
Source1–23and the render → analysis → audition stages retain their contracts.
The return-adoption fix deliberately changes the canonical implementation
fingerprint; old requests retain their original identities and need the pinned
engine for unfinished work. Exact accepted audio remains the qualification target.
Scene2/4retain their accepted short static contracts;
scene5/6retain bounded streaming/motion. Stereo pairs/complete mixes remain explicit.
All prior ownership, actual channel eligibility, filter identity, frame/work,
asset, native ABI, transport and output bounds still apply.

```sh
balag --project SOURCE job create JOB --stems --spatial-scene SCENE.json \
  --hrtf-dataset PINNED_FILTER.sofa --json
balag spatial job-plan JOB --json
balag production session-create JOB --id spatial-study --output SESSION --json
balag production session-resume SESSION --stop-after-spatial-cache 5 --json
balag production session-inspect SESSION --max-bytes 131072 --json
balag production session-resume SESSION --wait-seconds 60 --json
```

A complete-mix scene6job may omit `--stems`; its actual mix remains one logical
source through shared/nonlinear processing. The default ordinary non-spatial job
is unchanged. An authored scene does not establish human localization or Atmos.

`--stop-after-spatial-cache N` on `production audition`, `production resume`, or
`production session-resume` uses the existing ordinary Modal job runner. Nmust be
an integer1..20and is mutually exclusive with a stage or raw-node stop control.
It counts newly completed receiver blocks across poses in streaming scenes; for
short static scenes it counts newly completed full poses. Already verified hits
do not spend the pause budget. Reaching a raw-block boundary keeps audition
unpublished; incomplete bytes are never a completed checkpoint. Completing all
requested work before the limit simply finishes the job.

Receiver progress is exposed by the ordinary remote worker only after a block or
full pose has verified/published, with cache-hit versus newly completed events.
Counts are within the named pose and contain no private paths. They are diagnostic;
authoritative stages, cache receipts and provider state establish completion.
Ordinary CLI JSON output remains unchanged without an explicit progress observer.

## Source and receiver compatibility

Status distinguishes canonical source compatibility from the separate receiver
implementation and its verified pose/block cache. An old receiver can remain
readable while source identity still matches. Partial work requiring a different
receiver refuses before a remote handle is published or session submission intent
changes. Use its exact pinned engine or create a new job. Completed stored audio
remains inspectable and a complete session resumes as a no-op.

Before adoption, the controller retains the transport-authenticated returned
capsule beside the attempt and records its hash even if adoption fails. These
bytes still require canonical validation by restore. Adoption freezes both raw
and receiver caches and verifies every stage before moving any source object;
cache and spatial-audition validation depend on those original source objects.

Restore uses `production restore`, the saved handle, an explicit authenticated
capsule hash and a new destination. It preserves the original sealed handle and
uses the existing relocation locator. Attach that handle with `session-create`.
A missing original job is not needed to authenticate the saved capsule. A missing
or unknown live provider is never permission to dispatch a second worker; observe
the same saved app until it is known stopped.

Installed packages support pure authoring/inspection and the qualified audio
engine on an authorized remote worker. Remote submission continues to require
the committed repository checkout and existing provider environment. A scoped
pinned source package names an exact full commit without moving the checkout;
its inventory, Git blobs and byte hashes keep that recovery engine distinct.

## Qualified actual gate

Use the owned8-second Turning Glass stereo source through the actual public CLI
and ordinary session controller. Pause after five blocks: one complete four-block
pose plus the next pose's first block. Retain a closed capsule/handle, move the
original job out of the referenced location, restore, inspect in a new pure CLI
process, then resume only after the saved provider is observed stopped. Require
distinct actual workers, unchanged canonical stages, the complete first pose and
second-pose block reuse, exact accepted509ear PCM and complete no-op.

Build current and pinned14c9cff wheels remotely, authenticate every package/native
source member, and use isolated installed modules with no preview variables.
Current public whole-mix6, motion5and room4jobs must reproduce accepted canonical
and ear/response WAVs. The old pinned engine must resume the original prepared
507stereo capsule; the current engine must read it but refuse new computation
before dispatch. Inspect stored schemas/reports/targets/capsules through pure CLI,
measure/decode source-bound MP3s, and run the existing full current/historical
compatibility workflow serially. Keep actual failure capsules/tracebacks and
independently audit returned bytes/PCM rather than accepting reports alone.
