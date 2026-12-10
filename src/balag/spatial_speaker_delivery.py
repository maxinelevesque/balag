"""Explicit7.1.4speaker delivery, separate from ADM/Atmos encoding and playback."""

from contextlib import ExitStack
from copy import deepcopy
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field_export import write_json
from .spatial_field_math import decoder
from .spatial_field_stream_export import read_export as read_field
from .spatial_speaker_pcm import header, reader, inspect as pcm_info, MAX_BYTES, SCALE

LABELS = ("L", "R", "C", "LFE", "Ls", "Rs", "Lb", "Rb", "Tfl", "Tfr", "Tbl", "Tbr")
IDS = (
    "front-left",
    "front-right",
    "center",
    None,
    "side-left",
    "side-right",
    "rear-left",
    "rear-right",
    "top-front-left",
    "top-front-right",
    "top-rear-left",
    "top-rear-right",
)
ANGLES = (
    (30, 0),
    (-30, 0),
    (0, 0),
    None,
    (90, 0),
    (-90, 0),
    (150, 0),
    (-150, 0),
    (45, 45),
    (-45, 45),
    (135, 45),
    (-135, 45),
)
FILES = {
    *(n.lower() + ".wav" for n in LABELS),
    "master.wav",
    "plan.json",
    "reference-binaural.mp3",
    "ATTRIBUTION.txt",
}
POLICY = {
    "quantization": "saved-float32-times-declared-common-gain-float64-rint-ties-even-signed24-v1",
    "lfe": "explicit-digital-silence-no-bass-management-v1",
    "layout": "explicit-world-frame-7.1.4-reference-layout-v1",
    "encoding": "unencoded-PCM-not-ADM-not-Atmos-not-device-playback",
}


def layout():
    result = []
    for name, angles in zip(IDS, ANGLES):
        if name is None:
            continue
        azimuth, elevation = [math.radians(v) for v in angles]
        result.append(
            {
                "id": name,
                "direction": [
                    math.cos(elevation) * math.cos(azimuth),
                    math.cos(elevation) * math.sin(azimuth),
                    math.sin(elevation),
                ],
            }
        )
    return result


def schema():
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "id", "layout", "gain_db"],
        "properties": {
            "schema_version": {"type": "integer", "enum": [1, 2]},
            "id": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,47}$"},
            "layout": {"const": "7.1.4"},
            "gain_db": {"type": "number", "minimum": -24, "maximum": 48},
        },
        "allOf": [
            {
                "if": {"properties": {"schema_version": {"const": 1}}},
                "then": {"properties": {"gain_db": {"maximum": 12}}},
            }
        ],
    }


def profile(gain_db=0, *, schema_version=1):
    return normalize(
        {
            "schema_version": schema_version,
            "id": "speaker-714-study",
            "layout": "7.1.4",
            "gain_db": gain_db,
        }
    )


def normalize(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "id", "layout", "gain_db"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] not in (1, 2)
        or value["layout"] != "7.1.4"
        or not isinstance(value["id"], str)
        or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", value["id"])
        or type(value["gain_db"]) not in (int, float)
        or not math.isfinite(value["gain_db"])
        or not -24 <= value["gain_db"] <= (12 if value["schema_version"] == 1 else 48)
    ):
        raise BalagError(
            "Speaker delivery requires an explicit bounded7.1.4profile and common gain."
        )
    return deepcopy(value)


def identity():
    from .spatial_field_stream_render import identity as field_identity

    files = {
        n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest()
        for n in (
            "spatial_speaker_delivery.py",
            "spatial_speaker_pcm.py",
            "spatial_speaker_transport.py",
        )
    }
    value = {
        "contract": "spatial-speaker-delivery-implementation-v1",
        "files_sha256": files,
        "field_reader_id": field_identity()["id"],
    }
    return {**value, "id": digest(value)}


