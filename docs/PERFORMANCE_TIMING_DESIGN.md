# Phrase performance — Phase1 implementation notes

Current status: source15is public through its explicit version without a private
flag. Public114passes140source checks,24core and9owned-asset controls, including
exact staged/legacyPCM, sample/grain/operator production, two-worker recovery and
independent byte-level repeat/crops for7portable jobs. Final115passes775current+27historical tests and140targetedsource checks;
Phase1is accepted. Acceptance.
[Source contract](PERFORMANCE.md), public evidence.
The sections below preserve the chronological implementation decisions.

## Chosen timing definition

The upcoming opt-in tempo map uses exact quarter-note knot positions (`at_q`)
and explicit BPM. Knots interpolate **seconds per quarter linearly**, not BPM.
The integral on each interval is quadratic in beat position. A stable analytic
inverse maps seconds back to beats. This keeps the definition monotone and shared
by score scheduling, gate end points, controls and crop/analysis axes; no layer
should carry a separate approximate beat→seconds rule.

`MusicalTime.create(base_tempo, length_quarters, points)` requires explicit start
and end knots, strictly increasing positions, finite30..300BPM and a first knot
matching the declared base tempo. The final tempo holds for release tails beyond
the piece; geometry still ends at the declared piece end. Positions and sample
rates are bounded, invalid/nonfinite/contradictory data fails, and only `frame_at`
rounds to frames using absolute time. Constant timing keeps the old beat*60/tempo
arithmetic; the legacy runtime path itself must remain unchanged when new semantics
are not enabled. The new core is not currently wired into that runtime.

Local tests establish known integrals and midpoint tempo, analytic inverse across
knots/rational positions/tails, gate integration, constant arithmetic, frame/end
behavior and malformed data. They do not establish actual NRT timing or audio.

## Runtime work still required

- Keep written score onset/gate distinct from performed onset/gate and from the
  actual envelope/decay. Preserve stable authored note identities in all views.
- Add opt-in performed timing/articulation and an exact event representation for
  arbitrary positive rational gates/cross-bar holds; never implement a held tie
  by silently retriggering an oscillator. Existing region/mini-notation inputs
  retain their meaning. The exact source15 shape is still to be finalized against
  all existing compiler/backend consumers.
- Phrase-level timing warps and seeded correlated touch/timing variation must be
  explicit and bounded. A pulse may stay unwarped while a cantilena leans locally;
  global tempo changes alone do not provide independent phrase rubato. Reject
  unwanted onset reordering rather than hiding it in quantization.
- Distinguish overlapping independently attacked notes from one continuously held,
  retuned voice. Held-note pitch/glide and envelope-reset behavior require an
  explicit runtime contract and actual probes; a label cannot establish legato.
- Audit beat-, second- and note-relative envelopes, modulation, project clocks,
  inserts/shared delays, all automation/routing/dynamics traces and frame geometry.
  Tempo-aware code must use the shared map rather than silently falling through
  scalar base-tempo conversion. Define control quantum/interpolation tolerances.
- Extend jobs/runtime identity, source validation/schema/docs, cache keys, note and
  mix contexts, score/image axes, onset expectations and rendered crop history.
- Deliver the same phrase in three distinct performances plus a line leaning
  against a stable pulse. Measured actual onset/gate/clock/delay/release probes,
  constant legacy controls and full-context crop equivalence are mandatory gates.

Do not expose partially wired tempo/performance fields as working. No Phase1 gate
is accepted by a source-only helper or by Phase0's unrelated known-source audio.

## Performed-note planner and raw backend primitive (in progress)

`performance15.compile_performance` now resolves a separate strict planning-v1
JSON document against a materialized Project. This is not a source-v15 parser:
Project.load still accepts only1–14. Every base track must be explicit; omitted
`notes` uses exact parsed region fractions, while `notes:[]` deliberately mutes.
Literal notes name id/pitch/at_q/duration_q, optional touch/gain, timing_offset_q
and gate_scale_q. Independent written/performed positions, gate ends, touch,
source IDs, attack expectations and note-to-voice grouping survive in the plan.

Named disjoint phrases declare exact start/length, optional monotone local warp,
gate scale, connection, glide and humanization. Warp points are local exact
positions plus offsets, with zero-offset start/end anchors; both score/performed
coordinates must increase strictly. No general onset sorting hides invalid timing
reordering, including collisions across simultaneous-onset groups.

