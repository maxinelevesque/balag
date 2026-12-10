"""Pure scene6: complete canonical outputs, explicit stereo geometry and work."""

from copy import deepcopy
import json
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_geometry import matrix
from .spatial_objects import paths
from .spatial_production_scene import schema as production_schema, MAX_LOOKUPS, CHECKPOINT_FRAMES, checkpoint_intervals
from .spatial_scene import MAX_DOCUMENT, MAX_OUTPUT
from .spatial_trajectory import control_frames, sample

POLICY = "canonical-output-projections-v1"
POINT = "identical_stereo_point_v1"
PAIR = "stereo_pair_half_gain_v1"


def schema():
    value = production_schema()
    p = value["properties"]
    p["schema_version"] = {"const": 6}
    source = p["sources"]["items"]
    angles = deepcopy(p["poses"]["items"]["properties"]["orientation_degrees"])
    source["properties"]["orientation_degrees"] = angles
    source["required"].append("orientation_degrees")
    trajectory = source["properties"]["trajectory"]["items"]
    trajectory["properties"]["orientation_degrees"] = deepcopy(angles)
    trajectory["required"].append("orientation_degrees")
    source["properties"]["projection"] = {
        "oneOf": [{"type": "object", "additionalProperties": False,
                   "properties": {"kind": {"const": POINT}}, "required": ["kind"]},
                  {"type": "object", "additionalProperties": False,
                   "properties": {"kind": {"const": PAIR}, "width_m": {"type": "number", "minimum": 0, "maximum": 4}},
                   "required": ["kind", "width_m"]}]}
    source["required"].append("projection")
    old = source["properties"]["signal"]["properties"]
    shared = {"kind": {"enum": ["job_tracks", "job_mix"]}, "source_id": deepcopy(old["source_id"]),
              "tracks": deepcopy(old["tracks"])}
    source["properties"]["signal"] = {"type": "object", "additionalProperties": False,
        "properties": shared, "required": ["kind", "source_id"],
        "oneOf": [{"properties": {"kind": {"const": "job_tracks"}}, "required": ["tracks"]},
                  {"properties": {"kind": {"const": "job_mix"}}, "not": {"required": ["tracks"]}}]}
    return value


def is_mix(scene):
    return any(s["signal"]["kind"] == "job_mix" for s in scene["sources"])


def emitter_count(scene):
    return sum(1 if s["projection"]["kind"] == POINT else 2 for s in scene["sources"])


def emitters(source):
    """Internal linear channels; coincident pairs share one exact propagation."""
    if source["projection"]["kind"] == POINT:
        rows = (("point", [1, 0], 0),)
    elif source["projection"]["width_m"] == 0:
        rows = (("coincident", [.5, .5], 0),)
    else:
        half = source["projection"]["width_m"] / 2
        rows = (("left", [.5, 0], half), ("right", [0, .5], -half))
    return [{"id": source["id"] + "-" + leg, "logical_source": source,
             "matrix": weights, "local_offset_m": [0, offset, 0]} for leg, weights, offset in rows]


def emitter_at(emitter, frame):
    value = sample(emitter["logical_source"], frame)
    if emitter["local_offset_m"] == [0, 0, 0]:
        return {"id": emitter["id"], "position_m": value["position_m"]}
    angles = {k: 0 if abs(v) == 360 else v for k, v in value["orientation_degrees"].items()}
    rotation = matrix(angles)
    offset = emitter["local_offset_m"]
    position = [value["position_m"][i] + sum(rotation[i][j] * offset[j] for j in range(3)) for i in range(3)]
    return {"id": emitter["id"], "position_m": position}


