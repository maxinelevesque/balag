# Spatial audio and virtual-listener measurements

Design brief, 2026-12-01. The project owner has Atmos-capable playback and requested a
simulation environment that measures acoustic characteristics at explicit
listener orientations, extending balag's existing numerical mix checks.
The project owner authorized the full execution roadmap as the
active persistent goal. Pure Phase0scene/schema/CLI inspection and geometry are
implemented and source-tested. Static point-ear455, measured-filter458, actualNRT/binaural461, motion464/grid467, room471and private production slices through stereo/whole-mix509are accepted. Supported remote/session checkpoint and installed/public qualification are accepted by515with12fixed/15independent checks plus1,387current/27historical tests. Acceptance. Speaker/Ambisonic and Atmos export/device playback remain required. Atmos is not qualified yet.
The completed instrument/studio baseline is pinned
by annotated tag `instrument-studio-v1` at `150a756`.

## Author a scene; measure a declared receiver

Keep authored sources, spatial scene, receiver model and playback deliverable
separate. A scene names source positions, orientation, extent/width, routing and
trajectories. Listener tests name position, head orientation and either explicit
poses or a time trajectory. Coordinate axes, handedness, angle units, origin and
rotation convention must be explicit and tested before DSP. Musical motion uses
the existing exact musical-time and tempo-map rules; receiver updates and filter
interpolation additionally declare their actual audio/control time domain.

Headphone rendering first uses an explicitly identified HRTF/head model to
produce two ear signals. Speaker reproduction instead needs a declared decoder,
speaker layout and playback-room model. Keep the authored virtual space and a
simulated physical playback room distinct, so a room is not accidentally applied
twice. Device/Atmos rendering is a separate adapter and end-to-end audition.
Atmos support alone does not establish that a device exposes head tracking,
custom HRTFs or a measurable renderer output.

The reference signal path is source audio, then directional propagation/reflection
paths or sound field, then receiver orientation/HRTF, then ear audio and reports.
Preserve arrival directions through room processing: an already summed stereo
room recording cannot generally be rotated as if it retained a full sound field.
Propagation time, HRTF dataset latency and interaural delay have separate declared
conventions; avoid counting a head delay twice or silently trimming dataset onset.

Existing stereo instruments require an explicit spatial extent/orientation policy.
A coupled mechanical bank or nonlinear shared return remains one actual source
or an explicitly supported multi-output instrument. Do not invent independent
per-key wet stems or divide a nonlinear shared output among arbitrary objects.
Legacy stereo source meaning and accepted PCM stay unchanged under an opt-in
extension; the current mono/stereo-only backend, analysis and artifact contracts
are not implicitly multichannel-capable.

## What the environment measures

Every result binds the scene, input audio, pose/time, receiver/HRTF, room model,
renderer implementation, rate, window, units and processing stage. Report the
whole mix and eligible isolated contributions with explicit attribution limits.

- **Ear signals:** left/right RMS and peak, true peak, spectral balance,
  interaural level difference by band, interaural timing/correlation and overall
  binaural loudness using a declared method. These are signal/cue measurements,
  not a guarantee of perceived direction, externalization or preference.
- **Direct propagation:** declared versus observed arrival times, relative
  distance attenuation and directional response. Begin with controlled impulses
  and known signals, so ordinary music is not mistaken for a reliable timing
  probe. Any ITD estimate declares lag range, bandwidth and confidence/validity;
  silence, ambiguous correlation and weak bands cannot manufacture a direction.
- **Room response:** direct/reflected energy, early arrivals, frequency response,
  direct-to-reverberant ratio with a declared direct window, and C80 clarity.
  C80 is the early/late energy ratio using the first80ms as early energy.
  Decay estimates such as EDT/T20/T30 require a sufficiently long response,
  usable dynamic range, documented fit window and quality checks. Derive these
  from the simulated impulse response or an actual declared probe, not arbitrary
  notes or a requested reverberation-time parameter.
- **Pose robustness:** ear-level and spectral variation across head turns,
  source-to-accompaniment energy ratios, motion/filter-transition discontinuities,
  and declared stereo/mono downmix losses. Level variation may be physically
  expected; thresholds are scene/pose-specific rather than blanket invariance.
  Energy overlap remains a proxy rather than measured perceptual masking.

Digital measurements use dBFS/dBTP/LUFS or explicitly relative acoustic units.
Headphone dB SPL requires a real calibration and known playback gain/transducer
chain. Without those inputs, absolute SPL is unavailable. Strict JSON reports
use null plus a reason for undefined/unreliable values. Existing missing-target
failure behavior stands; silence or a truncated room tail cannot silently pass.

