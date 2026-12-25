# balag: design

This is the public summary of balag's settled design. The detailed contracts
live in the linked documents; [current status](STATUS.md) says what this beta
does and does not yet do, and [development](DEVELOPMENT.md) covers checks and
contributing.

## Purpose and architecture

- **Music is a plain-text source tree that compiles to offline audio.** Agents
  (and people) edit patches, samples, notes and patterns, arrangement,
  automation and mix. Git is the revision history; stable IDs and the original
  bar/frame clock let edits and feedback address exact places. Generative
  scripts emit the same declarative source.
- **TOML is the source language.** Backend-neutral music/events and balag graph
  operations form the compiler boundary. [Source contracts](SOURCE.md),
  [connected voices](SOURCE21.md), [coupled instruments](SOURCE22.md) and
  [studio processing](SOURCE23.md) keep explicit, versioned semantics.
- The [Web Audio bundle](../web/README.md) reuses Python score expansion and
  resolved voice ownership. The host owns adaptive rules and media resolution.
  Browser DSP support is assessed per operation.
- **Rendering uses SuperCollider's `scsynth` in non-realtime mode** through
  Supriya: no `sclang`, audio device, GUI or persistent server. The backend is
  replaceable; source syntax never exposes backend specifics.
- **Renders are seeded and content-addressed.** The full source and effect
  history precedes any selected crop. Cache and runtime identities bind the
  actual implementation, inputs and assets. Cross-platform bit identity is not
  promised.
- **The agent surface is a noun/verb CLI** with bounded JSON, stable addresses,
  schemas and actionable errors. The project directory is the state; an
  optional MCP server reuses the same operations.
- **Perception has three distinct tiers:** numbers, images and actual audio
  listening. Source and score timing is ground truth. A filename, waveform
  image or text-only delegate does not count as hearing. Measurements and
  human listening are reported as separate evidence.
- **Samples are first-class,** with provenance and processing chains.
  **Reference audio is analysis-only:** local files kept in an ignored cache and
  never usable as sample material. balag does not download audio from URLs.
- **Credentials come from the environment or a named secret** and never enter
  source, logs or commits. Paid APIs are opt-in.

## Distributed rendering

Long pieces render through a compiled graph of computation and validation.
Workers publish closed, immutable objects to one content-addressed cache and
pass their hashes onward; the coordinator checks bounded manifests rather than
audio bytes. Continuous masters keep ordered state across blocks. Recovery is
packet-first: a live or unknown worker is never restarted, and a replacement is
only dispatched after the previous one is observed stopped. See the
[render compiler](RENDER_COMPILER.md) and [iteration design](RENDER_ITERATION_DESIGN.md).

Today the distributed path runs on **Modal**. Making it host-agnostic is the
main goal between this beta and 1.0: five Modal-specific seams (launch and
lifecycle, artifact store, ownership leases, secrets and worker images) become
interfaces with Modal as one adapter, plus a local self-host backend.

## Spatial delivery

Immersive pieces render to a 7.1.4 master. balag exports open formats itself
(multichannel masters, 5.1 E-AC-3 MP4, a declared stereo fold). Dolby Atmos
delivery is an **optional AWS MediaConvert backend** using your own AWS account;
see [Atmos setup](AWS_ATMOS_SETUP.md). Official delivery binds an original-zero
saved programme to its verified source, scene, intent and exact clock. A new
composition requires no edit to the demo list. Planning and extraction are offline.
Dispatch uses a single existing budget ledger and resumable export handle. balag does not ship its own Atmos encoder.

## Licensing

Code is [MIT](../LICENSE); the SuperCollider plugin sources under `native/`
are GPL-3.0-or-later. The demo songs, scores and recordings, live in
[balag-demos](https://github.com/maxinelevesque/balag-demos) under CC BY-NC 4.0.
