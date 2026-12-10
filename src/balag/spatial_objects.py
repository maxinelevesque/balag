"""Pure version2 static job-object scenes for the measured-head renderer.

Version1 diagnostic probes retain their accepted contract and implementation.
"""

from copy import deepcopy
import json
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_geometry import relative
from .spatial_scene import MAX_DOCUMENT, MAX_OUTPUT, schema as probe_schema
from .spatial_sofa import descriptor, validate_direction

CHANNEL_POLICY = "identical-stereo-first-channel-v1"
TIMING_POLICY = "preserve-measurement-window-no-added-flight-time-v1"
DISTANCE_POLICY = "one-metre-inverse-distance-gain-far-field-filter-v1"


def schema():
    value = deepcopy(probe_schema())
    p = value["properties"]
    p["schema_version"] = {"const": 2}
    p["sample_rate"] = {"const": 48000}
    p["duration_seconds"]["maximum"] = 30
    p["receiver"] = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "kind": {"const": "sofa_hrtf_v1"},
            "dataset_sha256": {"const": descriptor()["sha256"]},
            "timing_policy": {"const": TIMING_POLICY},
            "distance_policy": {"const": DISTANCE_POLICY},
        },
        "required": ["kind", "dataset_sha256", "timing_policy", "distance_policy"],
    }
    signal = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "kind": {"const": "job_tracks"},
            "source_id": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "tracks": {
                "type": "array", "minItems": 1, "maxItems": 32, "uniqueItems": True,
                "items": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,47}$"},
            },
            "channel_policy": {"const": CHANNEL_POLICY},
        },
        "required": ["kind", "source_id", "tracks", "channel_policy"],
    }
    p["sources"]["items"]["properties"]["signal"] = signal
    return value


def paths(source, pose):
    # Exact full-turn aliases must select the same measured coefficients/PCM.
    angles = {k: 0 if abs(a) == 360 else a for k, a in pose["orientation_degrees"].items()}
    row = relative(source["position_m"], pose["position_m"], angles)
    if row["distance_m"] < 1.5:
        raise BalagError("Initial measured-head objects require at least1.5meters distance.")
    direction = [x / row["distance_m"] for x in row["head_vector_m"]]
    validate_direction(direction, -40, 90)
    return row | {
        "head_direction_unit": direction, "distance_gain": 1 / row["distance_m"],
        "physical_flight_time_seconds": None,
        "flight_time_unavailable_reason": "uncalibrated-measurement-window-origin",
    }


def normalize(value):
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise BalagError("Spatial objects require finite JSON values.") from exc
    if len(raw.encode()) > MAX_DOCUMENT:
        raise BalagError("Spatial objects exceed128KiB.")
    from jsonschema import Draft202012Validator

    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError("Spatial objects: " + error.message[:300])
    if type(value["schema_version"]) is not int or type(value["sample_rate"]) is not int:
        raise BalagError("Spatial version/rate must be integers.")
    if len(value["poses"]) * value["duration_seconds"] > 600:
        raise BalagError("Spatial pose expansion exceeds600seconds.")
    for key in ("sources", "poses"):
        ids = [x["id"] for x in value[key]]
        if len(ids) != len(set(ids)):
            raise BalagError("Spatial object/pose IDs must be unique.")
    tracks = [t for s in value["sources"] for t in s["signal"]["tracks"]]
    if len(tracks) != len(set(tracks)):
        raise BalagError("Each job track belongs to exactly one spatial object.")
    if len({s["signal"]["source_id"] for s in value["sources"]}) != 1:
        raise BalagError("Initial object scenes bind one canonical job source.")
    for source in value["sources"]:
        for pose in value["poses"]:
            paths(source, pose)
    return deepcopy(value)


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_OUTPUT:
        raise BalagError("Spatial inspection max-bytes must be1024..131072.")
    if detail not in ("summary", "full"):
        raise BalagError("Spatial inspection detail must be summary or full.")
    value = normalize(read_json(Path(scene), MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene)
    result = {
        "contract": "spatial-object-inspection-v1", "scene_id": digest(value),
        "scene": value, "frames_per_pose": round(value["duration_seconds"] * value["sample_rate"]),
        "pose_count": len(value["poses"]),
        "scope": "Declared job source bindings and geometry; no resolved audio/filter or hearing measurements.",
    }
    if detail == "full":
        result["paths"] = [
            {"source_id": s["id"], "pose_id": p["id"], **paths(s, p)}
            for p in value["poses"] for s in value["sources"]
        ]
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Spatial inspection exceeds max-bytes; use summary or a smaller scene.")
    return result
