# Processed ensemble execution and recovery

Execution design, 2026-12-03. A public serial session candidate now connects the
source-window producer and individual field/master/receiver stages. Six owned
null-fixture protocol controls pass. Actual752now accepts installed execution,
whole/joined PCM/state equality, real failures, portable recovery and completed
no-op with equal CI/local audits and a stopped provider.
Acceptance.
Actual763now accepts provider dispatch/handles and incremental controller packet
streaming with independent offline recovery. Continuous calibrated consumers
and the complete Honey bars 41–56 audition are technically verified by
799; human/device review and
full-song expansion remain pending.
Remote acceptance.

The accepted incremental-delivery path is implemented in
`processed_session_wire.py`, `processed_session_transfer.py` and
`production_processed_remote.py`, with an installed child/serial Modal adapter.
It records a pinned engine archive and exact dispatch/seed/receiver/source
attachments, receives separate bounded files, persists an actual provider ID
before advancing the generator, and adopts complete packets through the existing
closed readers. Four owned framing controls pass: normal transfer, interrupted
adoption recovery, truncated/foreign streams and corruption/component limits.
Six additional owned controller/snapshot controls now pass (ten with framing),
covering actual capsule-prefix restoration without original paths, received
receiver adoption after interruption, preserved provider receipts, pinned-commit
refusal, actual host-process liveness and unknown/live-provider redispatch refusal.
The public `processed-remote-create/inspect/run/recover/locate`commands are wired.
The frozen two-worker
interruption/resume protocol
passes actual763: accepted752source/audio, denied fresh source processing,
byte-exact reference PCM/state,261installed members, independent artifact-only
recovery and both providers stopped. This accepts the remote boundary in
addition to752's executor. Run799 adds the frozen Honey consumer described below.

Use the retained sequence intent as the
immutable request. Its source-window plans and original-zero chunk order remain
authoritative. Register actual results separately: a plan ID never stands in
for a render receipt, actual runtime, output export ID or returned archive hash.
Keep the approved source and all existing component families unchanged.

## Serial producer

One existing bounded remote worker first renders the unchanged source into the
private full-history pool. Later source windows may reuse verified nodes from
that same pool. Immediately retain a completed ordinary source capsule for each
window used; the private pool itself is ephemeral scratch and is not a returned
checkpoint. A lost pool may require rebuilding unfinished source work, but never
invalidates already returned complete source windows.

For each zero-anchored chunk, use the intent's selected source window, complete
original control/FIR support and unchanged whole-project scene. Produce the
processed field, then the declared final-layout master with the actual previous
master export and expected external ID. Never reset the master at the audition,
source-window or batch boundary. Produce reference ears from that actual master
and its mastered speaker history. Keep source/field actual producer-runtime
chains identical across a master continuation; a foreign runtime requires an
explicit new sequence rather than relabeling old output.

## Independent packets and durable progress

Transfer the existing source, processed-field, master and mastered-receiver
capsules independently. Preserve each family's current byte/inventory checks
and external archive/export/job identities. A batch groups separate attachments
under the existing512MiBbatch budget; it is not a larger opaque legacy capsule.
The explicit intent's1MiBmetadata,128chunks and16GiBretained-stage limits remain.
Account for transport staging and temporary copies separately when admitting
worker/controller disk; conservative retained component budgets do not make
scratch free.

A small session ledger records the immutable intent ID, submitted exact commit,
actual provider handle, per-packet role/chunk/IDs/SHA256/bytes and verified
completed prefix. Persist submission intent before dispatch and adopt the
returned provider handle before waiting. Unknown or running provider state is
an observation problem, not permission to submit a duplicate worker.

Receive each packet into a separate incoming location. Hash it against the
external receipt, import it with its existing closed-family reader, and compare
its actual source/scene/profile/clock/predecessor bindings to the intent before
marking the step complete. Publish the verified result atomically. Preserve
corrupt/partial incoming bytes and failed-attempt records. A complete packet
received before a ledger update must be adoptable through those same checks;
recovery must not depend on losing and repeating an expensive render.

Completed field/master/receiver chunks remain useful independently of the
private source pool. Recovery restores authenticated packets and resumes at
the earliest missing stage, with the complete actual predecessor. A fully
complete retry verifies saved work and returns before provider or DSP access.
A compact cached status distinguishes recorded progress from a full artifact
verification and from current remote liveness.

The commands are:

