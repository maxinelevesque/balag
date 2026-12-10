# Instrument development workbench

The workbench compiles a small explicit set of instrument alternatives into
ordinary sources and existing durable production sessions. Compilation and
inspection perform no DSP or provider requests. The initial remote gate is accepted
at339/1be2193 (26fixed and13independent checks); connected/repeated banks, semantic
diffs, catalog feedback and saved reuse are accepted at353and public21at364/372. See
acceptance.

```sh
balag schema instrument-workbench --json
balag --project examples/instrument-workbench-study workbench compile \
  examples/instrument-workbench-v1.json --output .balag-cache/my-bench \
  --native-bundle VERIFIED_EXISTING_POOL --json
balag workbench inspect .balag-cache/my-bench --json
balag workbench inspect .balag-cache/my-bench --cell context-round --json
balag workbench resume .balag-cache/my-bench --cell bank-baseline --json
balag workbench resume .balag-cache/my-bench --all --json
```

The native pool is needed only for sources consuming native circuit models.
It is verified and reduced to each source's exact required set, without loading
or rebuilding binaries. Worker host checks remain mandatory. Subsets use the
existing v2 bundle contract and need source18 or newer.

The public production controller pins Modal1.6.4, which supports the retained
2024.10 native image builder. The workbench gate explicitly uses that builder.
An unbounded client upgrade rejected it; switching to2025.06 changed host bytes
and correctly failed native activation. New builder/ABI combinations need their
own qualification. No host check or registered binary is changed for this fix.

A specification selects a uniquely bound track, inclusive phrase bars, a bank
grid and two to eight named alternatives. The first, `baseline`, is unchanged.
Each alternative can set declared static track parameters, replace the literal
instrument under its existing ID, or explicitly replace its `voicing` policy.
Parameters retain the patch's bounds.
A parameter already controlled by source automation refuses; prepare an explicit
source to change that automation. Shared selected instruments refuse until an
independent track binding is prepared. `original` is a reserved session entry ID.

Three scenes use each alternative: `bank`, `phrase` (selected track solo) and
`context` (the same phrase in its arrangement). Context retains full history
before the canonical crop. Inspection reports both audition and complete source
duration and the job count. These are planning quantities, not price/speed claims.

The bank has at most 64 notes over one to six pitches, one to four touches and
one to three positive rational quarter-note gates. Slots round up to whole bars
after the declared gap; a final tail is explicit. The dry bank removes arrangement
automation, routing and effects, retaining patch internals and static parameters.
Bank controls are applied before variant controls. Release tails may overlap;
gaps do not certify isolation. It currently provides separated short/held notes;
repeated/connected performance banks will use Phase3's actual voice semantics.

The optional `bank.articulation` extension compiles repeated/connected banks
through public source21. It requires
`kind` (`repeated`/`connected`), two to eight `steps` with exact relative `at_q`
and integer `transpose`, and an explicit `voicing` policy. Step offsets start at
zero and strictly increase through64quarters. Repeated steps keep pitch;
connected steps include a pitch change. Each grid gate applies to each step;
the final offset extends its group slot. The64-note total includes all steps.
Separate banks retain exactly their existing defaults/source semantics. The
example `connected-workbench-v1.json` declares four overlapping steps per group.
Actual connected music/workbench acceptance is recorded at353.

Source 22 adds mechanical-key policies for physical instruments. Phrase
and bank performances have separate coordinates: `variant.voicing` replaces the
selected track's context policy, while `variant.bank_voicing` explicitly replaces
its bank policy. A separated bank can declare `bank.voicing`; a stepped bank uses
`bank.articulation.voicing`. Declaring both bank forms refuses. A variant's explicit
bank policy takes precedence over that common declaration. All policies are
inspected in the materialized sources and saved manifest. A physical bank without
an explicit bank policy refuses; phrase-time pedal points are never borrowed or
silently removed. Gates for PM voices and mechanical damping are different
gestures even when written notes match. Unsupported instrument/policy combinations
refuse through normal source validation. Prepare an explicit source22project
before comparing these instruments; the workbench does not silently upgrade it.

The physical/PM source-only extension has four passing lowering/refusal/purity
tests; all14workbench source tests pass. The12-cell physical matrix compiles and
inspects without DSP. Actual supported render/report/derivative dispatch now
forwards the explicit private22control; actual401passes20fixed/16independent
checks, including12auditions, global reports, saved feedback and exact fresh bank,
six matched comparisons/24MP3s and the full groove.
Physical acceptance.
That401gate was private. Installed410and full414subsequently accepted public
source22; installed442and full447also accept source23. Exact native host checks
remain mandatory. Final workbench staging consumes the complete instrument+IR
asset closure, including track/shared/master IRs, with ordinary portable capsules.

