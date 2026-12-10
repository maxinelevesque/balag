# Static measured-head music study

Dry, centred, owned Passing Current excerpt: written bars9–16 plus two tail bars,
21.43seconds at112BPM/48k. `scripts/build_spatial_study_source.py` reproducibly
extracts the source while preserving the selected notes and patches.

`scene.json` is the separate version2 spatial contract. Inspect without audio:

```
balag spatial inspect examples/spatial-nrt-study/scene.json --json
balag spatial inspect examples/spatial-nrt-study/scene.json --detail full --max-bytes 24000 --json
balag schema spatial-scene --json
```

Four head poses, four objects, exact track partition. Rendering requires verified
ordinary-job stems and the pinned licensed rendering-filter dataset on the remote
worker. Current receiver is a static far-field approximation, preserves measured
window latency and adds no acoustic flight time. This is a research calibration
scene; supported production/session spatial integration is a later roadmap phase.

`motion.json` extends the scene to version3with a full head turn, a listener
stroll and a moving lead. Inspect with the same CLI. Its raw filter/audio evidence
is distinct from common+24dB MP3 listening derivatives. Control-sampled geometry
and output-time FIR interpolation imply neither Doppler nor device head tracking.

`pose-grid.json` and `pose-targets.json` declare12listener poses and72digital
targets. Read-only report commands and frame/metric validity rules are documented
in SPATIAL_REPORTS.
