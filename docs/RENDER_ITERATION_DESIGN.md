# Persistent render graph and fast iteration

Accepted by the project owner on 2026-12-07. The next user-visible artifact is a reproduction
of the retained v6surround audition from an independently durable master, without
restoring source or field stages. Existing music and the qualified serial path
remain the reference. Measured baseline.

## Phases and acceptance

1. **Independent master-to-export.** A content-addressed programme commits source,
   scene, original clock, producer receipts, continuous master state lineage and
   actual saved speaker PCM. Export workers consume that object directly. They
   never restore source synthesis or rerun a master. Reproduce retained media/PCM
   and level targets; reject corrupt, missing, reordered, foreign or truncated
   chunks. Time publication, validation, encode and return separately.
2. **Granular durable cache.** Store immutable raw tracks, processed tracks and
   whole bus returns, then field/master/export artifacts on a Modal Volume.
   Keys include actual relevant inputs, sample rate, geometry and native/runtime/
   renderer identities. Use the existing raw key algorithm; a new whole-project
   identity must not invalidate unrelated tracks. Never manufacture a new source
   receipt from old whole-source audio. Publish only after all bytes and the
   manifest close; failed attempts remain uncommitted scratch. Coordinator owns
   cache admission, deduplication and progress. Retain pinned final/review objects;
   garbage collection follows references and a storage budget.
3. **Bounded remote graph.** Parallelize independent full-history track renders,
   independent insert branches and field chunks with complete causal support.
   Shared buses/sidechains wait on all dependencies. Master chunks inherit exact
   predecessor state and remain ordered; pipeline mastering with later fields.
   Exports are independent children of a completed programme. Start with at most
   four active workers total per owned render, standard rates, one coordinator
   and one active render owner; the local machine remains one lightweight controller with
   no local DSP. No premium allocation or provider change is authorized here.
4. **Measured edit cases.** Cold render, unchanged rerun, fader-only, scene-only,
   one-patch and interrupted export. Record wall time, bytes, cache hits/misses,
   producer calls, levels and correctness gates. No speedup claim until measured.

## Persistence and ownership

Use existing typed production handles and transport for committed request/engine
identity and exact-provider observation. Extend the supported path rather than
introducing experiment-specific launchers. Receipts and progress are compact;
keep bulk audio remote and return final auditions plus compact evidence.

Volume publication uses unique immutable object directories and append-only
completion records; local Linux no-overwrite rename is not a Volume requirement.
Writers verify all object bytes before completion and commit before codec work;
readers reload and authenticate actual bytes rather than trusting a ready flag.

A coordinator dispatches only missing dependencies and is the sole writer of its
progress/catalogue. Workers write unique attempt directories and publish closed
immutable content; no worker writes a shared progress JSON or takes a supposed
cross-container POSIX lock. Cache keys have one admitted producer under the active
owner. A same-key/different-content result is a refusal, never silent replacement.
Modal Volume commits precede publication; dependent workers reload before reads
with files closed. Test actual cross-container visibility before qualification.
A mere existing path or persisted verified flag is never sufficient evidence.

Hash/format checks happen at input and publication boundaries. Reuse authenticated
compiled plans and immutable content witnesses within a precise operation, with
mutation detection; never waive original-clock, ownership, finite PCM, predecessor,
level or corruption controls. Reuse existing qualified components where possible.

A stateful processor cannot be arbitrarily split by time. Per-track source jobs
retain original-zero history. Shared nonlinear buses remain whole. Master changes
invalidate subsequent state; an export setting change invalidates encoding only.
Speaker-only review derivatives are a separate explicit contract; legacy binaural
and release qualification remain available. Do not silently drop legacy outputs.

## Current boundary

Phase1standalone programme publication and independent export controller/worker
are implemented. Local byte-only publication/read and focused source/SDK controls
pass. Two separate Modal invocations reproduce the retained v6MP4 exactly;
the second requires no local programme input and hits the persisted cache.
Measured controller times are44.53and56.77seconds, including startup/return;
not a whole-render benchmark. Evidence.
The opt-in durable source-stage cache passes cold/warm/fader/patch PCM controls;
fresh-container warm runs deny synthesis/effect producers. Parallel raw synthesis
passes separate-worker/coordinator admission and downstream PCM equality controls.
Cache controls,
raw parallelism.
The private Modal component adapter now passes a genuine source/three-field/
three-master graph against fresh serial PCM/state. Separate field work overlaps
and ordered mastering pipelines with later fields. A fresh coordinator recovers
all seven closed outputs without graph submissions.
Graph audio,
closed-result recovery.
Supported public handles and durable exclusive ownership now pass actual small
audio/recovery controls. The movement-I study is running through that path;
interrupted-live-worker recovery and full-trilogy integration remain open.
The project owner requested the finer-grained [render compiler](RENDER_COMPILER.md), with
validation nodes and a separate physical Modal plan, after the study exposed
repeated source/schema work inside coarse calls. Effect hydration is currently
namespace-wide and bounded; lazy lookup and reference-aware cleanup are pending.
The existing v6audition remains the accepted technical comparison reference.
