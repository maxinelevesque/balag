"""Bounded static spatial probe scene contract; authored geometry, not hearing."""

from copy import deepcopy
import json
import math
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_geometry import CONVENTION, two_ear_paths

MAX_DOCUMENT = 128 * 1024
MAX_OUTPUT = 131072


def schema():
    def number(lo, hi):
        return {"type": "number", "minimum": lo, "maximum": hi}

    identifier = {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,47}$"}

    def obj(properties, required=None):
        return {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
            "required": list(properties) if required is None else required,
        }

    position = {"type": "array", "items": number(-10000, 10000), "minItems": 3, "maxItems": 3}
    angles = obj({k: number(-360, 360) for k in ("yaw", "pitch", "roll")})
    signal = {
        "oneOf": [
            obj(
                {
                    "kind": {"const": "impulse"},
                    "at_seconds": number(0, 600),
                    "amplitude": number(0.000001, 0.5),
                }
            ),
            obj(
                {
                    "kind": {"const": "sine_burst"},
                    "at_seconds": number(0, 600),
                    "duration_seconds": number(0.05, 30),
                    "frequency_hz": number(40, 12000),
                    "amplitude": number(0.000001, 0.5),
                    "fade_seconds": number(0.001, 0.1),
                }
            ),
        ]
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **obj(
            {
                "schema_version": {"const": 1},
                "id": identifier,
                "coordinate_convention": {"const": CONVENTION},
                "sample_rate": {"enum": [24000, 48000]},
                "duration_seconds": number(0.1, 600),
                "room": obj({"kind": {"const": "free_field"}}),
                "receiver": obj(
                    {
                        "kind": {"const": "analytic_two_ear_v1"},
                        "ear_spacing_m": number(0.1, 0.25),
                        "speed_of_sound_m_s": number(300, 360),
                    }
                ),
                "sources": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 16,
                    "items": obj({"id": identifier, "position_m": position, "signal": signal}),
                },
                "poses": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 64,
                    "items": obj(
                        {"id": identifier, "position_m": position, "orientation_degrees": angles}
                    ),
                },
            }
        ),
    }


def normalize(value):
    # JSON schema number comparisons alone do not reliably reject NaN.
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise BalagError("Spatial scene requires finite JSON values.") from exc
    if len(raw.encode()) > MAX_DOCUMENT:
        raise BalagError("Spatial scene exceeds128KiB.")
    from jsonschema import Draft202012Validator

    errors = list(Draft202012Validator(schema()).iter_errors(value))
    if errors:
        first = errors[0]
        raise BalagError(
            "Spatial scene: " + "/".join(map(str, first.path)) + ": " + first.message[:300]
        )
    value = deepcopy(value)
    rate, duration = value["sample_rate"], value["duration_seconds"]
    if type(rate) is not int or type(value["schema_version"]) is not int:
        raise BalagError("Spatial sample rate and schema version require integers.")
    frames = round(rate * duration)
    if duration * len(value["poses"]) > 600:
        raise BalagError("Spatial pose expansion exceeds600output seconds; split the test plan.")
    for field in ("sources", "poses"):
        ids = [r["id"] for r in value[field]]
        if len(ids) != len(set(ids)):
            raise BalagError("Spatial " + field + " require unique IDs.")
    receiver = value["receiver"]
    for source in value["sources"]:
        sig = source["signal"]
        start = round(sig["at_seconds"] * rate)
        end = start + (round(sig["duration_seconds"] * rate) if sig["kind"] == "sine_burst" else 1)
        if end > frames or start >= frames:
            raise BalagError("Spatial probe exceeds the declared source duration.")
        if sig["kind"] == "sine_burst" and (
            sig["frequency_hz"] > rate * 0.35 or sig["fade_seconds"] * 2 > sig["duration_seconds"]
        ):
            raise BalagError("Spatial burst frequency/fade is outside its declared rate/duration.")
        for pose in value["poses"]:
            paths = two_ear_paths(source["position_m"], pose, receiver)
            if (
                end / rate + max(p["delay_seconds"] for p in paths["ear_paths"].values()) + 1 / rate
                > duration
            ):
                raise BalagError(
                    "Spatial probe arrival exceeds output duration; reserve propagation tail."
                )
    return value


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_OUTPUT:
        raise BalagError("Spatial inspection max-bytes must be1024..131072.")
    if detail not in ("summary", "full"):
        raise BalagError("Spatial inspection detail must be summary or full.")
    value = normalize(
        read_json(Path(scene), MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene
    )
    rows = [
        {
            "pose_id": p["id"],
            "source_id": s["id"],
            **two_ear_paths(s["position_m"], p, value["receiver"]),
        }
        for p in value["poses"]
        for s in value["sources"]
    ]
    frames = round(value["sample_rate"] * value["duration_seconds"])
    result = {
        "contract": "spatial-scene-inspection-v1",
        "scene_id": digest(value),
        "scene": value,
        "frames_per_pose": frames,
        "pose_count": len(value["poses"]),
        "output_seconds": value["duration_seconds"] * len(value["poses"]),
        "ear_pcm_bytes": frames * 8 * len(value["poses"]),
        "source_pose_pairs": len(rows),
        "scope": "Authored/predicted free-field geometry only; no rendered measurement or hearing.",
        "limitations": [
            "Two point ears omit head shadow and pinna; no realistic elevation/front-back claim.",
            "No room reflections, moving filters, absolute SPL or Atmos export in this contract.",
        ],
    }
    if detail == "full":
        result["source_pose_paths"] = rows
    if not math.isfinite(result["output_seconds"]) or len(json.dumps(result).encode()) > max_bytes:
        raise BalagError(
            "Spatial inspection exceeds max-bytes; request a larger bounded report or fewer poses."
        )
    return result
