"""Pure bounded sequences of original-clock profile3 field exports; no DSP."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field import MAX_DOCUMENT, default_profile, normalize as normalize_static
from . import spatial_field_stream as stream

MAX_CHUNKS = 128
MAX_BYTES = 512 * 1024**2
MAX_PLAN_BYTES = 4 * 1024**2
CHECKPOINT_FRAMES = (96000, 192000, 384000)
POLICY = {
    "clock": "canonical-source-frame-zero-v1",
    "checkpoints": "zero-anchored-integer-interval-intersections-v1",
    "history": "independent-complete-global-control-and-speaker-FIR-context-v1",
    "auditions": "continuous-encode-of-saved-gain-PCM-never-lossy-chunk-join-v1",
    "legacy": "preserve-complete-chunk-implementation-and-receipt-v1",
}


def schema():
    value = stream.chunk_schema()
    value["properties"]["schema_version"] = {"const": 1}
    value["properties"]["checkpoint_frames"] = {"type": "integer", "enum": list(CHECKPOINT_FRAMES)}
    value["required"].append("checkpoint_frames")
    return value


def profile(first_frame, last_frame, pose_id="forward", *, checkpoint_frames=384000):
    return normalize(
        {
            **default_profile(pose_id),
            "id": "first-order-field-sequence",
            "output_frames": [first_frame, last_frame],
            "checkpoint_frames": checkpoint_frames,
        }
    )


def normalize(value):
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        raise BalagError("Field sequences require finite JSON.") from error
    if (
        len(raw.encode()) > MAX_DOCUMENT
        or not isinstance(value, dict)
        or set(value) != set(default_profile()) | {"output_frames", "checkpoint_frames"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or type(value["checkpoint_frames"]) is not int
        or value["checkpoint_frames"] not in CHECKPOINT_FRAMES
    ):
        raise BalagError(
            "Field sequences require version1 and explicit96000/192000/384000frame checkpoints."
        )
    frames = value["output_frames"]
    if (
        not isinstance(frames, list)
        or len(frames) != 2
        or any(type(f) is not int for f in frames)
        or not 0 <= frames[0] < frames[1] <= stream.MAX_LONG_SOURCE_FRAMES
    ):
        raise BalagError(
            "Field sequence requires a nonempty bounded original integer-frame interval."
        )
    normalize_static(
        {k: v for k, v in value.items() if k not in ("output_frames", "checkpoint_frames")}
    )
    return deepcopy(value)


def intervals(value):
    value = normalize(value)
    first, last = value["output_frames"]
    quantum = value["checkpoint_frames"]
    start, end = first // quantum, (last - 1) // quantum
    if end - start + 1 > MAX_CHUNKS:
        raise BalagError(
            "Field sequence exceeds128checkpoints; choose a larger explicit checkpoint."
        )
    return [[max(first, i * quantum), min(last, (i + 1) * quantum)] for i in range(start, end + 1)]


def chunk_profile(value, span):
    value = normalize(value)
    return stream.normalize(
        {
            k: (
                3
                if k == "schema_version"
                else deepcopy(span)
                if k == "output_frames"
                else deepcopy(v)
            )
            for k, v in value.items()
            if k != "checkpoint_frames"
        }
    )


def work_plan(scene, value, source_frames):
    """Estimate the complete aggregate before starting even one audio chunk."""
    value = normalize(value)
    if scene.get("schema_version") not in (5, 6):
        raise BalagError("Long-form field sequences require explicit production scenes5/6.")
    spans = intervals(value)
    first, last = value["output_frames"]
    if type(source_frames) is not int or not last <= source_frames <= stream.MAX_LONG_SOURCE_FRAMES:
        raise BalagError("Field sequence exceeds its bounded canonical source clock.")
    # Cheap necessary bound before evaluating any sampled filter geometry.
    if (last - first) * 4 * (12 + len(value["speakers"])) > MAX_BYTES:
        raise BalagError("Field sequence PCM alone exceeds its512MiBaggregate bound.")
    chunks = []
    maximum = 4 * 1024**2 + 2 * ((last - first) // 48000 + 1) * 24000
    for index, span in enumerate(spans):
        selected = chunk_profile(value, span)
        work = stream.work_plan(scene, selected, source_frames)
        maximum += work["budget"]["maximum_derivative_bytes"]
        if maximum > MAX_BYTES:
            raise BalagError(
                "Field sequence chunks and continuous auditions exceed512MiB; choose a smaller range/layout."
            )
        chunks.append(
            {
                "index": index,
                "key": f"frames-{span[0]:08d}-{span[1]:08d}",
                "output_frames": span,
                "profile": selected,
                "work": work,
            }
        )
    result = {
        "contract": "spatial-field-sequence-work-v1",
        "profile_id": digest(value),
        "source_frames": source_frames,
        "output_frames": [first, last],
        "frames": last - first,
        "chunks": chunks,
        "policy": deepcopy(POLICY),
        "budget": {
            "maximum_derivative_bytes": maximum,
            "maximum_bytes": MAX_BYTES,
            "maximum_chunks": MAX_CHUNKS,
        },
        "scope": "Complete bounded geometry/work only; no long-form rendered audio or production/device acceptance.",
    }
    return {**result, "id": digest(result)}


def implementation():
    value = {
        "contract": "spatial-field-sequence-plan-implementation-v1",
        "files_sha256": {
            "spatial_field_sequence.py": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        },
        "stream_planner_id": stream.implementation()["id"],
    }
    return {**value, "id": digest(value)}


def validate_plan(value):
    """Rebuild the bounded geometry offline; preserve the recorded implementation."""
    try:
        if (
            not isinstance(value, dict)
            or set(value)
            != {
                "contract",
                "profile",
                "source",
                "stream_plan_implementation",
                "work",
                "implementation",
                "scope",
                "id",
            }
            or value["contract"] != "spatial-field-sequence-plan-v1"
            or value["id"] != digest({k: v for k, v in value.items() if k != "id"})
        ):
            raise BalagError("Invalid sealed field sequence plan.")
        selected = normalize(value["profile"])
        source = value["source"]
        if (
            set(source)
            != {
                "contract",
                "job_id",
                "source_id",
                "source_render_receipt_id",
                "scene_id",
                "scene",
                "source_files",
                "field_frame",
                "encoding",
                "decoder",
                "hrtf_inputs",
                "audition_gain_db",
                "scope",
            }
            or source["contract"] != "spatial-field-stream-plan-v1"
            or any(
                not isinstance(source[k], str) or not re.fullmatch("[a-f0-9]{64}", source[k])
                for k in ("job_id", "source_id", "source_render_receipt_id", "scene_id")
            )
            or work_plan(source["scene"], selected, value["work"]["source_frames"]) != value["work"]
        ):
            raise BalagError("Field sequence source/work binding differs.")
        from .spatial_field_math import decoder

        if source["encoding"] != selected["encoding"] or source["decoder"] != decoder(
            selected["speakers"]
        ):
            raise BalagError("Field sequence declared encoding/decoder differs.")
        if source["field_frame"] != "world-axes-at-authored-output-time-listener-origin" or source[
            "audition_gain_db"
        ] != {"stereo_diagnostic": 0, "binaural": 24}:
            raise BalagError("Field sequence frame or reference-gain policy differs.")
        for key, contract in (
            ("implementation", "spatial-field-sequence-plan-implementation-v1"),
            ("stream_plan_implementation", "spatial-field-stream-plan-implementation-v1"),
        ):
            engine = value[key]
            if (
                engine["contract"] != contract
                or engine["id"] != digest({k: v for k, v in engine.items() if k != "id"})
                or not isinstance(engine["files_sha256"], dict)
                or not engine["files_sha256"]
                or any(not re.fullmatch("[a-f0-9]{64}", h) for h in engine["files_sha256"].values())
            ):
                raise BalagError("Field sequence implementation binding differs.")
        return value
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid field sequence plan shape or numerical binding.") from error


def semantic_id(value):
    """Implementation upgrades cannot relabel already completed PCM."""
    validate_plan(value)
    return digest({k: value[k] for k in ("profile", "source", "work")})


def child_plan(value, index):
    """Recover the exact existing stream plan without duplicating scene per chunk."""
    if (
        not isinstance(value, dict)
        or value.get("contract") != "spatial-field-sequence-plan-v1"
        or value.get("id") != digest({k: v for k, v in value.items() if k != "id"})
        or type(index) is not int
        or not 0 <= index < len(value["work"]["chunks"])
    ):
        raise BalagError(
            "Field sequence child requires a sealed sequence and a declared integer checkpoint."
        )
    chunk = value["work"]["chunks"][index]
    result = {
        **deepcopy(value["source"]),
        "profile": deepcopy(chunk["profile"]),
        "profile_id": digest(chunk["profile"]),
        "implementation": deepcopy(value["stream_plan_implementation"]),
        "work": deepcopy(chunk["work"]),
    }
    return {**result, "id": digest(result)}


def plan(job, value, *, max_bytes=131072):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_PLAN_BYTES:
        raise BalagError("Field sequence plan max-bytes must be1024..4194304.")
    value = normalize(read_json(value, MAX_DOCUMENT) if isinstance(value, (str, Path)) else value)
    spans = intervals(value)
    # Verify canonical inputs once; remaining chunks share these immutable facts.
    first = stream.plan(job, chunk_profile(value, spans[0]), max_bytes=131072)
    work = work_plan(first["scene"], value, first["work"]["source_frames"])
    common = {
        k: deepcopy(v)
        for k, v in first.items()
        if k not in ("profile", "profile_id", "implementation", "work", "id")
    }
    result = {
        "contract": "spatial-field-sequence-plan-v1",
        "profile": value,
        "source": common,
        "stream_plan_implementation": first["implementation"],
        "work": work,
        "implementation": implementation(),
        "scope": "Verified immutable source and bounded original-clock sequence. Audio, continuous auditions and production/recovery acceptance remain separate.",
    }
    result = {**result, "id": digest(result)}
    if child_plan(result, 0) != first:
        raise BalagError("Field sequence first checkpoint differs from its verified source plan.")
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Field sequence plan exceeds max-bytes; raise it explicitly up to4MiB.")
    return result
