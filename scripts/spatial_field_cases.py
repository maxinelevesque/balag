"""Frozen static field qualification names and known scalar probes."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = "experiments/spatial-phase5a-field-v1/targets.json"
CHECKS = (
    "frozen-source-field-implementation-and-inputs",
    "isolated-installed-package-and-pure-public-cli",
    "actual-four-channel-canonical-music-encoding",
    "actual-eight-speaker-and-reference-derivatives",
    "world-field-and-speaker-bytes-invariant-under-head-turn",
    "six-known-direction-probes-and-component-energy",
    "measured-kernel-fir-probes-and-finite-history",
    "actual-gain-mp3-and-source-bound-moments",
    "closed-field-capsule-recovery-and-complete-noop",
    "distinct-provider-observed-stopped-before-recovery",
    "unchanged-canonical-stages-wavs-and-ordinary-mp3",
    "closed-failure-evidence-actual-figure-and-attribution",
)
PROBE = {
    "contract": "spatial-field-six-impulse-declaration-v1",
    "sample_rate": 48000,
    "frames": 147456,
    "amplitude": 0.01,
    "events": [
        {"frame": 1024, "acn": [1, 0, 0, 1], "direction": "front"},
        {"frame": 65024, "acn": [1, 1, 0, 0], "direction": "left"},
        {"frame": 65535, "acn": [1, 0, 1, 0], "direction": "up"},
        {"frame": 65536, "acn": [1, 0, 0, -1], "direction": "back"},
        {"frame": 130560, "acn": [1, -1, 0, 0], "direction": "right"},
        {"frame": 131072, "acn": [1, 0, -1, 0], "direction": "down"},
    ],
    "scope": "Explicit ACN plane-wave coefficients, not a direct measured downward HRTF or new canonical synthesis.",
}
