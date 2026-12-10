# Explicit source23 studio processing

Installed source23 is qualified by gate 442, after private mechanism acceptance:
preamp421, tape426, spectral430and owned IR437. Full compatibility447passes
1,258current/27pinned tests; final450passes20fixed/15independent integration checks.
Workflow handoff. Use an explicit
`schema_version = 23`; the default source version and source1–22meaning stay fixed.
`balag schema --json` lists project/arrangement/instrument23schemas, and
`balag schema arrangement-v23 --json` gives exact controls, units and bounds.

Existing track `effects`, `[[buses.effects]]` and `[[master_effects]]` are ordered
chains. Source23adds four processors without changing routing or signal ownership:

| Operation | Mechanism | Live fields |
| --- | --- | --- |
| `colour_preamp` | Matched emphasis/de-emphasis around biased soft clipping and DC blocking | `drive_db`, `bias`, `wet`, `output_gain_db` |
| `tape_echo` | Fractional feedback delay, damping, saturation and fixed wow/flutter oscillation | `feedback`, `drive_db`, `wet`, `output_gain_db` |
| `spectral_band` | Parallel resonant band; optional bounded level-driven gain | `gain_db`, `range_db`, `threshold_dbfs`, `transition_db`, `attack_seconds`, `release_seconds`, `wet`, `output_gain_db` |
| `convolve_ir` | Mono-independent or stereo corresponding-channel owned IR convolution | `ir_gain_db`, `wet`, `output_gain_db` |

Use `automation` bar/value points on eligible fields, as for existing effects.
Arrangement expression can map to these same fields and materializes ordinary
source. Filter frequency/Q, delay/oscillator geometry, IR identity/rate policy and
quality stay fixed per instance. All studio stages retain complete history through
rests and wet0. Crops render preceding history; tails truncate at the project end.
Dry wet0/output_gain0 retains exact PCM, including signedzero.

For a track insert in `arrangement.toml`:

```toml
[[tracks.effects]]
id = "voice-colour"
op = "colour_preamp"
oversample = 2
drive_db = 6
wet = 0.3
output_gain_db = -1

[tracks.effects.automation]
wet = [[1, 0], [5, 0.3], [9, 0.15]]
```

This table belongs to its preceding `[[tracks]]`. Preamp and tape accept integer
quality1/2/4; spectral and IR quality is exactly1. Output rates8..96kHz and full
studio history up to600seconds are bounded. No automatic loudness normalization
is applied. Shared nonlinear returns operate on the actual sum, so wet stems need
not be additive. Use separate matched auditions when comparing colour and gain.

A spectral band may name an eligible `sidechain_track`; the existing dependency
planner supplies that track's actual detector signal, including for a solo render.
Its centre frequency and bandwidth must each be at most0.35of output rate. A zero
range makes the static band explicit; stacked bands retain declared order.

An owned IR insert uses a real promoted sample ID from the existing asset registry:

```toml
[[tracks.effects]]
id = "owned-space"
op = "convolve_ir"
ir_id = "sample-REPLACE_WITH_YOUR_REAL_PROMOTED_ID"
ir_rate_policy = "strict"
ir_gain_db = 0
wet = 0.2
output_gain_db = 0
```

The ID above is explanatory, not runnable. Import/promote only owned material using
existing sample commands. Candidates, references, reference-matching copies,
corrupt bytes and unsupported geometry refuse; reference audio stays analysis-only.
The portable job closure carries only consumed owned bytes and hashed lineage;
original prompts/paths/provenance remain private. A fresh capsule needs no original
asset cache. Actual paths are separate from serialized score/cache descriptors.

IRs are mono/stereo PCM16/24/32 or float32 WAV,8..192kHz, positive duration at most
two seconds. At most16distinct IR IDs/32instances and64MiB converted stereo-double
material per project. Strict rate match is the default. Explicit `causal_sinc`
uses the declared bounded rational Kaiser conversion, preserves complete support
and reports latency/density scale in score/context/receipts. It never trims onset,
compensates latency or normalizes the IR. IR gain acts on the convolved branch at
output time; it does not retrospectively alter stored history. Internal transforms
are bounded to262144with8192frame overlap-add chunks.

`balag score --json` and `balag context --detail mix --json` show source/owned-byte/
conversion/control metadata without importing numerical or provider stacks.
Normal jobs, sessions, workbench, crops and capsules use the existing commands.
Studio processors need no extra native plugin. Existing connected/physical voices
keep their explicit native dependencies and lifecycle policies.

Mechanisms, equations and limitations ·
Owned IR contract ·
Public qualification plan.
