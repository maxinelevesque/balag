"""Version4 static early-room scenes; source/job contracts stay unchanged."""

from copy import deepcopy
import json
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_objects import normalize as static_normalize, paths, schema as static_schema
from .spatial_room_geometry import WALLS, normalize_room, trace
from .spatial_scene import MAX_DOCUMENT, MAX_OUTPUT

TIMING_POLICY = "direct-referenced-excess-flight-plus-measurement-window-v1"
RIR_SECONDS = .3
PROBE_AMPLITUDE = 1 / 64


def schema():
    value = deepcopy(static_schema())
    p = value["properties"]
    p["schema_version"] = {"const": 4}
    position = {"type": "array", "items": {"type": "number", "minimum": -1000, "maximum": 1000},
                "minItems": 3, "maxItems": 3}
    properties = {"kind": {"const": "shoebox_early_v1"}, "minimum_m": position, "maximum_m": position,
                  "speed_of_sound_m_s": {"type": "number", "minimum": 300, "maximum": 360},
                  "wall_energy_absorption": {"type": "object", "additionalProperties": False,
                      "properties": {w: {"type": "number", "minimum": 0, "maximum": 1} for w in WALLS},
                      "required": list(WALLS)}}
    p["room"] = {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
    p["receiver"]["properties"]["kind"] = {"const": "sofa_hrtf_early_v1"}
    p["receiver"]["properties"]["timing_policy"] = {"const": TIMING_POLICY}
    return value


def planned_paths(scene, source, pose):
    result = []
    for path in trace(source["position_m"], pose["position_m"], scene["room"]):
        row = dict(path)
        row["receiver_direction"] = paths({"position_m": path["image_source_m"]}, pose) if path["active"] else None
        row["receiver_unavailable_reason"] = None if path["active"] else "zero-wall-reflection-coefficient"
        result.append(row)
    return result


def normalize(value):
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise BalagError("Early-room scene requires finite JSON.") from exc
    if len(raw.encode()) > MAX_DOCUMENT:
        raise BalagError("Early-room scene exceeds128KiB.")
    from jsonschema import Draft202012Validator

    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError("Early-room scene: " + error.message[:300])
    if type(value["schema_version"]) is not int:
        raise BalagError("Early-room scene version must be an integer.")
    base = deepcopy(value)
    base.update(schema_version=2, room={"kind": "free_field"})
    base["receiver"].update(kind="sofa_hrtf_v1", timing_policy="preserve-measurement-window-no-added-flight-time-v1")
    static_normalize(base)
    normalize_room(value["room"])
    if len(value["sources"]) * len(value["poses"]) > 128:
        raise BalagError("Early-room scene exceeds128source/pose responses; split the plan.")
    for source in value["sources"]:
        for pose in value["poses"]:
            planned_paths(value, source, pose)
    return deepcopy(value)


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_OUTPUT:
        raise BalagError("Spatial inspection max-bytes must be1024..131072.")
    if detail not in ("summary", "full"):
        raise BalagError("Spatial inspection detail must be summary or full.")
    value = normalize(read_json(Path(scene), MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene)
    rows = [{"source_id": s["id"], "pose_id": p["id"], "paths": planned_paths(value, s, p)}
            for p in value["poses"] for s in value["sources"]]
    result = {"contract": "spatial-early-room-inspection-v1", "scene_id": digest(value), "scene": value,
              "response_count": len(rows), "maximum_path_count": len(rows) * 7,
              "response_frames": round(RIR_SECONDS * value["sample_rate"]), "probe_amplitude": PROBE_AMPLITUDE,
              "scope": "Declared finite first-order image paths, not acoustic/ear measurements or a late diffuse field."}
    if detail == "full":
        result["responses"] = rows
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Room inspection exceeds max-bytes; use summary or a smaller plan.")
    return result
