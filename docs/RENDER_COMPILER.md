# Render compiler and Modal execution plan

The project owner requested this architecture on 2026-12-08: compile the complete render into
a DAG of computation **and validation**, then compile that DAG into a bounded
Modal orchestration plan. This refines the accepted
[render iteration design](RENDER_ITERATION_DESIGN.md). The existing window-level
graph is a reference and migration path; this document describes its replacement
at finer granularity. The initial typed source compiler and Modal call executor
pass the small audio/recovery controls below. Native study integration, edit
invalidation, interruption/recovery and PCM-cache maintenance now pass within
the scopes in [current status](STATUS.md). Exact-candidate audio-bank qualification
and the complete three-movement demo remain open.

## Two representations

The **logical DAG** describes musical dependencies. Parse and validate the source
once, lower performance/automation into typed original-clock values, then expose
individual voice synthesis, inserts, sidechain detectors, gains, sender sums,
whole nonlinear returns, spatial blocks, stateful mastering, publication,
encoding and their validation steps. Inputs are explicit immutable values and
artifact references. DSP workers consume compiled fragments; they do not reload
or revalidate the entire TOML project.

The **physical plan** maps that graph onto provider calls. Fuse cheap checks and
adjacent operations where that saves startup and data movement; retain their
logical identities, outcomes and recovery boundaries. Parallel branches may
share one warm worker without becoming causally dependent. The compiler must not
turn every logical validation into a separate cold Modal function invocation.
Use existing installed-package, native/runtime, ownership and controller helpers.

The project owner authorizes up to eight standard DSP children plus one coordinator.
Each child remains2CPU/3GiB. New compiled handles freeze `--workers 1–8`, default8;
historical handles without a worker field retain three, and the legacy coarse
graph retains its old policy. Inspection/coordinator defaults remain three unless
the explicit captured policy supplies the larger CPU/memory budget.
The coordinator schedules all ready work permitted by dependencies and resource
budgets, prioritizing the remaining critical path. This is a practical list
scheduler, not a claim to solve optimal resource-constrained scheduling.
No child starts an unbudgeted nested pool. An enlarged simulation is not approval
to enlarge actual allocations.

## Node and edge contracts

Each node declares:

- A versioned operation, relevant implementation/runtime identities and parameters.
- Typed data inputs, including explicit projections of shared compiled values.
- Validation prerequisites and expected validation policies.
- Output types, channel order, sample rate, original-frame range and causal support.
- Resource bounds, provider class, replay policy and permitted fusion boundaries.
- For stateful work, exact incoming state and predecessor dependencies.

Data edges and validation gates are distinct. A validation receipt binds the
actual input content, policy/version and result; it is not a global passed flag.
Changing a validator can require a new check without requiring new synthesis
when the validated canonical value and DSP implementation remain identical.

Bootstrap compilation is itself a small DAG: snapshot, parse, source validation,
lowering and plan validation. Its output is the sealed expanded logical plan.
Runtime linking resolves actual worker/native/backend identities before cache
admission. Avoid self-referential plan hashes by keeping that bootstrap separate
from the payload graph it produces.

## Caching and materialization

Use the renderer's existing raw key algorithm. Other computation keys bind
their actual consumed values, operation implementation, runtime, parameters and
clock geometry. A whole-project revision or unrelated repository commit is
provenance, not an automatic invalidation of every voice. Shared-value projections
must be explicit so this rule cannot silently omit a real dependency.

The storage layer publishes immutable content once. Calls pass artifact locators
and content identities rather than copying complete source tarballs into every
field task. Materialize only necessary inputs and reuse them within a worker.
Actual bytes are authenticated at storage/worker trust boundaries. Validation
nodes deduplicate repeated semantic work; a persisted receipt never waives
verification of newly materialized bytes or permits mutated inputs.

The adapter now publishes results in workers, leaving the coordinator with
dependency/completion metadata. Keep small append-only events with node/call IDs, cache hit/miss, bytes,
timings and outcomes. Recover closed results before retries; live or unknown
calls remain owned.
Retention follows references from pinned programmes, deliveries and resumable
plans. Garbage collection and storage quotas remain explicit and bounded.

## Shared content store and parallel validation

The 2026-12-08 direction is deliberately simple: each phase writes closed
objects to one shared cache by hash and sends those hashes to the next phase.
Use the existing Modal Volume. A content ID is SHA-256 of actual bytes; UUIDs
belong to temporary attempts, not the audio payload. Identical bytes deduplicate.
Keep computation keys separate from object hashes, as the cache already does.

