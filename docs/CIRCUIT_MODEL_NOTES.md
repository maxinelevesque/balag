# Circuit laboratory v1: two-integrator OTA model

Phase0 derivation and **proposed** runtime contract. No source17 or public circuit
instrument is enabled. The laboratory linear native probe and nonlinear reference
are separate implementations with different purposes.

## Idealized circuit and units

Two ideal differential-input OTAs charge two grounded capacitors, with ideal
buffering and a resistive feedback summer. Define capacitor voltages B (band) and
L (low), input U, summer error E = U - k B - L. This sign convention gives
negative feedback for k > 0. Each input voltage is attenuated by a before an
ideal matched bipolar differential pair. The pair's output current is

    Iout(V) = Ibias tanh(a V / (2 VT)), VT = kB T / q.

Kirchhoff capacitor current laws give

    C dB/dt = Ibias tanh(a E / (2 VT))
    C dL/dt = Ibias tanh(a B / (2 VT)).

Use exact SI constants kB = 1.380649e-23 J/K, q = 1.602176634e-19 C. At300K,
VT is approximately25.852mV. Nominal C =10nF, a =0.1, Vscale =2VT/a
(approximately0.51704V). To set the small-signal angular frequency w, choose
Ibias = w C Vscale. At500Hz this is approximately16.24microampere per OTA.
Input calibration is1volt per digital full-scale unit, before explicit drive.
All states are volts; derivatives are volts/second. k is dimensionless damping,
not a generic normalized resonance knob. Linear-limit Q =1/k.

This is an idealized circuit family, not the complete LM13700 or another chip.
Finite supply rails, parasitic poles, output resistance, buffers, linearizing
diodes, mismatch, leakage, noise and op-amp limitations are absent. TI's datasheet
is background on a real OTA and those missing behaviors, not validation of this
particular idealization. No commercial synthesizer schematic is claimed.

The Phase0 parameter box is20–5000Hz, k0.1–1.95, C0.1nF–1microfarad,
T250–350K, a0.001–1 and input calibration0.001–10V/fullscale. This bounds the
laboratory declaration; it is **not** a proven production operating range.
Exact zero input/state stays zero. Both capacitor states start uncharged unless
explicitly declared otherwise. Do not invent noise to initiate oscillation.

The current cutoff control retunes bias at the declared temperature to maintain
small-signal frequency. It therefore does not model fixed-current thermal drift.
Phase4must distinguish those control/physical experiments explicitly.

## Independent reference and linear oracle

`scripts/circuit_reference.py` directly integrates these continuous differential
equations using classical fourth-order Runge–Kutta and continuous prescribed
input at every substep. It does not call the native solver. Remote convergence
checks halve substep duration twice; they are not a proof over all inputs.

In the small-signal limit, dB/dt = w(U-kB-L), dL/dt = wB. The zero-state,
constant-input, underdamped solution is independently analytic:

    alpha = w k/2, beta = sqrt(w*w-alpha*alpha)
    B(t) = U w/beta exp(-alpha t) sin(beta t)
    L(t) = U [1-exp(-alpha t)(cos(beta t)+alpha/beta sin(beta t))].

The native Phase0 probe implements the linear trapezoidal two-integrator system,
not the nonlinear OTA law. With g = w/(2 Fs), memory states S1,S2:

    B = [S1+g(U-S2)] / [1+g(k+g)]
    L = S2+gB
    S1 <- 2B-S1; S2 <- 2L-S2.

There is no prewarping: the physical frequency parameter and bilinear frequency
warping remain distinguishable. For the step at the first processed sample, the
initial half-weighted input gives a half-sample effective step onset. Compare
native sample n starting at zero to the analytic solution at(n+1/2)/Fs; never
search for an offset that makes an unrelated waveform appear correct. A separate
counter proves actual constructor/start/block/sample geometry.

Actual151observed the64-frame NRTblock start at frame1152for the nominal0.05s
bundle at24kHz, versus frame1200with block1. Outer file lengths also differ.
The first1024counter-identified processed samples match exactly; the entire
block64fresh-repeat PCM matches. These facts do not establish absolute scheduler
sample accuracy or full-file equality across block sizes. Production integration
must retain the established timing semantics rather than hide this distinction.
The raw fourth channel is a counter, not listenable audio.

