"""Portable Web Audio performance data. No audio engine or browser required."""

import json
import tempfile
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path

from . import assets, context
from .errors import BalagError
from .expression9 import amplitude_envelope
from .job_assets import consumed_ids
from .motifs import rational
from .schemas import validate
from .web_schema import VERSION, FAMILIES


def _sections(project):
    path = project.root / "context.json"
    if path.exists() or path.is_symlink():
        data = context._json(context._read(path, context.MAX_CONTEXT_BYTES))
        sections = context.validate_annotations(data, project)["sections"]
        if "sections" in data:
            return sections
    metadata, _ = context._legacy_metadata(project.root)
    rows = metadata.get("form", metadata.get("sections", []))
    if not isinstance(rows, list) or len(rows) > 256:
        raise BalagError("Expected up to 256 composition sections.")
    sections = []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or "bars" not in row:
            raise BalagError("Composition sections must include inclusive bar ranges.")
        sections.append(
            {
                "id": row.get("id", f"section-{i}"),
                "name": row.get("name", f"Section {i}"),
                "bars": row["bars"],
                **({"intent": row["intent"]} if "intent" in row else {}),
            }
        )
    return context.validate_annotations({"version": 1, "sections": sections}, project)["sections"]


def _time(project):
    config = project.config
    clock = project.musical_time
    bars = [[bar * config["beats_per_bar"], 1] for bar in range(config["bars"] + 1)]
    knots = (
        [context._pair(rational(p["at_q"])) for p in config["tempo_map"]]
        if "tempo_map" in config
        else [bars[0], bars[-1]]
    )
    return {
        "interpolation": "linear_seconds_per_quarter",
        "bar_start_q": bars,
        "knots": [
            {"at_q": at, "seconds_per_quarter": rate, "seconds": seconds}
            for at, rate, seconds in zip(knots, clock.spq, clock.seconds, strict=True)
        ],
    }


def _events(project, events):
    # Old scores expose float beat offsets. Recover exact fractions from notation,
    # keyed by address because simultaneous hits can sort differently.
    legacy = {}
    if project.config["schema_version"] < 15:
        legacy = {
            r["source_ref"]: (r["offset_qn"], r["duration_qn"])
            for r in context.iter_event_rows(project)
        }
    for event in events:
        if "performed_at_q" in event:
            at, duration = event["score_at_q"], event["score_gate_q"]
            offset = Fraction(*event["performed_at_q"]) - Fraction(*at)
            gate = event["performed_gate_q"]
        else:
            at, duration = legacy[event["id"]]
            offset, gate = Fraction(0), duration
        event.update(
            at_q=at,
            duration_q=duration,
            timing_offset_q=context._pair(offset),
            gate=gate,
            frequency_hz=event["frequency"],
            touch=event.get("touch", 1),
        )
    return events


def _tracks(project):
    plans = project.performed() if project.config["schema_version"] >= 15 else {}
    for track in project.tracks:
        row = {k: v for k, v in track.items() if k not in ("regions", "notes", "phrases")}
        row.setdefault("gain_db", -12)
        row.setdefault("pan", 0)
        plan = plans.get(track["id"])
        if plan is not None:
            if hasattr(plan, "connected"):
                row["voices"] = [asdict(v) for v in plan.connected.voices]
            else:
                row["voices"] = [{"attack": asdict(a)} for a in plan.attacks]
            if "multisample" in project.instruments[track["instrument"]]:
                from .sampler16 import _selection

                selection, _ = _selection(project, track, plan)
                row["sample_attacks"] = selection["attacks"]
        yield row


def _assets(project, score_only):
    records = {}
    for name in sorted(consumed_ids(project)):
        if score_only:
            records[name] = {"status": "unbound"}
            continue
        record = assets.load_asset(project.root, name)
        if record["kind"] != "sample":
            raise BalagError(f"Web asset {name} must be a promoted sample.")
        sha = record["sha256"]
        records[name] = {"status": "bound", "sha256": sha, "url": f"assets/{sha}"}
    return records


def _publish_assets(project, records, directory):
    from .authoring import _publish_new
    from .jobs import _hash_file

    directory = Path(directory)
    if directory.name != "assets":
        raise BalagError("Choose a new directory named assets beside the web bundle.")
    with tempfile.TemporaryDirectory(dir=directory.parent) as temporary:
        stage = Path(temporary)
        for name, item in records.items():
            target = stage / item["sha256"]
            if target.exists():
                continue
            record = assets.load_asset(project.root, name)
            with target.open("xb") as output:
                actual = _hash_file(project.root / record["path"], copy_to=output)
            if record["kind"] != "sample" or actual["sha256"] != item["sha256"]:
                raise BalagError("Sample changed during web export.")
        _publish_new(stage, directory)


def _resolve_envelope(control, patch):
    if isinstance(control.get("envelope"), str):
        return {**control, "envelope": patch["envelopes"][control["envelope"]]}
    return control


def export_web(project, *, score_only=False, asset_dir=None):
    if score_only and asset_dir is not None:
        raise BalagError("--score-only cannot publish assets.")
    score = project.score()
    config = project.config
    instruments = {}
    for name, patch in sorted(project.instruments.items()):
        family = next((family for key, family in FAMILIES.items() if key in patch), "graph")
        instruments[name] = {"family": family, **patch, "envelope": amplitude_envelope(patch)}
        if "modulators" in patch:
            instruments[name]["modulators"] = {
                key: _resolve_envelope(mod, patch) for key, mod in patch["modulators"].items()
            }
        if "operators" in patch:
            from .operators10 import routing

            instruments[name]["routing"] = routing(patch)
            instruments[name]["operators"] = [
                _resolve_envelope(op, patch) for op in patch["operators"]
            ]
    bundle = {
        "format": "balag-web-bundle",
        "bundle_version": VERSION,
        "schema_version": config["schema_version"],
        "content_hash": score["project_hash"],
        "project": {
            k: v
            for k, v in config.items()
            if k not in ("schema_version", "tempo_map", "buses", "master_effects")
        },
        "time": _time(project),
        "instruments": instruments,
        "tracks": list(_tracks(project)),
        "buses": config.get("buses", []),
        "master_effects": config.get("master_effects", []),
        "events": _events(project, score["events"]),
        "sections": _sections(project),
        "assets": _assets(project, score_only),
    }
    # Normalize dataclass tuples to JSON arrays before Draft 2020-12 validation.
    result = json.loads(json.dumps(bundle, allow_nan=False))
    validate(result, "web-bundle")
    if asset_dir is not None:
        _publish_assets(project, result["assets"], asset_dir)
    return result