```mermaid
flowchart LR
    A[Voice A] --> CA[Shared CAS: hash A] --> VA[Validate A]
    B[Voice B] --> CB[Shared CAS: hash B] --> VB[Validate B]
    VA --> F0[Field block 0]
    VB --> F0
    VA --> F1[Field block 1]
    VB --> F1
    F0 --> VF0[Validate field 0] --> M0[Master 0]
    F1 --> VF1[Validate field 1] --> M1[Master 1]
    M0 --> VM0[Validate master/state 0] --> M1
    M1 --> VM1[Validate master/state 1] --> E[Continuous programme and codecs]
```

Edges carry content references, not audio routed through the coordinator. Check
nodes run alongside independent computation/check nodes, under the same eight
worker/resource ceiling. A failed prerequisite blocks its consumers. Stateful
masters retain their exact predecessor gate; parallel validation does not permit
skipping a safety check or inventing independent master chunks. Cheap logical
checks may fuse into a warm physical call to avoid one RPC per assertion.

Workers publish complete immutable objects, then small closed manifests. Temporary
or partial writes never satisfy a lookup; competing identical publications reuse
the object, and conflicting computation results refuse rather than overwrite.
Validation results bind subject hash, policy/implementation and declared geometry.
Consumers authenticate bytes when materializing them. Reusing a validation result
does not authorize using changed bytes. The coordinator processes only bounded
manifests/receipts, resource/quota reservations and completion events. It must not
copy PCM, rehash all upstream inputs or inventory the entire cache per result.
Publication and validation are asynchronous work, not barriers in its event loop.

After continuous source/effect processing, a PCM output can also be stored as
content-addressed blocks with a manifest preserving its exact original clock and
channel geometry. Field nodes then fetch only blocks covering their control/FIR
support. This is lossless storage slicing, not time slicing stateful DSP or
restarting effects. Introduce it only after direct shared publication/checks work;
retain legacy full-file consumers and exact audio comparisons during migration.

**Implemented first reduction, not the completed transition:** a retained field
admission originally hashes 6.87 GB across 144 helper reads, although its 33 unique
audio inputs total 1.71 GB and each is 51.84 MB. Promotion now retains freshly decoded
typed values and cache outcomes for that one admission instead of decoding and
hashing them again. Fresh invocations still read actual bytes. The paired
read-only profile
reduces helper reads to 41 / 1.72 GB with the same output identity. This does not yet
move publication to workers, demonstrate new DAG execution or establish an
end-to-end render speedup. Those are the next production change and measurement.

The next implementation now puts closed-result validation, content publication
and computation indexes inside the existing warm worker calls. The explicit
logical checks retain their identities and run in parallel across independent
calls; cheap checks remain fused rather than each starting a new container.
The coordinator accepts only a sealed manifest bound to its exact task, result,
plan and validator, comparing output content references without opening PCM.
Old closed results still have their byte-reading recovery path. Final programme
assembly/audit remains a separate tail operation, outside this scheduling loop.

