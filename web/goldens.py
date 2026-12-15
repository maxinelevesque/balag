"""Regenerate the public example bundles in a clean checkout with PYTHONPATH=src."""

import json
from pathlib import Path

from balag.project import load
from balag.web_bundle import export_web

root = Path(__file__).resolve().parents[1]
for path in sorted((root / "examples").rglob("balag.toml")):
    name = path.parent.relative_to(root / "examples")
    bundle = export_web(load(path.parent), score_only=True)
    target = root / "web/golden" / name.with_suffix(".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(bundle, sort_keys=True, separators=(",", ":")) + "\n")

# Exercise closely spaced knots, extreme slopes, exact boundaries and held tails.
project = load(root / "examples/performance-source15")
project.config.update(
    tempo=30,
    tempo_map=[{"at_q": [i * 16, 31], "bpm": 30 if i % 2 == 0 else 300} for i in range(32)],
)
clock = project.musical_time
vectors = {
    "time": export_web(project)["time"],
    "probes": [[[i * 8, 31], clock.seconds_at(i * 8 / 31)] for i in range(67)],
}
(root / "web/clock-vectors.json").write_text(json.dumps(vectors, sort_keys=True) + "\n")