def _normalize(value, definition, ownership):
    """Shared bounded geometry, with explicit versioned signal ownership."""
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise BalagError("Projection scene requires finite JSON.") from exc
    if len(raw.encode()) > MAX_DOCUMENT:
        raise BalagError("Projection scene exceeds128KiB.")
    from jsonschema import Draft202012Validator
    error = next(Draft202012Validator(definition).iter_errors(value), None)
    if error:
        raise BalagError("Spatial projection scene: " + error.message[:300])
    if any(type(value[k]) is not int for k in ("schema_version", "sample_rate", "control_quantum_frames")):
        raise BalagError("Projection scene version/rate/quantum require integers.")
    if value["duration_seconds"] * len(value["poses"]) > 600:
        raise BalagError("Projection pose expansion exceeds600seconds.")
    count = emitter_count(value)
    if count > 16:
        raise BalagError("Projection expansion exceeds16physical emitters.")
    final = round(value["duration_seconds"] * 48000) - 1
    lookups = (final // value["control_quantum_frames"] + 1 + bool(final % value["control_quantum_frames"])) * count * len(value["poses"])
    if lookups > MAX_LOOKUPS:
        raise BalagError("Projection expansion exceeds65,536sampled receiver lookups.")
    for field in ("sources", "poses"):
        if len({item["id"] for item in value[field]}) != len(value[field]):
            raise BalagError("Projection source/pose IDs must be unique.")
        for item in value[field]:
            keys = item.get("trajectory")
            if keys is not None:
                times = [key["frame"] for key in keys]
                if (any(type(t) is not int for t in times) or times[0] != 0 or times[-1] != final
                        or any(a >= b for a, b in zip(times, times[1:]))
                        or any(v != item[k] for k, v in keys[0].items() if k != "frame")):
                    raise BalagError("Projection trajectory must increase from its static first key to the final frame.")
    if len({s["signal"]["source_id"] for s in value["sources"]}) != 1:
        raise BalagError("Projection scene binds one immutable canonical source.")
    ownership(value)
    controls = control_frames(value)
    for pose in value["poses"]:
        for source in value["sources"]:
            for emitter in emitters(source):
                for frame in controls:
                    paths(emitter_at(emitter, frame), sample(pose, frame))
    return deepcopy(value)


def _ownership(value):
    if is_mix(value):
        if len(value["sources"]) != 1:
            raise BalagError("A whole-mix projection must be the only logical source.")
    else:
        tracks = [t for s in value["sources"] for t in s["signal"]["tracks"]]
        if len(tracks) != len(set(tracks)):
            raise BalagError("Projection track outputs must have unique logical ownership.")


def normalize(value):
    return _normalize(value, schema(), _ownership)


def output_names(source):
    return ["mix.wav"] if source["signal"]["kind"] == "job_mix" else ["stem-" + t + ".wav" for t in source["signal"]["tracks"]]


def output_inventory(scene, files):
    names = {n for s in scene["sources"] for n in output_names(s)}
    if not names <= files.keys():
        raise BalagError("Canonical render is missing a declared projection output.")
    return {n: deepcopy(files[n]) for n in sorted(names)}


def mapping(source):
    return [{k: deepcopy(v) for k, v in row.items() if k != "logical_source"} for row in emitters(source)]


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_OUTPUT or detail not in ("summary", "full"):
        raise BalagError("Projection inspection requires bounded summary/full output.")
    value = normalize(read_json(Path(scene), MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene)
    controls = control_frames(value)
    result = {"contract": "spatial-projection-scene-inspection-v1", "scene_id": digest(value), "scene": value,
        "frames_per_pose": round(value["duration_seconds"] * 48000), "logical_sources": len(value["sources"]),
        "declared_physical_emitters": emitter_count(value), "propagation_paths": sum(len(emitters(s)) for s in value["sources"]),
        "total_filter_lookups": len(controls) * emitter_count(value) * len(value["poses"]),
        "checkpoint_frames": CHECKPOINT_FRAMES, "checkpoints_per_pose": len(checkpoint_intervals(value)),
        "geometry_validation": "Actual global control samples for each physical leg; not continuous coverage.",
        "scope": "Declared canonical-output ownership/projection/geometry and bounded work, without audio or hearing measurements."}
    if detail == "full":
        result["emitter_mappings"] = {s["id"]: mapping(s) for s in value["sources"]}
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Projection inspection exceeds max-bytes.")
    return result