def _from_field(record, value, selected, implementation):
    selected = normalize(selected)
    if value["decoder"] != decoder(layout()):
        raise BalagError(
            "Speaker delivery requires the exact declared11full-range7.1.4speaker directions/order; cube relabelling refuses."
        )
    pose = next(p for p in value["scene"]["poses"] if p["id"] == value["profile"]["pose_id"])
    if any(
        key.get("position_m", pose["position_m"]) != pose["position_m"]
        for key in pose.get("trajectory", [])
    ):
        raise BalagError(
            "Speaker delivery requires a fixed world field origin; a moving-listener field cannot be relabelled."
        )
    first, last = value["profile"]["output_frames"]
    if any(type(f) is not int for f in (first, last)) or not 0 <= first < last <= 28800000:
        raise BalagError(
            "Speaker delivery requires explicit bounded original integer frame coordinates."
        )
    frames = last - first
    if not 1 <= frames <= 1440000:
        raise BalagError("Initial speaker delivery supports at most30seconds.")
    gain = 10 ** (selected["gain_db"] / 20)
    if max(record["observed"]["speakers"]["channel_sample_peak"]) * gain >= 10 ** (-1 / 20):
        raise BalagError(
            "Declared speaker gain exceeds the fixed-1dBFSsample-peak bound; choose a lower explicit gain."
        )
    channels = []
    index = 0
    for label, name, angles in zip(LABELS, IDS, ANGLES):
        channels.append(
            {
                "label": label,
                "file": label.lower() + ".wav",
                "field_channel": index if name is not None else None,
                "speaker_id": name,
                "azimuth_left_degrees": angles[0] if angles else None,
                "elevation_degrees": angles[1] if angles else None,
            }
        )
        index += name is not None
    maximum = (
        frames * 12 * 3 * 2
        + 13 * 45
        + record["files"]["binaural.mp3"]["bytes"]
        + record["files"]["ATTRIBUTION.txt"]["bytes"]
        + 2 * 1024**2
    )
    if maximum > MAX_BYTES:
        raise BalagError("Speaker delivery exceeds its128MiBbound.")
    engine = record["implementation"]
    if (
        not isinstance(engine, dict)
        or set(engine) != {"contract", "files_sha256", "id"}
        or engine["contract"] != "spatial-field-stream-renderer-v1"
        or engine["id"] != digest(engine["files_sha256"])
        or not 8 <= len(engine["files_sha256"]) <= 32
        or any(
            not re.fullmatch("[a-z0-9_]+\\.py", n) or not re.fullmatch("[a-f0-9]{64}", h)
            for n, h in engine["files_sha256"].items()
        )
    ):
        raise BalagError(
            "Speaker delivery source field requires its actual sealed renderer identity."
        )
    binding = {
        "export_id": record["id"],
        "plan_id": value["id"],
        "job_id": value["job_id"],
        "source_id": value["source_id"],
        "source_render_receipt_id": value["source_render_receipt_id"],
        "scene_id": value["scene_id"],
        "source_output_frames": [first, last],
        "field_implementation": record["implementation"],
        "speakers": record["artifacts"]["speakers"],
        "reference_binaural": record["files"]["binaural.mp3"],
        "attribution": record["files"]["ATTRIBUTION.txt"],
        "world_origin_m": pose["position_m"],
    }
    if any(
        not isinstance(binding[k], str) or not re.fullmatch("[a-f0-9]{64}", binding[k])
        for k in (
            "export_id",
            "plan_id",
            "job_id",
            "source_id",
            "source_render_receipt_id",
            "scene_id",
        )
    ):
        raise BalagError(
            "Speaker delivery source/receipt bindings require explicit SHA256 identities."
        )
    if (
        not isinstance(binding["world_origin_m"], list)
        or len(binding["world_origin_m"]) != 3
        or any(
            type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 10000
            for v in binding["world_origin_m"]
        )
    ):
        raise BalagError("Speaker delivery world origin must be a bounded finite3-vector.")
    for role in ("reference_binaural", "attribution"):
        row = binding[role]
        if (
            set(row) != {"bytes", "sha256"}
            or type(row["bytes"]) is not int
            or not 0 < row["bytes"] <= 2 * 1024**2
            or not isinstance(row["sha256"], str)
            or not re.fullmatch("[a-f0-9]{64}", row["sha256"])
        ):
            raise BalagError("Speaker delivery reference/attribution file binding is invalid.")
    result = {
        "contract": "spatial-speaker-delivery-plan-v1",
        "profile": selected,
        "implementation": implementation,
        "source_field": binding,
        "decoder": value["decoder"],
        "channels": channels,
        "frames": frames,
        "sample_rate": 48000,
        "gain_linear": gain,
        "policy": POLICY,
        "budget": {"maximum_derivative_bytes": maximum, "maximum_bytes": MAX_BYTES},
        "reference_audition": {
            "file": "reference-binaural.mp3",
            "gain_db": 24,
            "scope": "Existing fixed reference ears; delivery gain is not applied.",
        },
        "scope": "Explicit7.1.4speaker PCM with silent LFE and source-bound original-time geometry. Not an encoded Atmos file, ADM master, playback validation or physical-room calibration.",
    }
    return {**result, "id": digest(result)}


