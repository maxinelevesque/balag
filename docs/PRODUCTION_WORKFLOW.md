# Production workflows

Choose the entry point for the artifact you have:

| Starting point | Workflow |
|---|---|
| Ordinary TOML project; first stereo audition | [Install to first render](GETTING_STARTED.md) |
| Existing job; protected source revision or comparison | The recipes below |
| Processed spatial session plus its intended unrendered source job | [Compiled production handles](DEVELOPMENT.md#compiled-production-handles): `graph-create --compiled`, then `graph-inspect` / `graph-run` |
| Completed saved master; new delivery without rendering the composition | [Saved-master exports](DEVELOPMENT.md#saved-master-exports): `master-export-create`, then `master-export-inspect` / `master-export-run` |
| Saved 7.1.4 programme on Modal | [Dolby Atmos delivery](AWS_ATMOS_SETUP.md) through `balag atmos` with AWS MediaConvert |
| Retained ordinary audition handle or checkpoint | [Audition recovery](PRODUCTION_RECOVERY.md) |

Use the commands for the handle family that created the artifact. A compiled
graph handle and an audition handle have different inspect/resume commands.
Compiled workers publish directly to shared content storage and pass references;
the coordinator schedules dependencies and keeps progress metadata. A completed
graph names the saved master for independent export. Current qualification and
the full-trilogy boundary are recorded in [STATUS](STATUS.md).

## Protected production variants

For a fresh-session checklist and trilogy migration path, see
[production recovery](PRODUCTION_RECOVERY.md).

The production workflow reuses ordinary source, the musical compiler, immutable
audition jobs and render-bound feedback. `production revise` is source-only: it
snapshots a candidate into a **new** job, proves declared preservation and records
its parent. It never changes the original job or starts audio work.

First prepare candidate ordinary source, for example with `balag music compile`
using `PARENT_JOB/source` as its base. Then declare what must remain exact:

```json
{
  "schema_version": 1,
  "id": "suspension-revision",
  "reason": "Develop the later answer while retaining its preparation.",
  "protect": [
    {
      "bars": [1, 8],
      "tracks": ["lead", "pulse"],
      "aspects": ["written", "performance", "instruments", "track_controls"]
    }
  ],
  "protect_controls": ["project:tempo_map", "project:sample_rate", "master", "bus:echo"]
}
```

```sh
balag schema production-revision --json
balag production revise revision.json --parent PARENT_JOB --candidate CANDIDATE_SOURCE \
  --feedback EXACT_PARENT_FEEDBACK.json --output NEW_VARIANT --json
balag production inspect NEW_VARIANT --parent PARENT_JOB --max-bytes 6000 --json
balag job plan NEW_VARIANT/job --json
```

`--feedback` is optional and repeatable, up to16distinct packets. Supplied packets
must bind the exact parent's canonical source, selection, render receipt and mix
hash. Their addresses are re-resolved against that parent, even if a modified
packet was resealed. Stale or unrelated feedback fails. Full packets and their embedded histories
are copied into the variant, so removing the original feedback file does not
break the retained record. Author kind does not establish hearing or preference.
See [feedback](FEEDBACK.md).

Each protection clause has inclusive bars, explicit track IDs and optional
aspects. Omitted aspects mean all four shown above:

- `written` preserves stable identities, exact rational onsets/gates, pitch token/
  frequency, inherited touch and note gain. Notes crossing a bar boundary count
  in every protected bar they occupy.
- `performance` preserves resolved event/voice inputs and exact selected geometry.
  A held voice overlapping the passage is conservatively protected in full,
  including its earlier captured attack and later landmarks.
- `instruments` preserves the complete consumed patch and sample content hashes.
- `track_controls` preserves the entire track control object, including its full
  automation lanes, excluding notes, regions and phrase declarations. It therefore
  also protects knots outside the selected bars; no clipped-lane equivalence is
  implied.

Global protected control references are `master`, `project:tempo`,
`project:tempo_map`, `project:bars`, `project:beats_per_bar`, `project:sample_rate`,
`project:seed`, `bus:ID` and `track:ID`. These preserve the **whole** specified
control object. Unknown scopes, changed protected values and invalid source fail
before atomic publication. The parent/candidate source and previous variants stay
intact, and a rejected variant leaves no partially published directory.

`NEW_VARIANT/job` is an ordinary durable job, with the parent's selection and
gain backend. It retains the existing owned-asset privacy/reference policy and
portable checkpoint contract. `revision.json` binds the parent/candidate job and
source IDs, parent render receipt if present, declaration, protection hashes and
retained feedback. No duplicate render engine, state database or executable
composition language is introduced.

Inspection verifies the candidate and retained packets. With `--parent`, it also
labels the parent binding `current`, `stale` or `unavailable`; without that handle
it says `unverified_against_parent_job`. A corrupt candidate/revision is rejected.
The bounded view preserves the protection summary or asks for a larger budget.

The raw-input comparison identifies unchanged versus changed source inputs for
individual synth tracks. It **does not transfer cache files** or promise a runtime
hit. Actual renderer/runtime cache qualification and downstream state remain
required. Source preservation alone is also not PCM preservation: a changed
earlier effect tail or synthesis graph can matter. The actual integration gate
must compare the protected audio explicitly.

The protected-variant slice passes seven source-only tests, including
cross-bar/held history, atomic rejection, controls, stale feedback, corruption and
bounded CLI inspection. Silent byte fixtures are explicitly control-plane tests.
Unified public remote submission/resume, precise runtime cache reuse and actual
musical feedback-driven acceptance remain Phase2 work. Existing
[job execution/recovery](AUDITION_JOBS.md) and [semantic context](CONTEXT_FORMAT.md)
stay available.

## Comparisons derived from saved canonical audio

`production package-plan` verifies two existing jobs and maps requested inclusive
bar windows into their canonical file frames. At least the render stage must be
complete. Already cropped jobs are supported; a requested window outside either
saved audition fails. This path performs no synthesis or numerical analysis.

```sh
balag schema audition-package --json
balag production package-plan comparison.json --before ORIGINAL_JOB --after REVISED_JOB \
  --max-bytes 12000 --json
balag production package-inspect PACKAGE --max-bytes 12000 --json
balag production package-inspect PACKAGE --public-only --max-bytes 32000 --json
```

The version1 JSON declaration has `schema_version`, stable `id`, and `excerpts`
(at most8 `{id, bars: [first, last]}` objects). `full` is reserved and always
included: it means each complete saved audition, which may itself be a crop.
Optional `images` defaults true. `blind_seed` gives deterministic A/B labels;
the private receipt keeps their before/after key. Share only `public/` when
anonymous presentation matters. This is presentation support, not qualification
of a listener or the original blind improvement milestone.

Optional `matched_lufs` (-36..-9) creates separate constant-gain derivatives.
`peak_ceiling_dbtp` (-6..0, default -1) requires matching. Both clips first target
the declared loudness; one common downward trim protects the peak ceiling with
a0.1dB meter margin. The achieved loudness may consequently be below the target.
Canonical dynamics and native copies are untouched: there is no compression or
limiting. Silent/short/nonfinite measurements produce `unavailable` matching,
never an invented level. Actual matched copies must remeasure within0.05LU of
the calculated change and respect the metered peak ceiling within0.05dB.

The worker-only command is `production package comparison.json --before JOB
--after JOB --output NEW_PACKAGE --json`. It crops the **existing mix**, checks
native PCM byte equality against exact original frame windows, measures numbers,
and optionally draws source-bound piano rolls/spectrograms. It never renders an
isolated source crop. Each package binds canonical source/render/mix hashes,
selection and runtime, derivative runtime, exact frames, PCM hashes, numeric
deltas, matching gains and all published file bytes. The package is bounded to
512MiB/256files. Read-only inspection verifies its seal and complete inventory;
it is an integrity check, not independent proof of execution or musical quality.

Completed packages are verified and reused only for identical source/spec/runtime
inputs. Mismatched outputs fail instead of being overwritten. Publication is
atomic; failed derivation retains the input jobs but has no clip-level resume.
The generic `scripts/modal_audition_package.py` controller uses the existing
serial3GiB worker, transports at most384MiB of input capsules, and refuses dirty
implementation code. The CI workflow `package.yml` fetches explicitly pinned
saved jobs, runs this controller, then retains its complete/partial transfer pack.
An executable guard fails the acceptance run if `scsynth` is invoked; a second
request must verify and reuse the completed package without changing its receipt.
Local staging uses disk-backed output directories, not the shared `/tmp`.
The source-only controller reserves512MiB plus four copies of the bounded input
payload/source archive before loading them; the audio worker independently keeps
its1500MiB admission floor. No analysis or synthesis runs on the light controller.

Seven source-only package tests cover tempo-map/cropped frame queries, bounds,
matching policy, byte checks, corruption/private labels and completed reuse.
Six transport tests cover pinned fetches, selected capsule hashes, redirects and
isolated controller imports. Actual118/1b4075a additionally authenticates6native
canonical PCM slices,6separate matched copies,12actual images, completed-package
reuse and the synthesizer guard. Independent local streamed verification checks
every matched PCM sample against its declared gain (maximum error2.35e-8), plus
the exact original114source/render bindings and external archive SHA.
See compact evidence.
This verifies package derivation; the full feedback/revision/remote/recovery gate
remains required for Phase2acceptance.

## Supported remote audition handles

```sh
balag schema remote-audition --json
balag production audition VARIANT/job --output NEW_REMOTE_HANDLE --stop-after render --json
balag production status NEW_REMOTE_HANDLE --live --max-bytes 12000 --json
balag production resume NEW_REMOTE_HANDLE --json
```

These commands use the existing `scripts/modal_audition_job.py` worker through
`uv run --with 'modal>=1.0,<2' modal run`. A committed repository checkout, `uv`,
network and existing Modal environment credentials are required. No listener
API, service, deployment or persistent cloud volume is created. Only the remote
worker executes audio; the foreground controller transports bounded checkpoints.
`audition` accepts an existing ordinary job, including `VARIANT/job`. It creates
a **new handle outside that job**, then runs one remote invocation. `resume`
uses that saved handle; it does not recreate source or silently change selection.

The sealed `remote.json` binds the job/source/implementation and relative job path.
Each of at most64attempts retains its dispatch source commit, verified stage
prefix, controller/child boot+PID+start token, provider app ID, log, resulting
checkpoint hash and worker report. `resume-index.json` gives the exact public
status/resume commands. Provider IDs are emitted to stderr as compact
`BALAG_REMOTE_PROVIDER` events while work proceeds; stdout remains CLI JSON.
Checkpoint adoption remains the existing optimistic-concurrency implementation,
which rejects a locally advanced stage chain/raw cache or changed previous stage.

Read-only `status` checks actual job bytes and local process tokens. `--live`
queries the exact saved Modal app and validates its ID/runner name; account/user
metadata is discarded. Saved state or an old provider ID is never a lease.
Before another invocation, the previous app must be observed **stopped**. Missing,
ambiguous, running, unavailable and unknown provider handles refuse redispatch;
timeouts do not imply termination. Corrupt source/stages/receipts, stale renderer
implementations and dirty implementation code also refuse remote execution.
Completed jobs return their verified state without launching another worker.

`--stop-after render|analysis|audition` pauses at a completed stage;
`--stop-after-cache N` instead pauses at a completed raw audio node (1..4096).
Both use the existing portable checkpoint contract. A subsequent public `resume`
imports into a different worker/container and verifies runtime equality before
reuse. This is completed-node/stage recovery, not arbitrary DSP-state recovery or
guaranteed result delivery after a provider/controller dies. Logs/attempts and any
returned checkpoints are retained after failure; unknown liveness must be resolved
against that same handle. Local controller locks serialize this host, rather than
claiming a distributed lock across independent hosts/workflows.

Eleven pure tests cover handle binding/corruption/staleness, exact process identity,
unknown/running provider refusal, provider-response filtering/timeouts, locking,
bounded public commands and a declared silent stage-transfer fixture. They do
not establish actual remote recovery: the real protected-revision gate remains
pending. They also cover bounded shutdown waiting, path-free log progress and
restoration without the original job. The ordinary `held-answer.json` recipe is a source-based engineering
revision with two explicit closing pitches, retaining113protected notes and
11global/track control objects; it is not invented listening feedback.

### Restoring a saved session

```sh
balag production restore SAVED_HANDLE --checkpoint SAVED_CHECKPOINT.tar.gz \
  --sha256 EXTERNAL_ARCHIVE_SHA256 --output NEW_SESSION --json
balag production status NEW_SESSION/remote --max-bytes 12000 --json
balag production resume NEW_SESSION/remote --wait-seconds 60 --json
```

Restore requires the explicit external capsule hash and preserves the original
sealed handle/attempt bytes. A separate sealed local locator binds its copy to
`NEW_SESSION/job`; the original job directory need not exist. Import verifies the
portable source, assets, stages and exact job/source/implementation bindings.
Original files stay intact, publication is atomic, and restoration queries no
provider. At most16MiB of controller history is copied, plus one selected bounded
capsule as `restored-input.tar.gz`. Earlier checkpoint archives and private asset
provenance stay at origin; their omission is explicit. Resume still requires a
live stopped observation, rather than trusting the old process metadata.

`--wait-seconds 0..60` adds an explicit bounded wait for an already finished
controller's prior app to finish stopping. Each repeated query addresses the same
saved ID. A timeout, unknown state or active controller never authorizes a new
worker. The confirmed prior observation is retained in the next attempt.
Status and stderr additionally expose validated path-free progress from a bounded
log tail; a saved progress event does not establish current liveness.

Actual119rendered the protected revision and exported its completed render.
Continuation correctly refused the then-stopping app. Its externally pinned
artifact/capsule has been restored locally with this public command, without DSP;
the protected opening mix, entire pulse/landmark PCM and exact worker runtime
verify, and the later answer audio changes. The current `revision.yml` continues
that saved render rather than rendering it again. Actual120/fc7146c verifies that
continuation with21fixed controls and41targeted source tests: a new worker reuses
render, protected mix/stem/return PCM stays exact, corruption is rejected and
completed resume starts nothing. Its final canonical comparison authenticates
6native slices,6whole-PCM gain copies,12images, no synthesis and completed reuse.
Compact evidence.
Exact pre-execution cache planning and the compatibility/requirement audit remain
for full Phase2acceptance. Equal raw keys do not establish transferred cache hits.
`scripts/prepare_revision_continuation.py` securely retrieves the explicitly pinned
saved CI artifact; three source-only transport tests pass.

## Exact cache preflight and complete raw-track seeding

```sh
balag schema production-cache-plan --json
balag production cache-plan runtime.json --before PARENT_JOB --after CANDIDATE_JOB \
  --max-bytes 12000 --json
balag production seed-cache runtime.json --before PARENT_JOB --after CANDIDATE_JOB \
  --plan-id EXACT_FRESH_PLAN_ID --output NEW_SEED_RECEIPT.json --json
```

Input is strict version1 JSON: `schema_version: 1`, `runtime` and optional
`max_transfer_bytes` (0..256MiB, default128MiB). Runtime is the **whole** worker
identity from an authenticated worker report: backend/tool/compiler identity,
ffmpeg, numerical/plot library versions, worker contract and code hash. The light
controller declares this identity; the actual worker resolves it independently
and refuses mismatched retained stages/raw cache before reuse. No local tool
lookup, backend launch or numerical stack is needed for preflight.

The renderer and planner share `render.raw_track_keys`. It binds the same exact
patch/sample content, full event/performance plan, clocks, continuous parameters,
source geometry and declared backend as actual rendering. Whole-project raw keys
stay independent of audition crops and mix-only controls. Required tracks include
sidechain detectors. The refactor preserves historical raw key serialization;
both saved120auditions' actual raw keys independently compare exact.

The plan binds both immutable requests/sources, current implementation match,
declared runtime, required tracks, exact keys, freshly verified full-source WAV
receipts, transfer budget and each completed job stage. It distinguishes unchanged
key from available/verified bytes, candidate hits from potential parent copies,
and missing/changed/corrupt/stale/runtime-mismatched inputs. No filename alone is
a hit. Read-only planning preserves invalid data as evidence. A stale candidate
implementation or invalid stage/runtime blocks execution; archived canonical
jobs remain inspectable. A newly materialized job uses the current implementation.

`seed-cache` requires that exact plan ID and revalidates it while holding the job
locks. It transfers only eligible **whole-source raw stereo float32 WAVs** into
a fresh candidate cache, with matching source-frame geometry, implementation and
runtime. Default128MiB bounds transfer; other tracks are synthesized. Source
files/cache nodes are privately copied and byte-checked, never hardlinked. A new
candidate binding and journal index use the existing checkpoint contract. The
standalone sealed receipt binds plan, job/source/runtime, copied raw keys and
WAV hashes. Existing output receipts and candidate caches are preserved; a stale
plan refuses publication. An already seeded candidate uses its own verified nodes.

Cross-variant insert, send, return, master, analysis and audition state is **not
copied**. The existing renderer processes full context and validates same-job
downstream cache nodes; it does not start an independent cropped performance.
No partial oscillator/filter state or speed estimate is claimed. Raw directory
publication is atomic and binding/receipt writes occur under the candidate lock.
If a controller dies between cache publication and final receipt, re-inspect the
candidate bytes; do not invent a seed provenance receipt. Original jobs stay intact.

Nine source-only tests cover exact key changes, byte/geometry checks, runtime and
implementation mismatch, corrupt/stale plans, transfer limits, protected outputs,
portable node recovery and bounded public CLI/schema without DSP. The separate
predeclared actual121/2e86015control now passes21fixed checks plus9cache and2asset
source tests. Another worker resolves the same runtime, begins with2verified
copied nodes and records2actual hits. Every actual raw key equals preflight; mix,
pulse and landmark PCM remain byte-exact to actual120. Independent local restore
and streamed verification reproduce the exact plan/seed IDs and authenticate
source/copied/imported node bytes. See cache evidence.
This is an actual complete-raw-track reuse claim; no stateful transfer or measured
speed improvement is implied. Final compatibility/requirement audit remains.