New computation publications use index/cache-entry v2 with stable hash locators;
v1 indexes remain readable and unchanged. Private physical publication slots stay
unique so workers never overwrite one another's files; the logical content name
is independent of the winning physical slot. Closed markers use a file rename.
This follows [Modal's concurrent-write guidance](https://modal.com/docs/guide/volumes):
different writers own different files, with commit/reload at handoff.
The existing20GiBbound is shared through small atomic byte grants. An owned attempt
inventories once; every new blob/index reserves its exact bytes before writing.
Failed writes keep their grant; a later stopped-owner attempt recounts actual
bytes. No cache walk occurs per publication. Local concurrent/mutation/metadata-only
controls pass. The actual cold spatial control and recovery
now pass all17computed nodes/nine calls, exact serial field/master PCM and states,
287installed members and independent manifest checks. A fresh coordinator recovers
all nine with zero worker submissions or warming. Both providers are stopped.
The same native study replay
now returns the identical previously audited programme with 174 hits/zero misses
and 67 worker-publication handoffs. Graph/programme time falls from622.56sto522.23s
in one observed pair; both runs cap at eight workers. Actual reported execution/
publication intervals overlap six-way in the new run. This is not cold scaling.

The next bottleneck is metadata transport: the coordinator still writes/commits
173 filesystem checkpoints and reloads the Volume for each of67results. Replace
that hot path with small sealed task/completion documents carried by RPC. Workers
persist their own inputs, closed results and publication manifests with their
artifacts before acknowledgment. Keep uncertain dispatch durable before side
effects through the existing atomic metadata service; persist progress in batches
and at completion/failure. Whole-app ownership and exact stopped-provider recovery
remain unchanged. Historical captured launchers keep their old transport. This
transport is now implemented and passes the actual
cold RPC control and expired-journal recovery.
Nine calls/17cold computations reproduce serial PCM/state; the coordinator uses
two progress commits and one final reload. A fresh coordinator recovers all nine
with zero submissions after six temporary dispatch-wave entries are removed.
The matched native study
also completes:221.17seconds for graph/programme publication,335.47seconds for
the controller,174cache hits/zero misses and the identical accepted programme.
It uses seven progress commits and one reload; reported worker bodies overlap
eight-way. This is one unchanged replay, not a cold-render scaling benchmark.
Each ready wave is atomically recorded in the existing metadata store before
submission; workers check the wave's task/slot/request and byte-budget scope,
then persist the wave and input beside their closed output. Task/result/publication
documents travel directly through RPC, with the same bounded/sealed readers as
the file path. Progress is written locally on every transition and flushed in
batches at30seconds and on completion/failure. Only final assembly reloads the
coordinator's Volume. The metadata store's inactivity expiry is not an ownership
lease or artifact lifetime: bounded worker executions finish far sooner, and
closed input/wave/result/publication files persist for later recovery independently
of that store. Plan identity is bound once for checkpoints and rechecked before
successful completion; mutation refuses rather than publishing a successful plan.

## Musical constraints on parallelism

- Each voice retains complete original history and native/runtime bindings.
  Independent voices and insert branches can run together.
- Sidechain processing waits on the required post-insert detector. It does not
  wait on unrelated tracks.
- Sender sums wait on their actual senders. Each nonlinear shared return runs
  once over full causal history; never invent isolated wet contributions.
- Source master gain, source stereo mastering, spatial placement and linked
  spatial mastering retain their existing distinct stages and ownership.
- Spatial blocks run independently only with complete control/FIR support.
- Master block `i+1` depends on validated state from block `i`. Later fields may
  overlap that chain. Time slicing is allowed only with an explicit state ABI.
- A saved continuous programme precedes codecs. Each derivative has decoded
  geometry/level checks. Official AWS encoding is an external-provider node with
  the existing budget/credential gates, not an implicit extra Modal worker.

## First implementation and acceptance

The first implementation is `render_ir.compile_tracks`,
`render_compile.source`, `render_plan.lower/schedule` and
`render_source_ops.SourceOps`. Compiled raw fragments preserve legacy cache keys
and exact performance/connected/keybed types, with an explicit portable type
allowlist. DSP operations consume a one-track adapter or timing-only context;
they never require the authored TOML tree. The source graph exposes post-insert
sidechain dependencies, weighted send references, whole shared returns and
processed contributions. Static sender gain stays inside the existing ordered
sum, avoiding an extra float32 rounding step. Compiled contribution outputs have
original-zero stereo geometry; the spatial/linked-master extension is described
below, while saved-programme/codec integration remains open. The serial executor is an audio qualification path, not a claim of
distributed execution or supported public production integration.

Physical lowering preserves each logical operation/check inside ordered call
membership. It refuses fusion that would add a late external prerequisite to an
earlier operation. The inspection scheduler enforces three standard children,
CPU/memory budgets and state edges; external-provider nodes require their own
authorized scheduler. Scheduling weights are explicitly not measured seconds.
Invocation-local validation receipts bind the specific subject; they do not
authorize trusting transported or restarted artifacts without byte checks.

Thirteen lightweight controls cover typed round trips, denied worker compilation,
original raw-key agreement, wrong clocks/policies/cycles, conservative fusion,
state-chain scheduling and resource admission. Real PCM qualification uses the
existing window-pool installed-wheel probe's `compiled` entrypoint. The actual
control at `7e74cab` now passes all24logical nodes, comparing both processed tracks
and the whole shared return byte for byte with a fresh serial legacy render.
Compiled execution has an empty source root and denies the source loader and
performance compiler. Independent passive audit verifies all278installed package
members against the captured commit, all six WAVs' geometry/finite PCM and all
three exact pairs. The exact Modal app is independently stopped.
Audio evidence.
This does not establish physical Modal overlap, cache/recovery or full-study
correctness. The retained first ownership refusal and second return-packaging
failure remain failed; only the third attempt has complete audited evidence.

The actual accepted30-track movement-I study also compiles to303source-stage
nodes (129checks), lowered to38physical calls. Its4.95MBtyped fragments retain
every original raw key under the same deliberately unlinked inspection backend.
Local source loading plus compilation takes3.26seconds in this single run;
this is not linked native execution or a render speed measurement.
Study inspection.
Sealed plans now round-trip through portable JSON with explicit typed reconstruction;
changed content, unknown ABI fields and clock disagreement refuse before execution.

The next slice is `render_calls` and `render_call_graph`, with a warm
`CompiledWorker` and admitting `CompiledAdapter` in the existing Modal graph app.
Compiler outputs are saved once; physical calls capture only their exact external
references, with no source archive or PCM copied into each input. Children write
private closed results and effect sidecars; the coordinator validates actual bytes,
original-zero geometry, typed logical membership and causal inputs before progress.
Transferred validation receipts are re-run against freshly materialized subjects.
Only their content/policy can agree; an old invocation's path binding never waives
the new check. Closed calls recover topologically before dispatch. Changed/partial/
foreign results refuse, and uncertainty never triggers an automatic replacement.

Eight source-only transport/coordinator controls pass, including storage-root
relocation, changed receipt content, corrupted PCM, link/escape refusal, exact
frontier admission, resource limits, zero-submission recovery and uncertain submit.
The existing graph fixture entrypoint `compiler-fixture` is the bounded actual
audio qualification path; it is not yet a supported whole-production controller.
Actual execution at `64234b6` passes24logical nodes/four calls, all three exact
legacy-reference PCM pairs and280installed members. A separate app/coordinator
recovers every closed call with zero new submissions and the same actual PCM.
Both providers are independently stopped. The initial calls overlap0.34seconds,
while their raw synthesis does not overlap; per-call dispatch/commit latency and
unproven distinct worker readiness caused that gap. Those original results remain
retained. Initial evidence,
recovery evidence.

Ready frontiers now capture/publish their inputs in one batch before adjacent
SDK submissions. The prior checkpoint names the whole uncertain dispatch wave;
only admitted dependencies advance. A bounded readiness barrier establishes distinct
warm container identities, with a pool no larger than the declared ready work or
three children. At `fcd8b6d`, two actual syntheses overlap0.87seconds and complete
with unchanged reference PCM, independently audited installed code and stopped
provider. Runtime setup occurs once per participating container. The tiny graph's
28.21seconds includes substantial metadata, hashing and Volume latency and excludes
earlier setup/readiness; it is not a speedup over the earlier serial control.
Ready-wave evidence.
Eleven offline pinned-SDK checks cover actual resources and foreign responses.

Next integrate per-node cache reuse inside fused calls. Canonical PCM objects use
content identities, separate from computation keys and physical storage locators;
coordinator admission should reuse the bounded immutable artifact store. Preserve
existing raw keys through verified compiled projections rather than hashing the
whole source/plan identity into them. Promote private bytes once, retain effect
diagnostics and recoverability, and use explicit references for bounded retention.
The current relative-path private call format stays readable during this migration.
The implementation now adds content-named PCM/metadata roles to the existing
bounded store and a separate immutable computation index. Only coordinator admission
publishes them. Cached-call v2 explicitly permits exact canonical content to fulfill
a released private copy; an existing changed file still refuses. Validation receipts
remain invocation-local. Cache keys preserve the verified original raw projection,
bind actual processor closure/library runtime and declare ffmpeg/streaming gain.
Per-node cache lookup lives inside physical fusion. Effect receipts/gain traces keep
their portable artifact names and actual storage names distinct during restoration.
Source-only warm/fader/patch, deduplication, mutation and trace controls pass. Actual
Modal execution at `7348dde` now passes four independently audited cases:11cold
misses,11unchanged hits, only one return-contribution miss for a fader edit, and
seven affected misses/four kick hits for one voice edit. All three processed
outputs per case match legacy PCM exactly. One pinned engine and the same two
warm containers serve the entire matrix. Each result stays readable after its
private PCM is released to canonical content. Independent checks authenticate281
installed members, computation indexes, actual diagnostics, finite PCM and stopped
provider. Cache evidence.
The small fixture does not establish full-study speed or scene/spatial reuse. Warm workers now select a pinned engine and
hold at most two compiled plans, enabling reuse across edited source requests.
Whole-plan recovery alone does not satisfy fader/patch/scene caching. Warm runtime
selection should depend on the pinned engine/native binding, with a bounded plan
memo, so successive edits do not unnecessarily reinstall the same runtime.

The next implementation slice is `render_production_compile.production` and
`render_production_ops.ProductionOps`: explicit original-clock world FOA blocks
feed an ordered linked-master chain, using the existing interpolation/float32
quantization and master kernels. New compiled results carry speaker PCM plus exact
incoming/outgoing checkpoints, without inventing ordinary-job or legacy export
receipts. Canonical cache entries retain both PCM and checkpoint metadata; admission
compares the incoming state with the actual predecessor, beyond validating its
clock/profile. Five byte/source controls cover independent fields, ordered state,
ownership refusal, checkpoint transport/recovery, scene invalidation and remote-only
DSP guards. Actual Modal execution at9977aca now passes the existing
`compiler-fixture --spatial --cache-case spatial` control: all11source computations
hit; only three new fields and three masters compute. All three field and
12-channel speaker WAVs and every incoming/outgoing checkpoint exactly match
genuine serial ordinary-job/field/master exports. Three distinct warm containers
participate, with0.50seconds of field-node overlap and exact master ordering.
Independent audit verifies283installed members, all closed call/canonical objects,
legacy capsules and stopped provider. Private PCM copies are released after
promotion. The existing qualification transport admits the130MiBreturn under its
384MiBcompressed/512MiBexpanded bounds; no production capsule limit changes.
The74.10second graph time excludes reference/bootstrap/readiness and is not a
render-speed forecast. Actual control.
The earlier reference setup failure remains retained: directory publication must
use worker-local scratch, then copy only closed artifacts to the Volume. Warm
pool admission uses the widest modeled scheduled frontier, rather than counting
only source roots. The source/compiler fixture remains a qualification surface;
saved-programme publication, supported handles and native-study audio are open.

The actual accepted movement-I source, scene, streaming-gain policy and master
profile compile to363logical steps/159validations and67calls, including15fields
and15ordered master states over the original0–120second processing history.
Native/runtime linking remains deliberately absent in that inspection.
Study plan.

Supported production integration must capture the launcher/helper tree along with
the engine, as the existing controllers do. The experimental fixture's
`--source-commit` selects the archived engine; reproducing an older qualification
also requires its matching captured launcher tree. Native full-study cross-edit reuse,
movement-I execution, saved-programme/codec integration, public controller wiring,
bounded reference-aware retention and exact-candidate regression remain open.

Compile a small existing shared-return/sidechain source into real typed IR and
the logical DAG, then lower it to the existing bounded Modal runtime. Initial
operators should reuse qualified numerical kernels rather than reimplement them.
The legacy whole-window renderer remains the independent reference; wrapping it
inside each new voice/field node does not satisfy this architecture.

Then run the movement-I study and the declared editing/recovery matrix:

- Deny whole-project parsing in DSP workers to prove that they consume compiled IR.
- Compare actual PCM, clocks, source ownership, detector inputs, state and levels
  against the reference on the same qualified runtime.
- Show exact cold/unchanged/patch/fader/scene invalidation and producer calls.
- Demonstrate physical overlap, bounded resources and recovery without duplicate
  live work, including interrupted publication and export.
- Measure compilation, validation, startup, DSP, I/O, cache and return separately.
  Keep the preserved audio regression bank for the exact release candidate.

The in-thread study graph is a design simulation built from the actual30tracks,
43instrument definitions, three returns and15spatial blocks. Its390logical nodes,
177checks and illustrative costs are not production Modal call counts or measured
render durations. Source-stage physical calls have the bounded audio/recovery
qualification above; full spatial extension and representative render performance
remain open.

## Supported compiled mode and saved masters

`balag production graph-create SESSION --session-id ID --source-job JOB
--compiled --workers 8 --output HANDLE` captures one exact intended source/native/gain window
as an unrendered authoring capsule plus the accepted intent. It does not upload
old rendered source windows, field/master packets or a receiver snapshot. The
existing `graph-inspect` and `graph-run` controller retains engine capture, exact
provider ownership, received-return recovery and refusal to replace live/unknown
providers. Legacy handles retain their original mode. Small actual public Modal
qualification passes; native full-study and eight-container qualification remain
separate gates.

Bootstrap links the real native/backend/library runtime once, lowers complete
source history and saves immutable compiled values before dispatch. Warm engines
retain a native bundle with an exact byte inventory. Native activation has a
separate Context lifetime; each Modal method runs in a copy of that context, so
a startup-thread ContextVar is not assumed to propagate to method threads. Actual
native audio through this new boundary remains to qualify. Closed-call recovery
precedes warm-worker startup; a complete recovery need not launch new children.

Compiled saved masters use explicit `master-programme-v2` chunks with their own
producer, field/PCM witnesses and exact incoming/outgoing checkpoints, bound to
the sealed compiled plan. They do not claim to be legacy stage exports. Content
identity excludes volatile provider/call IDs, which remain in the render audit.
The existing programme reader, immutable cache and independent consumer accept
both versions. Nine source/byte controls pass for capture without old audio,
pre-dispatch corruption refusal, cross-thread native context, immutable engine
bytes, deterministic standalone programmes, checkpoint continuity and wrong
headers. Legacy controller/programme controls pass unchanged. This is not yet
actual native-study or exported-audio acceptance.

Historical authoring inputs may retain an older legacy renderer fingerprint.
Compiled capture binds their exact original job ID, source/native/asset bytes,
selection/gain policy and intended window; it never asks the legacy renderer to
accept an old implementation. The new unrendered input changes only renderer/
job identity, records the original job and renderer IDs, and binds current
compiled/runtime code separately. Dispatch v2 records that migration; the initial
compiled dispatch v1 remains readable for its captured handles.

The first public compiled handle at927ea3a completes nine actual calls and
publishes a three-chunk `master-programme-v2` remotely from a26KBbootstrap. Its
provider is independently stopped. Independent saved-PCM/golden comparison and
fresh-coordinator public recovery remain pending. The attempted direct-import
audit launcher failed during SDK serialization before invoking an audit worker;
use the existing app's `programme-audit` local entrypoint for normal CLI hydration.

Public qualification
now verifies the supported controller, final saved-master PCM and exact checkpoint
comparison against the serial golden, plus actual fresh-coordinator recovery of
all nine calls without new child submissions or warming. Its saved programme ID
is unchanged. All providers are independently stopped.

The first actual native study also establishes native activation/context and three
admitted source calls, but fails later on wavetable generation into a shared
Volume root. Declared assets must instead be verified/materialized in private warm
worker scratch. Recipe-derived table caches share that private lifetime, never the
immutable shared input tree; the existing two-plan memo also bounds two asset roots.
Four closed results survive the failure. `recover-execution` invokes the same
coordinator with `recover_only=True`, with no worker object and unchanged numerical
implementation guards, to promote complete results before new work. Actual
closed-only recovery admits all four results with zero new submissions and an
independently stopped provider. Corrected native audio remains to qualify.

The corrected native study at e4308e4 now completes all67calls and publishes a
15-chunk programme. Independent audit at8b514c9 verifies actual finite12-channel
PCM, silent LFE, every chunk byte-for-byte and every incoming/outgoing state ID
against the retained v6programme. Both providers are stopped. Its1334.75second
graph/publication time is not a serial benchmark. Codec/export and actual
eight-worker replay remain separate gates.

Both gates now pass: eight-worker replay
reuses all174computed nodes, executes all363logical steps and returns the exact
audited programme; eight containers pass readiness and seven call bodies overlap.
The independent public export
uses that saved programme with no source restoration or new mastering and produces
the exact accepted v6MP4bytes. Its consumer takes25.21seconds. All providers are
stopped. This does not close edit/interruption/retention, exact-candidate audio-bank
or complete-trilogy gates, nor establish a cold scaling factor.

Qualification snapshots follow selected computation entries, their output content
and diagnostic references only, with a128MiBcap and independent copied-subset
reopening. They never copy the global cache wholesale or delete its originals.
The existing spatial fixture can run a predeclared cold/unchanged/fader/scene/patch
matrix, with a frozen finite patch offset isolating cold computation keys. Every
case compares genuine serial field/master PCM and states; this is distinct from
the later bounded, reference-aware deletion/pinning requirement.