def plan(field, selected):
    selected = read_json(selected, 16384) if isinstance(selected, (str, Path)) else selected
    record, value = read_field(field)
    return _from_field(record, value, selected, identity())


def _same(a, b):
    return {k: v for k, v in a.items() if k not in ("implementation", "id")} == {
        k: v for k, v in b.items() if k not in ("implementation", "id")
    }


def _stats(root, value):
    frames = value["frames"]
    results = {label: {"sum_squares": 0, "sample_peak_integer": 0} for label in LABELS}
    with ExitStack() as stack:
        master = stack.enter_context(reader(root / "master.wav", frames, 12))
        monos = [
            stack.enter_context(reader(root / (label.lower() + ".wav"), frames, 1))
            for label in LABELS
        ]
        left = frames
        while left:
            count = min(left, 8192)
            left -= count
            combined = master.read(count * 36)
            if len(combined) != count * 36:
                raise BalagError("Truncated interleaved speaker delivery.")
            for channel, (label, source) in enumerate(zip(LABELS, monos)):
                raw = source.read(count * 3)
                expected = b"".join(
                    combined[i * 36 + channel * 3 : i * 36 + channel * 3 + 3] for i in range(count)
                )
                if raw != expected or len(raw) != count * 3 or label == "LFE" and any(raw):
                    raise BalagError(
                        "Speaker mono/master PCM mapping or silent-LFE policy differs."
                    )
                state = results[label]
                for offset in range(0, len(raw), 3):
                    integer = int.from_bytes(raw[offset : offset + 3], "little", signed=True)
                    state["sum_squares"] += integer * integer
                    state["sample_peak_integer"] = max(state["sample_peak_integer"], abs(integer))
    for state in results.values():
        state["rms"] = math.sqrt(state.pop("sum_squares") / frames) / SCALE
        state["sample_peak"] = state["sample_peak_integer"] / SCALE
        if state["sample_peak"] >= 10 ** (-1 / 20):
            raise BalagError("Actual speaker PCM exceeds the fixed-1dBFSsample-peak bound.")
    return results


