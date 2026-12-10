"""Pure, source-bound plans for horizontal 5.1 delivery; no codec or DSP imports."""

from copy import deepcopy
import hashlib
import math
from pathlib import Path
import re

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field_math import decoder
from .spatial_speaker_delivery import LABELS, layout

CHANNELS = ["FL", "FR", "FC", "LFE", "SL", "SR"]
MAX_FRAMES = 28800000
MAX_BYTES = 512 * 1024**2
POLICY = {
    "field_decode": "saved-world-ACN-SN3D-through-explicit-7.1.4-mode-matching-v1",
    "fold": "pilot-601-common-half-height-and-back-minus3dB-v1",
    "pcm": "saved-float32-four-products-float64-left-fold-round-once-to-float32-v1",
    "clock": "continuous-original-frames-no-padding-no-lossy-chunk-join-v1",
    "gain": "explicit-common-gain-no-normalization-limiter-or-bass-management-v1",
    "lfe": "digital-silence-v1",
    "codec_math": "FFmpeg-cpuflags0-x264-asm0-single-thread-v1",
}
CODECS = {
    "eac3": {"bitrate": 640000, "channel_layout": "5.1(side)"},
    "aac": {"bitrate": 512000, "channel_layout": "5.1"},
}
SCOPE = (
    "Horizontal six-channel consumer delivery plan. Actual encoding, decoded levels/channel "
    "assignment and device playback require separate qualification. No Atmos or head-tracking claim."
)


def schema():
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "id", "gain_db"],
        "properties": {
            "schema_version": {"const": 1, "type": "integer"},
            "id": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,47}$"},
            "gain_db": {"type": "number", "minimum": -24, "maximum": 48},
        },
    }


def normalize(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "id", "gain_db"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or not isinstance(value["id"], str)
        or not re.fullmatch("[a-z][a-z0-9-]{0,47}", value["id"])
        or type(value["gain_db"]) not in (int, float)
        or not math.isfinite(value["gain_db"])
        or not -24 <= value["gain_db"] <= 48
    ):
        raise BalagError(
            "Surround profile requires version1, a bounded ID and explicit -24..48dB gain."
        )
    return deepcopy(value)


def fold_matrix():
    """601's explicit 12-to-6 matrix; source columns use LABELS, never a guessed mask."""
    rows = [[0.0] * 12 for _ in CHANNELS]
    for target, label in enumerate(("L", "R", "C", "LFE", "Ls", "Rs")):
        rows[target][LABELS.index(label)] = 0.5
    for target, labels in ((0, ("Tfl",)), (1, ("Tfr",)), (4, ("Lb", "Tbl")), (5, ("Rb", "Tbr"))):
        for label in labels:
            rows[target][LABELS.index(label)] = math.sqrt(2) * 0.25
    return rows


def field_matrix(gain_db):
    """Decode actual field coefficients, rather than relabelling the saved cube speakers."""
    selected = decoder(layout())
    full = iter(selected["matrix_speaker_by_acn"])
    twelve = [[0.0] * 4 if label == "LFE" else next(full) for label in LABELS]
    gain = 10 ** (gain_db / 20)
    return [
        [math.fsum(weight * twelve[c][k] for c, weight in enumerate(row)) * gain for k in range(4)]
        for row in fold_matrix()
    ]


def identity():
    names = ("spatial_surround.py", "spatial_field_math.py", "spatial_speaker_delivery.py")
    value = {
        "contract": "spatial-surround-plan-implementation-v1",
        "files_sha256": {
            n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names
        },
    }
    return {**value, "id": digest(value)}


