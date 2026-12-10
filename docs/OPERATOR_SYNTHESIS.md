# Operator instruments (source v10)

This opt-in body replaces `nodes`/`output` with `operators` and `routing`.
Older graph/sample instruments retain their source semantics. See the materialized
`examples/operator-controls-study` for a complete two-operator source tree.
Run57 on681edc5 passes seven source and five actual remote audio tests.
The palette/audition path and full compatibility are accepted atfe1f14e/runs59–60
(616current+27pinned tests). See synthesis-phase2-v1/ACCEPTANCE.md. This is phase modulation, not vintage hardware emulation.

Each of 1–6 ordered operators has an ID, named v9 envelope, level (0–1),
`tuning = { mode = "ratio", value = 2 }` or fixed-Hz tuning, optional detune
cents, touch response and keyboard attenuation. Ratio tuning follows the note
including pitch modulation; fixed Hz does not. Detune applies to either mode.
`level`, tuning value, `detune_cents`, and `feedback_radians` accept typed
`$param:name` references. Touch response is `floor + (1-floor)*touch^curve`;
keyboard response attenuates away from a MIDI breakpoint with separate low/high
negative dB-per-octave slopes. These multiply each outgoing operator signal,
including its carrier contribution; they are separate from event gain.

All operator envelopes are independent named literal v9 envelopes. A note-gated
operator requires a note-gated overall amplitude envelope. The overall amplitude
owns voice lifetime and multiplies the final carrier sum. One-shot operator
endpoints hold until that lifetime ends; an envelope ending above zero is allowed
for timbre but overall amplitude must finish at zero. Do not accidentally apply
the same decaying envelope twice unless that contour is intended.

Named routing algorithms are `chain`, `pairs` (2/4/6), `parallel`, `fork`, and
six-operator `branch`. They expand visibly in `score` and bounded `context`.
All but parallel require `index_radians` (0–16 or a radians parameter). Custom
routing has explicit `links = [{source, target, index_radians}, ...]` and
`carriers = [{operator, gain}, ...]`. IDs must exist; links are unique and acyclic;
all operators must reach a carrier. Custom carrier weights sum to at most one;
named algorithms use equal normalized carrier weights. No hidden normalization
of the modulation inputs occurs. Parameter references use up to 64 declarations
and continuous lanes on this instrument type; macro/route bounds remain explicit.

Core sine oscillators supply feedforward phase inputs. The actual worker probe
(run56, SC3.13.0/Supriya26.10b1) found FM7 unavailable and SinOscFB available via a
small lowering wrapper. Optional `feedback_radians` (0–2) is self-feedback only on
operators without external phase inputs. It uses the previous raw oscillator
output sample, before that operator's envelope/level. Frequency is control-rate;
feedback ramps between control blocks according to the core implementation.
Unsupported cycles/combined external phase plus feedback are rejected. There is
no implicit block-delay substitute and no DX7/SysEx compatibility claim.

`quality = { oversample = 1 }` accepts integer 1, 2 or 4 (default 1). Operators
run at project sample rate times that factor, followed by deterministic SoXR
resampling before the existing project-frame preroll/crop. Control blocks remain
64 processing samples; continuous-lane knots quantize to 64/factor output frames.
Feedback delay remains one processing sample, so quality can change its timbre.
The render receipt exposes processing rate and timing. Oversampling is not an
alias-free guarantee; the actual no-feedback high-register benchmark and limits
will be recorded before phase acceptance. Old bodies use their original rate.

`balag schema instrument-v10 --json`, `balag score --json`, and
`balag context --detail overview --json` expose the same backend-neutral source
contract; engine-specific UGen names occur only in the lowering implementation.

Known-signal results on the actual worker: zero-index output is byte-identical to
the legacy sine. Unit-index PM sideband amplitude error is below8e-8 against
known Bessel coefficients. Independent transient modulation ends at the exact
plain carrier; touch/key response measures0.125 as specified. Six normalized
carriers measure1/6each; named algorithms, fixed/ratio tuning, detune, live lanes
and crops pass. Feedback repeats bit-exactly at its declared processing rate.
For a deliberately severe24kHz test (5300Hz carrier,5700Hz modulator,index4,
no feedback), unwanted power outside ideal in-band PM sidebands measures
0.515912/0.00886319/4.30269e-9 at1×/2×/4×. This is a finite-case benchmark,
not a guarantee for arbitrary ratios, nesting, register or feedback. Use4× for
bright/high parts and reduce indices/ratios if unwanted foldback remains.
See experiments/synthesis-phase2-v1/known-signal-ci.json for exact receipts.
