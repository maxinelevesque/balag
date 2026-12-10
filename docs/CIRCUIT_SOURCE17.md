# Circuit source17 and native jobs

Source17 is accepted as an explicit opt-in public circuit source. Fixed model,
quality, lifecycle and actual190/192 public recovery are verified. Final195 passes
949 current/27 historical/255 fast checks; all18Phase1 requirements are accepted. Source1–16 semantics and accepted pins
remain preserved. Current progress.

## Source and inspection

The ordinary project/arrangement/performance format extends source16 with ordered
`wave_processors`, `kind="circuit_svf"`, `model="ota_svf_v1"` and selected low,
band or high-pass output. The schema requires explicit physical constants and
control reconstruction. The example is a six-second held-note engineering study:

```sh
balag --project examples/circuit-ota-study lint --json
balag schema project-v17 --json
balag schema circuit --json
balag schema circuit-native --json
balag circuit inspect examples/circuit-ota-study/instruments/lead.toml --sample-rate 24000 --max-bytes 12000 --json
balag circuit bundle-inspect SAVED_JOB/native --id EXTERNAL_MANIFEST_ID --json
```

These commands perform no native loading or DSP. Inspectors bound bytes and refuse
pipes, devices, final symlinks, unknown fields and undersized budgets. Source
inspection reports physical and encoded control defaults/ranges, not hearing.

Cutoff, damping, input drive and output gain may be literal or typed `$param:`
references. Temperature, attenuation, capacitance and volts/fullscale are explicit
constants. Bias tracks cutoff at the declared temperature; inspection exposes the
thermal scale and nominal current. Capacitance is part of this bias calibration,
not an independently claimed timbre control. See [equations](CIRCUIT_MODEL_NOTES.md)
and [solver](CIRCUIT_SVF_SOLVER.md).

## State, representation and quality

Each signal channel has an independent native instance, zero-initialized per note.
Held/gliding notes retain that voice and its state. Its lifetime ends with the
existing amplitude envelope; no autonomous tail or implicit retrigger is added.
Separate multisample release voices remain explicitly unsupported with circuits.

Controls use ZOH at processing-block boundaries. The native feedback root is solved
sample by sample. Float32 controls use the nearest representation inside the
already validated domain: damping1.95encodes one step inward. Invalid source values
are refused. Neither input voltage nor state is clipped to hide solver failure.
The candidate kernel's input box is±10V; an actual out-of-domain signal fails the
render. No normalization, hidden DC removal, noise or generic-filter fallback.

Quality pairs are explicit: draft/1x, balanced/2x, studio/4x whole-voice processing,
followed by the declared soxr decimation path. This is not a streaming/no-lookahead
promise. Full-context history is rendered before canonical cropping. See the
[quality contract and fixed results](CIRCUIT_QUALITY.md); the finite test grid does
not prove an arbitrary continuous trajectory or hardware-clone accuracy.

## Native inputs, workers and recovery

Native binaries stay outside Git. Reuse a retained authenticated job capsule or
approved binary; the renderer never silently compiles/downloads a replacement.
The pure manifest inspector checks the registry, corresponding source, build and
ELF bytes. It deliberately does not claim compatibility with the current host.
Worker activation checks the actual host/math/stock-plugin hashes and external
manifest ID, copies the approved bytes privately and cleans them up on every exit.

```sh
balag --project examples/circuit-ota-study job create NEW_JOB --native-bundle SAVED_JOB/native --json
balag production audition NEW_JOB --output NEW_HANDLE --stop-after-cache 1 --json
balag production status NEW_HANDLE --live --max-bytes 131072 --json
balag production resume NEW_HANDLE --wait-seconds 60 --json
```

The agent host remains source-only. The public remote runner selects the existing
qualified SDK worker image when the immutable job has a native dependency; legacy
jobs keep their prior image. This selects a runtime, not a new compiler operation.
Missing/corrupt kernels and mismatched hosts are explicit errors. Direct worker
rendering also accepts `--native-bundle` and optional `--native-id`.

Circuit jobs use request-v3 with a sealed native input inventory and external
manifest ID. Ready and partial capsules retain it before any render stage exists.
Runtime, artifact, host, build and lowering code enter backend/cache/stage identity.
A failed solve or nonfinite raw audio is rejected before encoding/publication.
`production revise` inherits a consumed native dependency, supports explicit
replacement, and records removal for a circuit-free candidate. Equal source or
native identity alone never establishes a raw cache hit.

Ready boundary capsules carry verified raw nodes. After a canonical render exists,
portable transport drops transient raw cache and retains its stage bytes/receipt.
Complete offline restore/resume verifies those bytes without provider credentials.

Changing implementation/native runtime requires a new job or the matching pinned
checkout. Public enablement therefore creates new jobs from the authenticated
source/native/owned inputs of actual176; it does not replay old staged receipts
under changed runtime metadata. No listener/sample API call is involved.

## Retained verified gates

Actual155 verifies the kernel;161host binding;166ordinary jobs/wheel/repeat/crop;
171quality/stereo/block/stress;176held/reset/tail/rates/families/register-touch.
Actual176retains15 finite WAVs and15portable render capsules,12native dependencies
and2owned-asset capsules. Samples are known owned sine fixtures, never references.
The failed packaging run174 has no retained audio and is not accepted.

After authenticating a retained pack, numeric/capsule checks run offline:

```sh
python scripts/verify_circuit_quality_bytes.py QUALITY_PACK --targets experiments/circuit-modeling-phase1-v1/quality-targets.json --output NEW_VERIFICATION.json
python scripts/verify_circuit_lifecycle_bytes.py LIFECYCLE_PACK --targets experiments/circuit-modeling-phase1-v1/lifecycle-targets.json --scratch MAIN_DISK_SCRATCH --output NEW_VERIFICATION.json
python scripts/verify_circuit_public_bytes.py PUBLIC_PACK --targets experiments/circuit-modeling-phase1-v1/public-targets.json --scratch MAIN_DISK_SCRATCH --output NEW_VERIFICATION.json
```

The public gate has27 fixed targets declared before its first worker, covering
actual serial partial/completed recovery, native/owned transfer, refusal cases,
fresh PCM comparison and complete offline restoration. All27 pass in actual190/192;
an independent audit verifies seven capsules, exact recovered/fresh PCM, current
implementation identity and the refused-host diagnostic. The refusal-only followup
retains all earlier positive audio. Public index,
recovery index.
Full current/historical compatibility195 and the complete Phase 1audit pass.
Acceptance. Listener qualification and
the original blind32bar milestone stay separate and unresolved.