def _from_sequence(record, value, selected):
    """Requires facts from the closed sequence reader, not caller-asserted audio metadata."""
    selected = normalize(selected)
    source = value["source"]
    pose = next(p for p in source["scene"]["poses"] if p["id"] == value["profile"]["pose_id"])
    origin = pose["position_m"]
    if any(key.get("position_m", origin) != origin for key in pose.get("trajectory", [])):
        raise BalagError(
            "Surround requires a fixed world field origin; moving-origin playback refuses."
        )
    if (
        source["encoding"] != {"order": 1, "channel_order": "ACN", "normalization": "SN3D-unity-W"}
        or source["field_frame"] != "world-axes-at-authored-output-time-listener-origin"
    ):
        raise BalagError(
            "Surround requires explicitly declared world-frame ACN/SN3D field coefficients."
        )
    first, last = value["profile"]["output_frames"]
    frames = last - first
    if not 0 <= first < last <= MAX_FRAMES or not 1 <= frames <= MAX_FRAMES:
        raise BalagError("Surround requires a bounded nonempty original-frame interval at48kHz.")
    segments = []
    cursor = first
    for chunk in value["work"]["chunks"]:
        a, b = chunk["output_frames"]
        if a != cursor or not a < b <= last:
            raise BalagError(
                "Surround source must cover its interval exactly without overlaps or gaps."
            )
        name = "chunks/" + chunk["key"] + "/field.wav"
        segments.append(
            {"file": name, "output_frames": [a, b], "file_identity": record["files"][name]}
        )
        cursor = b
    if cursor != last or not 1 <= len(segments) <= 128:
        raise BalagError("Surround requires every source checkpoint, within128segments.")
    # Consumer exports retain encoded media and reference ears. Raw conversion and
    # decoding stream in bounded blocks; qualification scratch has its own budget.
    maximum = (
        math.ceil(frames / 48000) * 144000
        + record["files"]["binaural.mp3"]["bytes"]
        + record["files"]["ATTRIBUTION.txt"]["bytes"]
        + 12 * 1024**2
    )
    if maximum > MAX_BYTES:
        raise BalagError("Surround derivative exceeds its separate512MiBbudget.")
    result = {
        "contract": "spatial-surround-plan-v1",
        "profile": selected,
        "implementation": identity(),
        "source": {
            "kind": "complete-field-sequence",
            "export_id": record["id"],
            "plan_id": value["id"],
            "implementation": record["implementation"],
            "job_id": source["job_id"],
            "source_id": source["source_id"],
            "source_render_receipt_id": source["source_render_receipt_id"],
            "scene_id": source["scene_id"],
            "world_origin_m": origin,
            "output_frames": [first, last],
            "channel_order": ["W", "Y", "Z", "X"],
            "segments": segments,
            "reference_binaural": record["files"]["binaural.mp3"],
            "attribution": record["files"]["ATTRIBUTION.txt"],
        },
        "geometry": {"sample_rate": 48000, "frames": frames, "channel_labels": CHANNELS},
        "intermediate_decoder": decoder(layout()),
        "fold_matrix_6_by_12": fold_matrix(),
        "matrix_6_by_acn": field_matrix(selected["gain_db"]),
        "codecs": CODECS,
        "policy": POLICY,
        "limits": {"maximum_sample_peak_dbfs": -1, "maximum_decoded_true_peak_dbtp": -1},
        "budget": {"maximum_derivative_bytes": maximum, "maximum_bytes": MAX_BYTES},
        "work": {"maximum_stream_block_frames": 65536, "maximum_concurrent_codecs": 1},
        "execution": "not_started",
        "scope": SCOPE,
    }
    return {**deepcopy(result), "id": digest(result)}


def plan(directory, selected):
    """Authenticate complete saved bytes; never synthesize, encode or contact a provider."""
    from .spatial_field_sequence_export import read_export

    profile = normalize(
        read_json(selected, 65536) if isinstance(selected, (str, Path)) else selected
    )
    record, value = read_export(directory)
    return _from_sequence(record, value, profile)


