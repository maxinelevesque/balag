"""Pure sampled output-time trajectories for version3 measured-head scenes."""

from bisect import bisect_right
from copy import deepcopy
import json
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_objects import normalize as static_normalize, paths, schema as static_schema
from .spatial_scene import MAX_DOCUMENT, MAX_OUTPUT

MAX_LOOKUPS = 16384


def schema():
    value = deepcopy(static_schema())
    p = value["properties"]
    p["schema_version"] = {"const": 3}
    p["control_quantum_frames"] = {"enum": [256, 512, 1024]}
    value["required"].append("control_quantum_frames")
    pose = p["poses"]["items"]
    source = p["sources"]["items"]
    for item, fields in ((pose, ("position_m", "orientation_degrees")), (source, ("position_m",))):
        properties = {k: deepcopy(item["properties"][k]) for k in fields}
        properties["frame"] = {"type": "integer", "minimum": 0, "maximum": 1440000}
        item["properties"]["trajectory"] = {
            "type": "array", "minItems": 2, "maxItems": 64,
            "items": {"type": "object", "additionalProperties": False,
                      "properties": properties, "required": list(properties)},
        }
    return value


def control_frames(scene):
    final = round(scene["duration_seconds"] * scene["sample_rate"]) - 1
    result = list(range(0, final + 1, scene["control_quantum_frames"]))
    if result[-1] != final:
        result.append(final)
    return result


def sample(item, frame):
    """Linear unwrapped position/Euler keys; no implicit shortest-path rotation."""
    keys = item.get("trajectory")
    if keys is None:
        return {k: deepcopy(v) for k, v in item.items() if k != "signal"}
    times = [k["frame"] for k in keys]
    left = min(bisect_right(times, frame) - 1, len(keys) - 2)
    if left < 0 or frame > times[-1]:
        raise BalagError("Trajectory sample is outside the authored frame interval.")
    a, b = keys[left:left + 2]
    fraction = (frame - a["frame"]) / (b["frame"] - a["frame"])

    def interpolate(x, y):
        return x + fraction * (y - x)

    result = {"id": item["id"], "position_m": [interpolate(x, y) for x, y in zip(a["position_m"], b["position_m"])]}
    if "orientation_degrees" in a:
        result["orientation_degrees"] = {
            k: interpolate(a["orientation_degrees"][k], b["orientation_degrees"][k])
            for k in ("yaw", "pitch", "roll")
        }
    return result


def normalize(value):
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise BalagError("Spatial trajectories require finite JSON.") from exc
    if len(raw.encode()) > MAX_DOCUMENT:
        raise BalagError("Spatial trajectory document exceeds128KiB.")
    from jsonschema import Draft202012Validator

    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError("Spatial trajectory: " + error.message[:300])
    base = deepcopy(value)
    base["schema_version"] = 2
    base.pop("control_quantum_frames")
    final = round(value["sample_rate"] * value["duration_seconds"]) - 1
    for field in ("poses", "sources"):
        for item in base[field]:
            keys = item.pop("trajectory", None)
            if keys is None:
                continue
            frames = [k["frame"] for k in keys]
            if (any(type(f) is not int for f in frames) or frames[0] != 0 or frames[-1] != final
                    or any(a >= b for a, b in zip(frames, frames[1:]))):
                raise BalagError("Trajectory keys require increasing integer frames from0to the last output frame.")
            for k, v in keys[0].items():
                if k != "frame" and v != item[k]:
                    raise BalagError("First trajectory key must equal the static source/pose.")
    static_normalize(base)
    if type(value["schema_version"]) is not int or type(value["control_quantum_frames"]) is not int:
        raise BalagError("Trajectory version/quantum require integers.")
    controls = control_frames(value)
    lookups = len(controls) * len(value["sources"]) * len(value["poses"])
    if lookups > MAX_LOOKUPS:
        raise BalagError("Spatial trajectories exceed16,384sampled filter lookups.")
    for pose in value["poses"]:
        for source in value["sources"]:
            for frame in controls:
                paths(sample(source, frame), sample(pose, frame))
    return deepcopy(value)


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_OUTPUT:
        raise BalagError("Spatial inspection max-bytes must be1024..131072.")
    if detail not in ("summary", "full"):
        raise BalagError("Spatial inspection detail must be summary or full.")
    value = normalize(read_json(Path(scene), MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene)
    controls = control_frames(value)
    result = {
        "contract": "spatial-trajectory-inspection-v1", "scene_id": digest(value),
        "scene": value, "frames_per_pose": round(value["duration_seconds"] * value["sample_rate"]),
        "pose_count": len(value["poses"]), "controls_per_source_pose": len(controls),
        "total_filter_lookups": len(controls) * len(value["sources"]) * len(value["poses"]),
        "geometry_validation": "Actual control points only; no continuous-distance/coverage proof between them.",
        "scope": "Authored output-time linear unwrapped Euler/position trajectories; no Doppler, propagation, audio or hearing measurements.",
    }
    if detail == "full":
        result["sampled_paths"] = [
            {"source_id": s["id"], "pose_id": p["id"], "frame": f,
             **paths(sample(s, f), sample(p, f))}
            for p in value["poses"] for s in value["sources"] for f in controls
        ]
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Trajectory inspection exceeds max-bytes; use summary or fewer controls.")
    return result