Humanization uses separately hashed project/voice/phrase/note/control seeds and
bounded fixed-point correlated innovations, not mutable global RNG state. Timing
is at1/65536quarter resolution, touch at1e-6; touch clipping is explicit in note
reports. Correlation1 holds a phrase's first offset; adding another phrase does
not redraw existing notes. Touch is expression, not an implicit gain substitute:
it becomes audible only through the instrument's declared touch routes/layers.

Retriggered overlapping notes retain separate attacks. An explicitly held phrase
requires contiguous written pitched gates without source overlaps/gaps or gate
scaling. It produces one attack with retune/touch/parameter landmarks and one
final gate-off, not repeated oscillators/envelopes. Intermediate performed gates
end at the next retune, with source gates retained independently. Glides cannot
overrun the next landmark. Bounded256landmarks/512pitch segments interpolate
semitones linearly between resolved wall-time positions. Captured parameters
cannot silently change underneath an already held envelope.

The optional PerformedBackend capability has a raw-track prototype using the
existing non-realtime backend. The ordinary render_track path remains separate.
The raw prototype rejects stale plans, advanced instrument families and legacy
sine routes until their contracts are integrated. Its first touch/gated-graph
probe has since been extended with actual beat/second-clock and continuous-lane
measurements; those remain optional raw paths rather than full source15 support. These are TEMPORARY integration limits, not a
narrower Phase1 exit gate. Full source15 clock/automation/routing/asset-family
support and public schema/CLI/runtime acceptance remain mandatory work.

The raw probe preserves actual OSC and SynthDef bytes, so synth attack count and
gate messages can be decoded rather than inferred from labels. Predeclared
onset/held-contour/continuity/repeat/pulse/legacy controls are in
experiments/musical-workflow-phase1-v1/raw-probe-targets.json. Actual audio remains
to be run; unit tests and plan records are not rendered evidence.

## Actual raw primitive and geometry integration

Raw run98/c6a7feb passes73targeted source tests/global lint and25fixed actual
program/audio checks. The real held voice uses one SynthDef instance and no
retrigger; pitch/glide/continuity/release, performed onsets, tempo geometry,
seeded repeat, grounded pulse and preserved legacy PCM all pass. See
experiments/musical-workflow-phase1-v1/raw-probe-index.json. Two earlier partial
attempts are preserved; a NumPy-derived boolean prevented JSON publication, now
fixed without changing targets. No source15 or full-phase acceptance is claimed.

The next integration centralizes Project duration, absolute bar boundaries and
written/performed event times across renderer generations, routing, durable jobs,
onset analysis and view axes. Historical arithmetic order remains explicit for
source1–14. Tests separately exercise future variable-map helper geometry without
enabling Project.load15. Controls/delays/clock consumers still need integration;
this geometry change alone is not a tempo-aware production runtime.

The control compiler now accepts the shared MusicalTime map and meter explicitly
for gain, continuous voice parameters, sends/returns and both legacy/depth effect
lanes. Bar coordinates become absolute sample frames through the integral; native
values interpolate linearly in wall time between those knots, with endpoint hold.
Source1–14 calls retain the old arguments/output and arithmetic. Five pure tests
cover variable-map gain/parameter/effect/routing coordinates, validation, source
immutability and explicit refusal of still-unwired variable beat delays. Seconds
specified reverb/dynamics geometry remains seconds. This helper integration is
not public source15 support or actual variable-control audio acceptance.

## Beat and second control clocks — next raw gate

Performed plans now carry their resolved map, not just a duration or hash. The
raw backend can compile continuous parameter lanes against that map. Its optional
expression lowering integrates beat phase analytically at control rate; note
origin subtracts the beat at the real attack, project origin stays shared. Held
retuning resets neither clock. A delay_seconds field postpones its own clock and
fade in wall time. Explicit rate_hz remains a wall-time rate. Key tracking in this
performed branch follows the held nominal pitch contour; legacy key behavior and
all source1–14 no-plan lowering stay unchanged.

The raw source-v9 beat/second expression route now has a path; legacy sine-route
modulations and advanced instrument families remain temporarily rejected here.
Fixed Nyquist validation uses the fastest tempo knot rather than only base BPM.
Public source15 is still disabled. The new backend inverse shares the analytic
segment definition and is used only in the optional performed branch.