## Proposed production contract to resolve in Phase1

Concrete **proposed**, not yet loadable, source17 representation: copy the
source16project/arrangement semantics unchanged and extend the existing ordered
`wave_processors` list with a neutral circuit topology. For example:

```toml
# balag.toml: schema_version = 17 (NOT enabled in the loader yet)
# Instrument fragment; existing oscillator/envelope declarations are retained.
[quality]
oversample = 4
circuit_preset = "studio"

[[wave_processors]]
id = "voice-filter"
kind = "circuit_svf"
model = "ota_svf_v1"
output = "lowpass"
cutoff_hz = 500
damping = 0.5
input_drive = 1
input_volts_per_fs = 1
output_gain = 1
temperature_k = 300
input_attenuation = 0.1
capacitance_f = 1e-8
state = "per_note_zero"
control_reconstruction = "zoh"
```

The initial proposal exposes low/band/high choices, maps musical frequency to
bias current as derived above, and retains physical constants and the equivalent
SCfloat32 values in inspection. Quality selects the existing whole-voice NRT
oversampling/decimation path once independently validated. A4xhigh-rate raw trace
alone does not validate that decimation path or its alias/latency behavior.
Drive precedes the volt/fullscale conversion; output divides by that same
calibration and applies explicit output gain. It does not normalize or remove DC.
ZOH denotes held control values at documented processing-block boundaries,
distinct from the sample-by-sample circuit solve and any eventual linear ramp.

Native filenames/paths/UGen names are excluded from musical source. A separate
worker-native manifest binds kernel sources, compiler/headers/architecture and
the actual binary to the raw runtime and portable job. A completed render must
carry that authenticated binary/manifest so a fresh worker can identify and
reuse it without assuming a new compile produces identical bytes. Unknown,
missing, corrupt or incompatible native input must refuse, not rebuild silently.
Initial Phase1support must explicitly reject any instrument lifecycle it cannot
preserve, especially separately scheduled multisample release voices, rather
than quietly bypassing their circuit stage. Resolve/test those lifecycles before
advertising support. These are implementation gates, not shipped capabilities.

An explicit opt-in next source version would declare a circuit topology ID,
calibrated voltage scale, physical parameters or explicit musical mappings,
per-note lifecycle, initial state, output selection and quality preset. Musical
frequency/drive/damping modulation must be sample-resolved under documented
reconstruction. Per-note state is independent for each voice/channel. Persistent
track circuits would be a separate declared lifetime, not a hidden change.

Use an implicit nonlinear solve with declared residual/iteration bounds; candidate
Newton/safeguarded methods must be tested against the separate reference before
selection. Never solve feedback through an SC block-delayed feedback bus. Bind
native binary/source/compiler/headers/ABI, architecture, discretization, solver
and reconstruction/decimation to the runtime and raw cache key. A portable capsule
must bind and authenticate the exact native artifact; missing/mismatched plugins
and latched solver diagnostics must fail the job rather than publish silence or
substitute a generic filter. Phase0 tests failure transport only in its dedicated
probe controller; integration with ordinary production jobs is still required.

Oversampled references, alias comparisons, nonlinear residuals and the allowed
production range remain Phase1gates. No physical realism, acoustic preference or
qualified model hearing is inferred from passing a linear build/load experiment.

## Sources and code provenance

Exact downloaded bytes and source URLs are pinned in
`experiments/circuit-modeling-phase0-v1/references.json`; PDFs remain ignored.
Simper's trapezoidal SVF notebook supplies the linear nodal baseline; the ideal
nonlinear differential-pair substitution above is separately declared. New C++
code is owned here and scoped GPL-3.0-or-later under `native/circuits/COPYING`;
no Faust, Cytomic or third-party filter implementation was copied. Installed SC
headers retain their own notices and are hashed with the native build.

Staged inspection/native dependency contract and remaining job wiring:
[CIRCUIT_SOURCE17.md](CIRCUIT_SOURCE17.md). Source17is still disabled.