def read_export(directory):
    try:
        root = _directory(directory)
        record = read_json(root / "receipt.json", 256 * 1024)
        value = read_json(root / "plan.json", 256 * 1024)
        if (
            {p.name for p in root.iterdir()} != FILES | {"receipt.json"}
            or set(record)
            != {"contract", "plan_id", "implementation", "files", "pcm", "observed", "scope", "id"}
            or record["contract"] != "spatial-speaker-delivery-export-v1"
            or record["id"] != digest({k: v for k, v in record.items() if k != "id"})
            or record["plan_id"] != value["id"]
            or value["id"] != digest({k: v for k, v in value.items() if k != "id"})
            or set(record["files"]) != FILES
            or record["implementation"] != value["implementation"]
            or record["scope"] != value["scope"]
        ):
            raise BalagError("Speaker delivery receipt or closed inventory differs.")
        normalize(value["profile"])
        if (
            value["policy"] != POLICY
            or value["decoder"] != decoder(layout())
            or value["sample_rate"] != 48000
        ):
            raise BalagError("Speaker delivery format/geometry policy differs.")
        # Rebuild the typed plan from the independently bound field facts, not local engine equality.
        binding = value["source_field"]
        frames = value["frames"]
        first, last = binding["source_output_frames"]
        seed = {
            "profile": {"output_frames": [first, last], "pose_id": "stored-origin"},
            "decoder": value["decoder"],
            "scene": {"poses": [{"id": "stored-origin", "position_m": binding["world_origin_m"]}]},
            **{
                k: binding[k]
                for k in ("job_id", "source_id", "source_render_receipt_id", "scene_id")
            },
        }
        seed["id"] = binding["plan_id"]
        source = {
            "id": binding["export_id"],
            "observed": {"speakers": {"channel_sample_peak": [0] * 11}},
            "implementation": binding["field_implementation"],
            "artifacts": {"speakers": binding["speakers"]},
            "files": {
                "binaural.mp3": binding["reference_binaural"],
                "ATTRIBUTION.txt": binding["attribution"],
            },
        }
        if (
            _from_field(source, seed, value["profile"], value["implementation"]) != value
            or frames != last - first
        ):
            raise BalagError(
                "Speaker delivery plan is inconsistent with its source/mapping/gain/bounds."
            )
        implementation = value["implementation"]
        if (
            set(implementation) != {"contract", "files_sha256", "field_reader_id", "id"}
            or implementation["contract"] != "spatial-speaker-delivery-implementation-v1"
            or implementation["id"]
            != digest({k: v for k, v in implementation.items() if k != "id"})
            or not re.fullmatch("[a-f0-9]{64}", implementation["field_reader_id"])
            or set(implementation["files_sha256"])
            != {
                "spatial_speaker_delivery.py",
                "spatial_speaker_pcm.py",
                "spatial_speaker_transport.py",
            }
            or any(
                not re.fullmatch("[a-f0-9]{64}", v) for v in implementation["files_sha256"].values()
            )
        ):
            raise BalagError("Speaker delivery implementation identity is invalid.")
        total = jobs._hash_file(root / "receipt.json")["bytes"]
        for name, expected in record["files"].items():
            actual = jobs._hash_file(
                root / name,
                maximum=MAX_BYTES
                if name.endswith(".wav")
                else 256 * 1024
                if name.endswith(".json")
                else 2 * 1024**2,
            )
            if actual != expected:
                raise BalagError("Speaker delivery bytes differ from the declared receipt.")
            total += actual["bytes"]
        if total > value["budget"]["maximum_derivative_bytes"] or total > MAX_BYTES:
            raise BalagError("Speaker delivery exceeds its declared byte budget.")
        if (
            record["files"]["reference-binaural.mp3"] != binding["reference_binaural"]
            or record["files"]["ATTRIBUTION.txt"] != binding["attribution"]
        ):
            raise BalagError(
                "Speaker delivery reference audition/attribution differs from the source field."
            )
        from .spatial_media import mp3_info

        mp3_info(root / "reference-binaural.mp3", frames=frames)
        pcm = {
            n: pcm_info(root / n, frames, 12 if n == "master.wav" else 1)
            for n in FILES
            if n.endswith(".wav")
        }
        if pcm != record["pcm"] or _stats(root, value) != record["observed"]:
            raise BalagError("Actual speaker PCM geometry/statistics/mapping differs.")
        return record, value
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid speaker delivery shape or numerical binding.") from error


def inspect_export(directory):
    record, value = read_export(directory)
    return {
        "contract": record["contract"],
        "export_id": record["id"],
        "plan_id": value["id"],
        "source_field_export_id": value["source_field"]["export_id"],
        "frames": value["frames"],
        "sample_rate": 48000,
        "channels": list(LABELS),
        "files": len(record["files"]) + 1,
        "observed": record["observed"],
        "scope": value["scope"],
    }