Each scene is an ordinary production session. Baseline jobs exist immediately;
protected alternatives are created only after their baseline completes. Written
notes, other tracks, project timing, master and buses are protected. The runner
submits one cell at a time and refuses to start another while a prior started
cell remains unresolved. Existing handles own liveness and missing-handle
recovery. Completed cells are no-ops. Optional retained parent raw nodes transfer
only through the existing verified cache planner; workers still check runtime
and record actual hits. There is no automatic acoustic judgment or selection.

Raw-cache runtime includes the job's exact native manifest. Changing that manifest
prevents parent seeding even when backing notes are unchanged; the candidate runs
normally with its own resolved runtime. General cache preflight rejects an omitted,
invented or different candidate native manifest before copying. A worker still
checks the entire runtime. The physical workbench exposed this earlier missing
precondition; rejected cached bytes are retained separately during recovery.

Ordinary session controls remain available, including `production session-resume
... --stop-after render`, inspect/adopt of a retained revision after an index
write failure, checkpoint restoration and source-bound feedback. Keep the entire
owned workspace together when moving it. `workbench inspect --cell` checks even
unregistered planned material. Summary inspection reports recorded IDs; it does
not freshly verify every audio artifact in the matrix.

`workbench compare-plan BENCH PACKAGE_SPEC --cell context-round` pairs saved
canonical audio with its same-scene baseline. Pass its returned job paths to
`scripts/modal_audition_package.py` for existing remote derivative packaging.
The existing packager retains original dynamics, optional separately receipted
loudness-matched WAV copies and images. It does no synthesis. Explicit worker-only
`production package-mp3 SAVED_PACKAGE --output NEW` creates native/matched MP3
listening derivatives and a source-bound delivery index. `production
package-mp3-inspect NEW --json` verifies its files without DSP. The serial generic
`scripts/modal_package_mp3.py` can export up to six saved comparison archives in
one worker. It reads historical verified packages without rerendering them;
canonical PCM remains untouched. Reported metrics describe the source WAV,
with MP3 codec/duration checked separately after encoding.
Comparison plans default to a32KiB context budget because their two native runtime
bindings can exceed12KiB; inspection summaries still default to12KB. The supported
131072byte maximum stays unchanged and can be requested explicitly.
Matched copies refine one constant gain against measured integrated LUFS, since
the absolute loudness gate can change block selection after gain. The target and
peak ceiling stay fixed, attempts are bounded and recorded, and every encode
reads the original WAV. An unreachable target refuses rather than relaxing it.

`workbench bank-report JOB --output NEW.json` is worker-only. It reports per-note
RMS/peak/crest, spectral band ratios, 10ms gate RMS peak-time, first/last gate
energy and early release energy. These are score-addressed proxies, not measured
instrument attack/decay constants or labels such as warm/realistic/better.
`scripts/modal_instrument_report.py` derives these serially from saved capsules.
Allocated performance banks instead emit `instrument-performance-bank-report-v1`:
whole-bank measurements bound to the written/performed/allocation plan. They do
not assign isolated acoustic measurements to overlapping or continuing notes.
Reported allocation counts are planned, not a measured server-node census.

`workbench diff BENCH --cell context-round --json` verifies both material sources
and uses the existing bounded semantic diff against the same-scene baseline.
Source21 diffs include explicit voicing and sounding ownership changes.

After all three scenes complete, save an attributed selection:

```sh
balag workbench promote .balag-cache/my-bench --variant round \
  --reason 'Explain the actual selection and its evidence' --author-kind agent \
  --output .balag-cache/selected-patch --json
balag patches inspect-saved .balag-cache/selected-patch --json
```

The portable directory contains the literal declaration, static controls/bounds,
ordinary bank, consumed owned assets, exact native subset, source/runtime bindings
and three recorded stage chains. It leaves the bundled immutable recipe catalog
unchanged. Audio itself stays in the originating jobs; copied receipts establish
their bindings but cannot verify missing audio. To reuse, copy the declaration
and controls into a new compatible source as for other catalog entries, or create
a new job/session directly from the saved `source` and `native` paths. Existing
provenance and reference-audio exclusions still apply.

`promote --feedback CURRENT.json` (repeatable, at most eight records/128KiB) retains
verified feedback bound to the selected variant's canonical scene audio. Wrong
variant, stale or duplicate records refuse. Saved inspection verifies those
bindings against the retained receipt chains; original audio remains in its jobs.
Attribution stays explicit and is not a hearing qualification. CLI promotion and
saved inspection return compact identifiers by default; `patches inspect-saved
--detail full` retrieves the literal patch/controls and complete evidence record.
