"""Scene7: complete processed outputs, on the original project clock.

This opt-in scene is separate from legacy audition-job scenes. Actual source
ownership and available filter history are checked by its field-plan adapter.
"""

from copy import deepcopy
import json
from pathlib import Path
import re

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_projection_scene import (
    _normalize, schema as projection_schema, emitter_count, emitters, mapping,
)
from .spatial_scene import MAX_DOCUMENT, MAX_OUTPUT
from .spatial_trajectory import control_frames

CLOCK = "original-project-frames-v1"
MEMBER = r"^(track|bus):[a-z][a-z0-9_-]{0,47}$"


def schema():
    value = projection_schema()
    p = value["properties"]
    p["schema_version"] = {"const": 7}
    p["clock"] = {"const": CLOCK}
    value["required"].append("clock")
    p["sources"]["items"]["properties"]["signal"] = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "kind": {"const": "processed_outputs"},
            "source_id": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "members": {"type": "array", "minItems": 1, "maxItems": 64,
                        "uniqueItems": True, "items": {"type": "string", "pattern": MEMBER}},
        }, "required": ["kind", "source_id", "members"],
    }
    return value


def _ownership(value):
    members = [member for source in value["sources"] for member in source["signal"]["members"]]
    if len(members) != len(set(members)):
        raise BalagError("Processed outputs require unique logical ownership, including each whole shared return.")


def normalize(value):
    return _normalize(value, schema(), _ownership)


def output_names(source):
    signal = source.get("signal", {})
    members = signal.get("members")
    if (signal.get("kind") != "processed_outputs" or not isinstance(members, list)
            or not members or any(not isinstance(m, str) or re.fullmatch(MEMBER, m) is None for m in members)):
        raise BalagError("Processed source names require typed track/bus members; file paths and master mixes refuse.")
    return [("stem-" if m.startswith("track:") else "bus-") + m.split(":", 1)[1] + ".wav" for m in members]


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_OUTPUT or detail not in ("summary", "full"):
        raise BalagError("Processed scene inspection requires bounded summary/full output.")
    value = normalize(read_json(Path(scene), MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene)
    controls = control_frames(value)
    result = {"contract": "spatial-processed-scene-inspection-v1", "scene_id": digest(value), "scene": value,
              "clock": CLOCK, "project_frames": round(value["duration_seconds"] * 48000),
              "logical_sources": len(value["sources"]), "declared_physical_emitters": emitter_count(value),
              "propagation_paths": sum(len(emitters(s)) for s in value["sources"]),
              "total_filter_lookups": len(controls) * emitter_count(value) * len(value["poses"]),
              "scope": "Sampled geometry and unique typed ownership only; actual partition, source-window history, spatial mastering and audio require separate verification."}
    if detail == "full":
        result["emitter_mappings"] = {s["id"]: deepcopy(mapping(s)) for s in value["sources"]}
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Processed scene inspection exceeds max-bytes.")
    return result