def pack_block(raw, gain, *, profile_version=1):
    """Actual bounded worker PCM transform; also exercised by owned controls."""
    from .spatial_binaural import _guard

    _guard()
    import numpy as np

    if (
        getattr(raw, "ndim", None) != 2
        or raw.shape[1] != 11
        or not 1 <= len(raw) <= 8192
        or type(gain) not in (int, float)
        or not math.isfinite(gain)
        or type(profile_version) is not int
        or profile_version not in (1, 2)
        or not 0 < gain <= (4 if profile_version == 1 else 10 ** (48 / 20))
    ):
        raise BalagError(
            "Speaker PCM transform needs a bounded11-channel block and declared common gain."
        )
    if not np.isfinite(raw).all() or np.max(np.abs(raw)) * gain >= 10 ** (-1 / 20):
        raise BalagError(
            "Actual speaker PCM is nonfinite or exceeds the fixed gain/headroom bound."
        )
    samples = np.zeros((len(raw), 12), dtype=np.float64)
    source_channel = 0
    for channel, label in enumerate(LABELS):
        if label != "LFE":
            samples[:, channel] = raw[:, source_channel] * gain
            source_channel += 1
    integers = np.rint(samples * SCALE).astype("<i4")
    return integers.view(np.uint8).reshape(len(raw), 12, 4)[:, :, :3]


def render(field, selected, output):
    from .spatial_binaural import _guard

    _guard()  # Before paths, numerical imports or any PCM transform.
    value = plan(field, selected)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.is_relative_to(_directory(field)):
        raise BalagError("Speaker delivery must be outside the immutable field export.")
    if output.exists() or output.is_symlink():
        stored, old = read_export(output)
        if not _same(old, value):
            raise BalagError(
                "Existing speaker delivery binds different source/profile/geometry; choose a new output."
            )
        return {
            "execution": "not_started_complete_export",
            "preserved_implementation": stored["implementation"]["id"],
            "current_implementation": identity()["id"],
            "export": inspect_export(output),
        }
    from .runtime import audio_job
    import soundfile as sf
    from .job_transport import _publish_new

    with tempfile.TemporaryDirectory(prefix=".speaker-delivery-", dir=output.parent) as folder:
        stage = Path(folder) / "export"
        stage.mkdir()
        try:
            write_json(stage / "plan.json", value)
            with audio_job(), ExitStack() as stack:
                writers = {
                    n: stack.enter_context((stage / n).open("xb"))
                    for n in FILES
                    if n.endswith(".wav")
                }
                for n, target in writers.items():
                    target.write(header(value["frames"], 12 if n == "master.wav" else 1))
                source = stack.enter_context(sf.SoundFile(Path(field) / "speakers.wav"))
                if (source.frames, source.channels, source.samplerate) != (
                    value["frames"],
                    11,
                    48000,
                ):
                    raise BalagError("Source speaker PCM geometry changed after planning.")
                for raw in source.blocks(blocksize=8192, dtype="float64", always_2d=True):
                    octets = pack_block(
                        raw,
                        value["gain_linear"],
                        profile_version=value["profile"]["schema_version"],
                    )
                    writers["master.wav"].write(octets.tobytes())
                    for channel, label in enumerate(LABELS):
                        writers[label.lower() + ".wav"].write(octets[:, channel, :].tobytes())
                for n, target in writers.items():
                    if value["frames"] * (12 if n == "master.wav" else 1) * 3 % 2:
                        target.write(b"\0")
            if plan(field, selected) != value:
                raise BalagError("Source field changed during speaker delivery.")
            for source_name, target_name in (
                ("binaural.mp3", "reference-binaural.mp3"),
                ("ATTRIBUTION.txt", "ATTRIBUTION.txt"),
            ):
                shutil.copyfile(Path(field) / source_name, stage / target_name)
            record = {
                "contract": "spatial-speaker-delivery-export-v1",
                "plan_id": value["id"],
                "implementation": identity(),
                "files": {n: jobs._hash_file(stage / n) for n in sorted(FILES)},
                "pcm": {
                    n: pcm_info(stage / n, value["frames"], 12 if n == "master.wav" else 1)
                    for n in FILES
                    if n.endswith(".wav")
                },
                "observed": _stats(stage, value),
                "scope": value["scope"],
            }
            write_json(stage / "receipt.json", {**record, "id": digest(record)})
            read_export(stage)
            _publish_new(stage, output)
        except BaseException:
            shutil.move(
                folder, output.with_name(output.name + "-incomplete-" + uuid.uuid4().hex[:12])
            )
            raise
    return {"execution": "complete", "export": inspect_export(output)}
