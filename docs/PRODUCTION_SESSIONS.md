# Compact production sessions (first slice)

A session is a small index over existing immutable jobs, protected revisions and
durable remote handles. It does not copy the original job, own a render engine,
invent liveness from a PID or replace canonical artifact receipts. Session files
belong in an ignored working/cache directory.

```sh
balag production session-create ORIGINAL_JOB --id lead-study --output SESSION --json
balag production session-inspect SESSION --max-bytes 12000 --json
balag production session-resume SESSION --stop-after render --json
balag production session-resume SESSION --wait-seconds 60 --json
```

Creation and inspection do not start workers. Resume explicitly delegates to the
existing `production audition/resume` controller. The active job's verified stages
and implementation must be valid. A recorded but missing/unknown handle prevents
new submission: missing metadata is not proof that the worker stopped. Submission
intent is recorded before calling the controller, so a crash cannot silently
erase that distinction. A completed job is a no-op, not another remote request.
Explicit `--live` inspection queries the exact saved provider app.

Sessions request bounded best-effort raw-cache retention, including after a
canonical render completes. Otherwise a downloaded audition would lose the
unchanged voice nodes needed for later revisions. The ordinary `job export` and
`production audition/resume` commands keep their previous compact default and
offer `--retain-raw` explicitly. Retention uses the existing capsule byte/member
limits and verified runtime-bound nodes; the cache planner still reports which
nodes are actually available. It is not a promise that every voice fits or that
a changed runtime can reuse it.

Revise through the existing protection/feedback contract:

```sh
balag production session-revise SESSION revision.json --candidate CANDIDATE \
  --feedback EXACT_PARENT_FEEDBACK.json --json
balag production session-select SESSION original --json
balag production session-select SESSION REVISION_ID --json
balag production session-compare-plan SESSION comparison.json --json
```

The declaration's ID names the new entry. `variants/ID` contains the ordinary
protected variant/job and retained feedback; the session index records its IDs,
parent and remote location. All original source/jobs/audio remain intact. If
publication succeeded but updating the index failed, bounded inspection exposes
the retained unregistered variant and refuses more execution until it is handled:

```sh
balag production inspect SESSION/variants/ID --parent ORIGINAL_JOB --json
balag production session-adopt SESSION ID --parent original --json
```

Adoption verifies the existing variant's ID and current parent; it never reruns
the revision or audio. Parent audition changes are labeled stale by the existing
variant contract and block session execution. A declared source-only revision is
not human listening feedback.

`session-compare-plan` selects the active revision and its parent by default;
`--before/--after` select explicit entries. It calls the existing canonical
package planner. Derivation remains the existing serial
`scripts/modal_audition_package.py` controller, with its exact native crop checks,
separate matched copies, no-synthesis guard and receipt. The convenience layer
does not yet launch or journal comparison derivation itself.

For a relocated completed-stage checkpoint, first use `production restore` with
the saved handle and external archive hash. Then attach the restored handle:

```sh
balag production session-create RESTORED/job --id restored-study \
  --remote RESTORED/remote --output RESTORED/session --json
```

The handle must target the exact same job directory and source/job identities.
Moving a session and its referenced jobs together preserves their relative
bindings. Moving only the index does not move audio; restore the missing inputs
instead of treating the index as a checkpoint capsule.

`balag schema production-session --json` describes the sealed index: at most 32
entries, 128 KiB, bounded IDs/titles/paths, explicit parent lineage and active
selection. Writes are atomic and host mutations are locked. Hashes are integrity
records, not signatures. Bounded inspection verifies the active job, its parent
and revision/remote bindings; other historical IDs are recorded snapshots, not a
claim that every old job was reverified on each inspection. Oversized context
requests fail rather than dropping protection or liveness information.

Ten source-only tests pass, including actual protected source changes, fresh CLI
inspection, corrupt metadata, relocation, missing/unknown handle refusal and
adopting a variant after an injected index-write failure. Actual remote session
qualification passes at run 320/f9c9ab3, with independent source/PCM/cache/receipt
verification. Acceptance.
The dedicated workflow exercises interrupted render/restoration, distinct-worker stage reuse,
timestamp/bar-bound feedback, a protected revision, raw-node transfer/hits, exact
opening PCM and canonical comparison via existing public services.

The [spatial production candidate](SPATIAL_PUBLIC_PRODUCTION.md) adds `session-resume --stop-after-spatial-cache N` through the same controller. Streaming scenes count newly completed blocks across poses; static scenes count complete poses. Session inspection exposes the separate receiver identity and verified receiver cache. A stale partial receiver refuses before session submission intent changes; existing completed audio remains inspectable. Actual public spatial/installed qualification is accepted by515.