Actual clock/control gate targets are committed in control-probe-targets.json
before execution. The source14 DC fixture plus separate performance input lets
ratios expose the control value directly without treating envelope/spectral
inference as hearing. Project/note beat clocks, second clocks, delay/fade,
continuous parameter samples, fixed-base-tempo negative controls, repeat, finite
geometry and the old accepted PCM hash are all explicit. Source-only tests do
not establish that these UGen graphs or continuous lanes have passed actual audio.


Actual run101/517155b passes86targeted source tests/global lint, all25raw phrase
regression checks and11new clock/control checks. Factor error bounds measured:
continuous0.000169, beat clocks0.001241, second clocks0.000758; fixed-base-tempo
negative controls have mean errors0.285/0.360. Fresh repeat and legacy PCM hashes
agree. Every source variant is authenticated after ordinary source canonicalization,
with actual program/WAV/plan bytes bound to the archive and receipt. No local DSP
or hearing claim. See control-probe-index.json and raw-regression-verification.json.

The broad compatibility attempt99 ran723current tests with one duck-typed legacy
analysis-score error; the fix preserves the old constant-score input and requires
explicit timing for future variable scores. Source regression passes; a complete
current/historical rerun is required before counting compatibility. Phase1 remains
open; these raw gates are primitives, not its public production acceptance.

## Beat-coordinate delay contract (implementation; audio gate pending)

An opt-in resolved map now selects beat-coordinate finite feedforward taps. At
output time t with global quarter coordinate q(t), tap k reads the complete delay
input at T(q(t)−k·distance). Before beat0 it is silent (1e−12quarter numerical
boundary tolerance); source reads interpolate linearly between sample frames.
There is no extra normalization or energy compensation. Wet/decay controls are
evaluated at output frames. Changing tempo consequently time-warps/pitch-shifts
the delayed material; this is explicit, not a frozen base-tempo approximation.
Linear interpolation does not imply bandlimited resampling or transparent pitch.
Seconds-valued chorus/reverb geometry remains seconds. Source1–14 fixed delays
retain their old integer-frame rounding and implementation.

MusicalTime resolved bindings carry validated bounded numerical knot/rate arrays;
exact authored fractions remain in the musical source and source identity. The
receiver reconstructs integrals, rejects contradictory constant flags/order/base
rates and checks sample rate/project frames. Beat delays cannot also carry a
fixed delay_frames/time_seconds substitute. Processor/cache/jobs identities cover
the time/delay/performance helpers. Even nonautomated beat taps select the dynamic
processor; production crops remain full-stage-then-crop, retaining earlier input.

The streaming implementation pulls one contiguous bounded span per output block
per tap from the immutable upstream file. Tempo limits bound that span to about
10blocks. It does not allocate a full-song array or a long delay ring. Tests cover
binding/scalar tap semantics and unchanged legacy compilation. Actual fixed
impulse/signal, automation, chunk/repeat, crop/history, cache-selection and legacy
controls are declared in delay-probe-targets.json before execution. Source15 is
still disabled; these helpers do not accept the full phase or public runtime.

Actual delay103/070ea95 passes90targeted source tests/global lint and all14fixed
signal/pipeline checks. All six impulse peaks hit predicted sample frames;4222
independent scalar-reference samples have maximum error3.72e−9. Chunk257 versus
8192and fresh repeats are PCM exact; the full-context crop agrees exactly, while
discarding earlier input changes it by0.0625peak. Static beat taps select the
proper processor and verified cache hits skip processing. Legacy fixed delay PCM
is exact. See delay-probe-index.json. The earlier control/geometry primitive's
full102/dcc5546compatibility also passes732current+27pinned historical tests; that
result predates the new delay implementation and is separately receipted.

## Instrument family integration (raw path; actual gate pending)

The performed backend now lowers existing operator/additive/wavetable/resonator/
pluck/sample/grain families through their normal owned-asset machinery. A held
voice requires a note-gated amplitude envelope, including reusable references and
segments; it does not restart operators, excitation, sample position or granular
trigger/random streams at written note landmarks. A one-shot body may naturally
decay or run out while the note is held. The contract is continuous voice lifetime
and retuning, not a promise of infinite sustained energy or acoustic realism.

Sample playback now uses the performed pitch contour; operator key scaling uses
nominal performed pitch before expression pitch offsets. Legacy sine routes follow
note-relative elapsed beats through the shared map and do not reset at held
retunes. Ordinary source1–14 no-plan lowerings retain their old frequency/clock/key
paths. Performed voices use OffsetOut for sample-offset onset placement; gate and
control updates remain at the engine64processing-frame control quantum. Actual
onset/gate tolerances must be measured, not inferred from plan timestamps.

