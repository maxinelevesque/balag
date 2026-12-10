# OTA state-variable solver candidate

Phase1 implementation candidate. No public source/runtime support is enabled by
this document or the laboratory UGen. Physical equations and omissions are in
[the circuit notebook](CIRCUIT_MODEL_NOTES.md).

## Coupled trapezoidal step

Let sB and sL be the two stored trapezoidal companion voltages, V the differential
pair's voltage scale, u the calibrated input and k positive damping. With
g = pi * cutoff_hz / processing_sample_rate, each sample must solve

    B = sB + g V tanh((u - k B - L) / V)
    L = sL + g V tanh(B / V).

Eliminate L and solve the scalar function

    F(B) = B - sB - g V tanh((u - k B - sL - g V tanh(B/V))/V).

Its derivative is

    F'(B) = 1 + g sech²((u-kB-L)/V) [k + g sech²(B/V)] >= 1.

The root is unique for the declared positive k. Since the outer tanh lies in
[-1,1], the root is bracketed by sB ± gV. A Newton step is accepted only inside
the current bracket; otherwise bisect. This brackets the **root search**, not the
physical state. It does not clip voltages, replace circuit feedback with a delay,
or reset a difficult state. Update memories only after the residual is accepted:
sB <- 2B-sB, sL <- 2L-sL. A failed solve leaves both memories intact and causes the
host UGen to latch NaN outputs plus a diagnostic; the future production backend
must refuse that render before any encoding or publication can conceal failure.

Candidate constants: at most48 evaluations/sample, absolute scalar residual
at most1e-10V. Input/state/output use double precision internally and explicit
float32 at the server boundary. Capacitor/input laws remain those of the notebook.
No cutoff prewarping is introduced. Public modulation reconstruction, oversampling,
decimation, latency, permitted envelope lifetimes and the final operational range
still require the Phase1 source/runtime contract and actual acceptance.

The candidate's input box is ±10V, cutoff20..min(5000,0.45Fs)Hz,
damping0.1..1.95 and V0.01..10V. The implementation rejects nonfinite values or
invalid bounds. These implementation bounds are not a completed reference/audio
validation over the entire box. Do not infer support for self-oscillation or
negative damping from the monotonic proof; the ladder phase addresses a different
circuit.

## Separate tests

`OTASVF.hpp` is the SC-independent owned kernel. `OTASVFTests.cpp` checks short
native equilibrium, symmetry, Kirchhoff, residual and failure-state invariants.
`OTASVFTrace.cpp` emits bounded finite input/output traces from that same kernel.
Those traces do not form an independent correctness oracle: the reference remains
the separately implemented continuous-equation RK4 path and analytic linear case.
Rate refinement must demonstrate native/reference error convergence.

`OTASVF.cpp` adapts the kernel to a sample-by-sample UGen with independent instance
state and five outputs: low, band, high, residual and iteration count. The last
two outputs are diagnostics, never listening channels. Audio-rate inputs are
consumed sample-wise; scalar/control inputs are held per server block at this
laboratory boundary. A future public adapter must declare its reconstruction
rather than silently call this linear interpolation.

All native builds, trace emission and audio run on the existing serial remote
worker. The source-only host may inspect code, metadata and bounded retained bytes.
Existing Phase0 and legacy production implementations are unchanged by these new
candidate files. There is no silent fallback to a stock resonant filter.