def validate_plan(value):
    """Validate an archived plan independently of source location or current file hashes."""
    try:
        source = value["source"]
        engine = value["implementation"]
        if (
            set(engine) != {"contract", "files_sha256", "id"}
            or engine["contract"] != "spatial-surround-plan-implementation-v1"
            or engine["id"] != digest({k: v for k, v in engine.items() if k != "id"})
            or set(engine["files_sha256"])
            != {"spatial_surround.py", "spatial_field_math.py", "spatial_speaker_delivery.py"}
            or any(
                not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h)
                for h in engine["files_sha256"].values()
            )
        ):
            raise BalagError("Invalid surround planner implementation identity.")
        for key in (
            "export_id",
            "plan_id",
            "job_id",
            "source_id",
            "source_render_receipt_id",
            "scene_id",
        ):
            if not isinstance(source[key], str) or not re.fullmatch("[a-f0-9]{64}", source[key]):
                raise BalagError("Surround source requires explicit SHA256 identities.")
        if (
            not isinstance(source["world_origin_m"], list)
            or len(source["world_origin_m"]) != 3
            or any(
                type(x) not in (int, float) or not math.isfinite(x) or abs(x) > 10000
                for x in source["world_origin_m"]
            )
        ):
            raise BalagError("Surround world origin must be a bounded finite3-vector.")
        frames = source["output_frames"]
        if (
            not isinstance(frames, list)
            or len(frames) != 2
            or any(type(x) is not int for x in frames)
        ):
            raise BalagError("Surround requires integer source frames.")
        files, chunks = {}, []
        for row in source["segments"]:
            match = re.fullmatch(r"chunks/(frames-[0-9]{8}-[0-9]{8})/field\.wav", row["file"])
            if (
                match is None
                or row["file"] in files
                or set(row) != {"file", "output_frames", "file_identity"}
            ):
                raise BalagError("Invalid or duplicate surround field segment path.")
            span = row["output_frames"]
            if (
                not isinstance(span, list)
                or len(span) != 2
                or any(type(x) is not int for x in span)
                or match[1] != f"frames-{span[0]:08d}-{span[1]:08d}"
            ):
                raise BalagError("Surround segment path differs from its original frame interval.")
            chunks.append({"key": match[1], "output_frames": span})
            files[row["file"]] = row["file_identity"]
        files.update(
            {"binaural.mp3": source["reference_binaural"], "ATTRIBUTION.txt": source["attribution"]}
        )
        for row in files.values():
            if (
                set(row) != {"bytes", "sha256"}
                or type(row["bytes"]) is not int
                or not 0 < row["bytes"] <= MAX_BYTES
                or not isinstance(row["sha256"], str)
                or not re.fullmatch("[a-f0-9]{64}", row["sha256"])
            ):
                raise BalagError("Invalid surround source file identity.")
        for segment in source["segments"]:
            a, b = segment["output_frames"]
            if not 1 <= b - a <= 1440000 or segment["file_identity"]["bytes"] != 80 + (b - a) * 16:
                raise BalagError("Surround field segment byte geometry differs.")
        reconstructed = _from_sequence(
            {"id": source["export_id"], "implementation": source["implementation"], "files": files},
            {
                "id": source["plan_id"],
                "source": {
                    **{
                        k: source[k]
                        for k in ("job_id", "source_id", "source_render_receipt_id", "scene_id")
                    },
                    "encoding": {
                        "order": 1,
                        "channel_order": "ACN",
                        "normalization": "SN3D-unity-W",
                    },
                    "field_frame": "world-axes-at-authored-output-time-listener-origin",
                    "scene": {"poses": [{"id": "archive", "position_m": source["world_origin_m"]}]},
                },
                "profile": {"pose_id": "archive", "output_frames": frames},
                "work": {"chunks": chunks},
            },
            value["profile"],
        )
        reconstructed["implementation"] = deepcopy(engine)
        reconstructed["id"] = digest({k: v for k, v in reconstructed.items() if k != "id"})
        if value != reconstructed:
            raise BalagError(
                "Surround plan differs from its declared source, matrix, budget or policy."
            )
        return deepcopy(value)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid archived surround plan.") from error