A graph whose pitch_envelope captures frequency at onset cannot retune that same
held capture; it must explicitly retrigger. Constant-pitch held use remains valid.
Existing onset-captured parameter constraints also remain. The new family gate
predeclares target-conditioned spectral measurements, known-grain windows after
stable retunes, real OSC attack/restart counts, repeats, release, operator key
ratios, legacy route phase and owned asset receipts. No generic pitch tracker or
hearing/preference assertion follows from those engineering tests. Public source15
and complete production/context/schema/job acceptance are still open.

The first family104attempt retained passing raw25andclock11regressions, including
the original legacy PCM. Sample-offset performed attacks now measure within
2.88e−5s of plan times in that raw fixture. The family pack itself was rejected
because runtime sample caches were under its publish directory; its family
measurements were not returned and do not count as verified evidence. Runtime
roots now live outside published output; source export uses the existing bounded
ordinary-TOML allowlist. Owned sample cases additionally export ready source/asset
job checkpoints through the existing privacy-filtering transport, with the private
performance document kept explicit and separate. These are not completed performed
jobs. A source regression checks cache exclusion; the generic pack guard stays strict.

Phrase touch_curve points now name exact written-relative at_q and a0..2
multiplier, with explicit phrase start/end anchors and strict increasing positions.
Each note samples/interpolates the multiplier at its written onset, multiplies
its inherited touch, then adds seeded touch innovation and clips0..1with an
explicit report flag. Phrase rubato does not move this expressive contour relative
to written notes. Held voices receive touch updates at note landmarks without
reattack; this is onset-sampled expression, not a claim of continuous interpolation
between held landmarks. Existing gate_scale_q, overlap and held connections remain
the explicit articulation controls; no acoustic style is guessed from a label.
Pure tests cover curves, clipping, warp independence, pulse preservation and held
updates. Actual expressive-curve acceptance remains part of public Phase1 work.

The105family retry retained a complete additive checkpoint and a rendered granular
WAV/program/source/owned-asset capsule before a probe-reader error. The pinned
Supriya decompiler cannot instantiate PulseCount because that core unit is absent
from its Python UGen catalog. This is a decoder failure, not evidence of silence or
bad synthesis. The actual capsule is authenticated and its ready source/assets
import successfully; the partial family gate remains unaccepted.

Program inspection now reads the bounded SCgf-v2 name/control table directly,
without reconstructing UGen classes; actual OSC still supplies attacks/gates.
The saved additive and granular SynthDef headers decode successfully using only
stdlib locally. Boundary tests cover truncation, counts and an unknown unit name.
The next actual family run includes PM and feedback operators, oversampling,
referenced envelopes, key scaling, sample/grain/resonator release and asset bytes.
Predeclared acoustic targets remain unchanged; actual success is still pending.

Family106returned108authenticated files and49passing partial checks across ten
cases, including modal/pluck/sample/granular and PM/feedback operators. It then
rejected the key-scale probe's positive high-register gain: the settled source10
schema permits attenuation there. The probe now declares−12dB/octave, with its
expected attenuation formula and unchanged error tolerance; no audio for the
invalid positive-gain case had run. All13derived probe variants now validate in
pure source tests before DSP, preventing another late schema failure. Full family
acceptance remains pending; partial outcomes and source assets stay retained.

Actual family107/783090f passes98targeted source tests/global lint and all65fixed
checks across13cases, including PM/feedback/oversampled operators. Every case
uses one actual held SynthDef with no gate restart, passes release/finite/geometry
and fresh PCM repeat checks. The44known-pitch-conditioned windows deviate at most
0.07926Hz; key ratios at most3.64e−8 and legacy beat-route factors1.04e−5. These are
conditioned engineering observations, not blind pitch tracking or model listening.

Local stdlib authentication verifies all13intended source variants, performance/
plan hashes, every returned file, actual program bytes, two ready owned-source
job imports and the periodic-table asset capsule. Ready capsules restore source/
assets only; the separate performance document is still private raw input, not a
completed public job. No reference material or external generation is used.
See family-probe-index.json and progress-index.json. Whole Phase1 remains open;
public source15/materialization/context/score/perception/production/job integration
and its final musical/compatibility gate are next. No additional raw variants are
needed before that integration unless a new implementation issue requires one.