```
balag production processed-session-create review-intent --intent-id INTENT_ID \
  --receiver receiver-snapshot --output review-session --json
balag production processed-session-inspect review-session --session-id SESSION_ID --json
balag production processed-session-work review-session --session-id SESSION_ID \
  --pool /separate/private-source-pool --source-job source-1-20 \
  --source-job source-17-36 --source-job source-33-52 --source-job source-49-68 \
  --max-steps 4 --progress --json
balag production processed-session-adopt restored-session --session-id SESSION_ID \
  --stage receiver-0 --capsule receiver-0.tar.gz --artifact-id EXPORT_ID \
  --sha256 ARCHIVE_SHA256 --json
balag production processed-remote-create review-session --session-id SESSION_ID \
  --output review-remote --json
balag production processed-remote-inspect review-remote --handle-id HANDLE_ID --json
balag production processed-remote-run review-remote --handle-id HANDLE_ID \
  --source-job source-1-20 --max-steps 4 --json
balag production processed-remote-recover review-remote --handle-id HANDLE_ID --json
balag production processed-remote-locate review-remote --handle-id HANDLE_ID \
  --session-directory restored-session --json
```

Creation is pure; unfinished work requires an authorized remote worker. Source
inputs are snapshotted as ordinary jobs and must reproduce the full frozen
intent before execution. A step is a source, field, master or receiver stage;
`--max-steps` bounds new execution, not the musical audition. Source keys are
`source-JOB_ID`; other keys are `field-N`, `master-N`, `receiver-N`. Source
adoption's external artifact ID is the job ID; other roles use the export ID.
An exact source return can fill a pending source without changing its incoming
object/receipt identities. Existing bytes and unknown objects are preserved.

Each published stage immediately receives its own existing capsule and ledger
entry. Incoming archives and request bindings remain in `incoming/` after a
failed adoption. Exact completed exports published before a ledger interruption
are independently verified and registered during recovery. Missing registered
exports/packets refuse work until explicitly restored. Complete retries return
before source inputs, pool, worker guard or DSP access. `inspect --verify` reads
the actual closed artifacts and archive hashes; default inspection reads cached
metadata only and explicitly makes no remote-liveness observation.

Restore, incremental receipt and recovery batch adoption under one session lease.
The batch authenticates its starting prefix, validates each packet and its
immediate dependencies, then performs a fresh semantic verification before
success. Reused validation is bound to configuration/dependency facts plus file
identity and full SHA-256 content witnesses; proofs are ephemeral and discarded
on exit or restart. Individual adoption retains full-prefix verification.
Dispatch `processed-session-dispatch-v2` explicitly references completed source
packets as attachments, avoiding a second copy. The v1 reader remains supported;
archive hashes, closed readers, bounds and actual producer lineage still apply.
Measured behavior and remaining costs.

The ledger is bounded to1MiBand128chunks/32sources; session stages and separate
compressed packets each retain a16GiBcap. Individual capsule bounds stay intact.
Worker scratch admission adds the conservative packet budget and a512MiBstaging
allowance to the intent's original source/component/cache/reserve estimate.
At most64worker attempts and64retained incoming attempts are allowed. The local
session lease serializes mutation; existing component leases and global audio
admission still govern processing. These public commands own execution/recovery;
the frozen Honey consumer is separate from a general consumer-export API.
Durable provider submission and packet streaming are accepted by763 as described above.
The current `expanded_stage_bytes` status field is admission accounting: source
windows use their conservative selected-return bound, while other stages use
measured export bytes. It is not a filesystem-usage report. `packet_bytes` counts
the actual compressed archives.

## Continuous consumer and acceptance

Stream selected original-clock frames from saved final5.1PCM directly to one
codec process. The master already performed the world-speaker fold, shared
dynamics and saturation: do not feed it through the legacy ACN-to-speaker
consumer or master it again. Likewise, make one continuous reference MP3 from
saved mastered-ear PCM; never concatenate independently encoded lossy chunks.
Preserve the exact nonlinear original stereo master as the comparison source.

Freeze the explicit consumer gain, decoded loudness/true-peak bounds and
front/head-turn receiver profiles before the Honey audition. Verify chunk/state/
speaker-history continuity, actual producer/runtime chains, complete original
coverage, source preservation, corrupt/missing-packet refusal and recovery after
a real interrupted step. Require decoded true peak below-1dBTP and matched
comparison excerpts within0.3LU. Independent passive checks and exact provider
stop observation precede acceptance.

Then deliver bars41–56as5.1E-AC-3MP4, reference binaural MP3 and matched stereo
excerpt. Ask for musical review before extending to all104bars. Usable surround
and the separate audible-Atmos qualification keep their distinct exit criteria.

Run799 completes this passage with decoded peak and loudness checks and an
independent packet/state audit. The three delivered files are copied to
`.balag-cache/honey-spatial-review/` in the main checkout. Musical/device review
remains pending; the exact saved-file/consumer provenance and reproduction steps
are in the delivery result.