Keep three evidence classes distinct: authored geometric intent, measured
reference-renderer behavior, and actual human/device listening. Front/back and
elevation perception need headphone auditions. Do not infer either from the
authored coordinates or from a model that has not passed hearing qualification.

## Small first implementation and acceptance

Start with one listener position and a small finite set of yaw poses, then add
pitch/roll fixtures, motion and bounded position grids. Render short owned probe
signals before a musical passage. Evaluate poses serially on the existing remote
workers, retaining each completed result before the next. No local numerical/DSP
spike, native build, new paid API, provider or persistent server is required by
this design. Implementation must respect the existing resource/transport guards.

1. Define pure scene/receiver/test-plan inspection and coordinate transforms.
   Reserve new public source/CLI semantics only when the actual slice is ready.
2. Qualify static free-field binaural rendering and ear/probe reports, initially
   with an analytic controlled head fixture plus a separately pinned measured
   HRTF candidate. Select the engine only after a bounded NRT/Supriya/adapter spike.
3. Add head motion with explicit interpolation, filter history and latency,
   complete-history crops and deterministic checkpoint/replay semantics.
4. Add a bounded shoebox/early-reflection model, directional room response and
   impulse-response metrics. More elaborate late-field/ray models are later work;
   a short specular response is not evidence of a realistic late reverberant field.
5. Integrate pose-aware musical targets and images, followed by Ambisonic/speaker
   exports and a separately validated Atmos delivery path.

Freeze concrete signals, models, geometry, resource caps and numeric tolerances
before each slice's first acceptance render. Required invariants include known
free-field delay/attenuation, rotation and coordinate consistency, correct ear
assignment, finite/headroom behavior, measured interpolation continuity, exact
crops/recovery and preserved legacy PCM. Symmetry tests use a symmetric analytic
fixture; a real measured person's HRTFs need not be perfectly symmetric. Common
rotation invariance requires rotating the whole relevant world/receiver geometry,
not assuming that a head turn in a fixed room changes nothing.

Receiver/filter assets carry pinned bytes, direction/rate/latency conventions,
provenance and explicit usage rights through a dedicated asset contract. Evaluate
licensed filter datasets as rendering filters, without promoting reference music
to owned sample/IR material or weakening the existing owned-asset policy. No
personalized head scan or other personal-data collection is part of this plan.

Cache source synthesis independently where its existing keys permit. Cache fixed
room paths/fields and binaural responses under the full relevant scene, position,
pose, HRTF and runtime identity. Do not reuse ear audio across changed head poses.
Use block-bounded processing and bounded pose expansion; no all-pose tensor or
unbounded Cartesian scene sweep. An observation timeout does not justify a new
worker while the existing saved provider handle remains unresolved.

The agent-facing output should combine bounded JSON targets, pose/angle summaries,
polar or pose-grid heatmaps, time traces and source-bound MP3 auditions. Example
questions are whether the lead's balance changes excessively through a head-turn
range, whether an orbit causes level spikes, and whether room reflections obscure
the intended phrase contrast. No universal spatial-quality score is implied.

## Primary references and unresolved implementation choices

[Steam Audio's C API guide](https://valvesoftware.github.io/steam-audio/doc/capi/guide.html)
documents listener-relative HRTF direction, interpolation and orientation-driven
Ambisonic rotation. It is a candidate/reference for an offline adapter, not yet
a chosen dependency or an assertion of Dolby equivalence.

[Pyroomacoustics room documentation](https://pyroomacoustics.readthedocs.io/en/stable/pyroomacoustics.room.html)
provides image-source and experimental hybrid room simulation and response
measurement. Its requested/Sabine-derived decay is an approximation; actual
generated response still needs measurement. Evaluate it as a bounded reference
candidate before adopting a dependency or native ABI.

[Room EQ Wizard clarity documentation](https://www.roomeqwizard.com/help/help_en-GB/html/graph_clarity.html)
defines C50/C80 and their early-energy windows. These guide explicit impulse-
response metrics without claiming ISO-compliant physical-room measurement.

[libmysofa](https://github.com/hoene/libmysofa) provides SOFA HRTF lookup with
filter/delay data and interpolated or nearest-direction access. Its default API
can normalize filters; any adopted adapter must explicitly choose and receipt
normalization and delay handling. Decoder, dataset, room fidelity and actual
Atmos export/validation tooling remain implementation choices.
