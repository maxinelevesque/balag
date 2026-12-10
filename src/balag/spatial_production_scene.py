"""Pure private scene5 and globally anchored production receiver work intervals."""

from bisect import bisect_right
from copy import deepcopy
import json
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_objects import paths
from .spatial_scene import MAX_DOCUMENT, MAX_OUTPUT
from .spatial_trajectory import schema as trajectory_schema, sample, control_frames

MAX_LOOKUPS = 65536
CHECKPOINT_FRAMES = 96000


def schema():
    value = trajectory_schema()
    properties = value["properties"]
    properties["schema_version"] = {"const": 5}
    properties["duration_seconds"]["maximum"] = 600
    properties["poses"]["maxItems"] = 20
    for field in ("sources", "poses"):
        properties[field]["items"]["properties"]["trajectory"]["items"]["properties"]["frame"]["maximum"] = 28799999
    return value


def normalize(value):
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise BalagError("Production scene requires finite JSON.") from exc
    if len(raw.encode()) > MAX_DOCUMENT:
        raise BalagError("Production scene exceeds128KiB.")
    from jsonschema import Draft202012Validator

    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError("Spatial production scene: " + error.message[:300])
    if (type(value["schema_version"]) is not int or type(value["sample_rate"]) is not int
            or type(value["control_quantum_frames"]) is not int):
        raise BalagError("Production scene version/rate/quantum require integers.")
    if value["duration_seconds"] * len(value["poses"]) > 600:
        raise BalagError("Production pose expansion exceeds600seconds.")
    final = round(value["duration_seconds"] * value["sample_rate"]) - 1
    count = final // value["control_quantum_frames"] + 1 + bool(final % value["control_quantum_frames"])
    if count * len(value["sources"]) * len(value["poses"]) > MAX_LOOKUPS:
        raise BalagError("Production scene exceeds65,536sampled receiver lookups.")
    for field in ("sources", "poses"):
        if len({item["id"] for item in value[field]}) != len(value[field]):
            raise BalagError("Production source/pose IDs must be unique.")
        for item in value[field]:
            keys = item.get("trajectory")
            if keys is None:
                continue
            frames = [key["frame"] for key in keys]
            if (any(type(f) is not int for f in frames) or frames[0] != 0 or frames[-1] != final
                    or any(a >= b for a, b in zip(frames, frames[1:]))):
                raise BalagError("Production trajectory keys must increase from0to the last canonical frame.")
            if any(v != item[k] for k, v in keys[0].items() if k != "frame"):
                raise BalagError("First production trajectory key differs from its static source/pose.")
    tracks = [t for source in value["sources"] for t in source["signal"]["tracks"]]
    if len(set(tracks)) != len(tracks) or len({s["signal"]["source_id"] for s in value["sources"]}) != 1:
        raise BalagError("Production objects must partition tracks from one immutable source.")
    for pose in value["poses"]:
        for source in value["sources"]:
            for frame in control_frames(value):
                paths(sample(source, frame), sample(pose, frame))
    return deepcopy(value)


def _interval(scene, first_frame, last_frame):
    frames = round(scene["duration_seconds"] * scene["sample_rate"])
    last_frame = frames if last_frame is None else last_frame
    if (type(first_frame) is not int or type(last_frame) is not int
            or not 0 <= first_frame < last_frame <= frames):
        raise BalagError("Production output requires a nonempty canonical frame interval.")
    return frames, last_frame


def control_intervals(scene, *, first_frame=0, last_frame=None):
    """Full global work/history spans, plus the requested slice of each span."""
    _, last_frame = _interval(scene, first_frame, last_frame)
    controls = control_frames(scene)
    first = min(bisect_right(controls, first_frame) - 1, len(controls) - 2)
    result = []
    for index in range(first, len(controls) - 1):
        start, next_frame = controls[index:index + 2]
        end = next_frame + (index == len(controls) - 2)
        if start >= last_frame:
            break
        result.append({"control_index": index, "control_frames": [start, next_frame],
                       "work_frames": [start, end],
                       "output_frames": [max(start, first_frame), min(end, last_frame)]})
    return result


def checkpoint_intervals(scene, *, first_frame=0, last_frame=None):
    frames, last_frame = _interval(scene, first_frame, last_frame)
    return [{"checkpoint_frames": [start, min(start + CHECKPOINT_FRAMES, frames)],
             "output_frames": [max(start, first_frame), min(start + CHECKPOINT_FRAMES, last_frame)]}
            for start in range(first_frame // CHECKPOINT_FRAMES * CHECKPOINT_FRAMES, last_frame, CHECKPOINT_FRAMES)]


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_OUTPUT:
        raise BalagError("Production scene inspection max-bytes must be1024..131072.")
    if detail not in ("summary", "full"):
        raise BalagError("Production scene inspection detail must be summary or full.")
    value = normalize(read_json(Path(scene), MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene)
    controls = control_frames(value)
    result = {"contract": "spatial-production-scene-inspection-v1", "scene_id": digest(value),
              "frames_per_pose": round(value["duration_seconds"] * value["sample_rate"]),
              "pose_count": len(value["poses"]), "controls_per_source_pose": len(controls),
              "total_filter_lookups": len(controls) * len(value["sources"]) * len(value["poses"]),
              "checkpoint_frames": CHECKPOINT_FRAMES, "checkpoints_per_pose": len(checkpoint_intervals(value)),
              "scene": value, "geometry_validation": "Actual global control samples; not continuous coverage.",
              "scope": "Private production scene/work planning only; renderer and complete-return eligibility are separate."}
    if detail == "full":
        result["checkpoint_intervals"] = checkpoint_intervals(value)
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Production scene inspection exceeds max-bytes.")
    return result
