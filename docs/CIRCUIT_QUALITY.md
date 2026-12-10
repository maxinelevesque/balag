# OTA quality and timing contract

Source17 is now an accepted opt-in circuit source; this quality bench ran at its
staged snapshot. Actual190/192 complete the public recovery gate and final195
passes949 current/27 historical/255 fast checks. Phase 1 is accepted. The targets below were fixed
before the first quality worker. The registered native binary is unchanged; no native
compile or paid listener call occurs. Targets are in
`quality-targets.json`.

## Presets and signal path

Draft, balanced and studio explicitly select whole-voice processing at1x,2x and4x.
The native capacitor/root calculation runs at that processing rate. Existing
control lanes remain zero-order held at processing-block boundaries; the root is
solved sample by sample. The backend then uses FFmpeg's soxr resampler,
precision28, and the existing full-performance preroll/crop path. There is no
automatic preset change, extra voltage clipping, gain matching or normalization.

The implicit network has frequency-dependent phase; it is not described as a
constant delay. The decimator compensates its own integer-frame delay in file
output. Its filter history/lookahead and flush belong to the full render, not to
an independently rendered excerpt. No streaming causal/zero-lookahead promise is
made. Canonical excerpts crop a verified full-context render, as actual166 proves.
An isolated impulse now fixes a maximum1 frame peak offset for the resampler itself.
Oversampling cannot remove aliases already present in input material.

## Independent comparisons

The linear small-signal oracle solves the two-integrator network algebraically,
with `s=j*w` for continuous response and `s=2j*Fs*tan(pi*f/Fs)` for the independent
trapezoidal frequency substitution. It does not call the native kernel. Test
100,500,1000 and3000Hz at1x,2x and4x, retaining all three topology outputs. No
prewarping or fitted phase/gain adjustment is allowed.

The nonlinear reference independently integrates the continuous OTA equations
using RK4 at192kHz with4 and8substeps. It uses the actual encoded voltage scale and
damping so that representation differences are explicit. The prescribed input is
a continuous1700Hz sine,1Vpeak,3000Hz cutoff and0.3nominal damping. Its0.24second
trace contains a fixed0.1–0.2second coherent analysis window, with padding for
resampler startup/flush. Reference pair tolerance is1e-7V. The reference and native
results are resampled through the same declared resampler; independence concerns
the circuit integration, not a claim of independent resampler validation.

The symmetric zero-bias model and sine have odd harmonics in periodic steady
state. The coherent DFT retains legal odd harmonic bins below Nyquist and measures
energy in all remaining bins. That measure includes aliases, residual transients
and quantization; it is not a hearing score. The reference must independently
show negligible energy there. Each increased preset must reduce that energy by
at least half, except below the fixed1e-5relative measurement floor. Studio must
stay below1e-3relative RMS. Separate waveform and legal-harmonic error targets
prevent a trivially quiet output from passing. No offset search or gain fit occurs.

## State, channel, solver and cost probes

Each NRT case compares the ordinary stereo lowering with two separate native
instances. An unexcited channel must remain exactly zero. Positive iteration
diagnostics establish active native frames, while a retained input channel proves
sample alignment. A fixed quarter-frame event bias avoids timestamp rounding
across an exact block boundary; the expected integer onset is fixed before audio.
Block1 and64must produce the same active prefix. Diagnostics are never listening
channels.

The stress grid has81 cases and331776processed samples, covering low/mid/high
cutoff, damping, voltage scale and input peak. Each case starts with independent
zero capacitor state and includes a chirp, positive/negative steps, silence and
abrupt valid samplewise cutoff/damping changes. These are stronger input-rate
changes than the public ZOH control path, and do not change that public contract.
Every sample must remain finite, with at most48solver evaluations and1e-10V
double residual. Diagnostic floats use the upward binary32 representation of
that tolerance; this is representation accounting, not an extra solver margin.

Per-case NRT wall time and processing rate are retained, including process startup.
Each NRT invocation has a fixed40second timeout. This measures the actual worker
cost, not a hardware-independent realtime CPU guarantee. The finite grid is not a
proof over every continuous input/control trajectory or the entire physical box.

Held/retrigger/envelope tails, other instrument families, register/touch musical
comparisons, public source17 and serial cross-worker recovery remain separate
Phase 1 acceptance gates even if this bench passes.

## Verified fixed gate

Actual171at67b7787 passes all15 checks. Independent byte/DFT/analytic verification
confirms the returned numeric evidence. RK4pair error is1.69e-9V;1x/2x/4x RMS
errors are0.0170/0.00409/0.00102V. The81case stress grid remains finite with at most
33iterations and encoded residual below the outward binary32 tolerance. The
unexcited channel remains exact zero, scalarized stereo outputs match independent
native instances, block prefixes repeat exactly, and both decimator peak offsets
are0 frames. This verifies the fixed cases, not arbitrary input trajectories.

The first attempt169found a real staged adapter bug: a multi-output UGen was not
recognized as a channel vector. Iterating every nonliteral input before creating
native instances fixes it; targets and binary are unchanged. Both attempts and
all raw diagnostics are retained in the quality index.

For an offline numeric recheck after authenticating the pack:

```sh
python scripts/verify_circuit_quality_bytes.py PACK_DIRECTORY \
  --targets experiments/circuit-modeling-phase1-v1/quality-targets.json \
  --output NEW_VERIFICATION.json
```

This stdlib verifier reports conservative energy bounds where subtraction loses
resolution. It does not describe a below-floor measurement as exact zero aliasing.
Diagnostics contain voltage, residual and iteration channels and are not musical
auditions. Full Phase 1 acceptance remains pending the separate gates above.
