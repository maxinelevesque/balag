"""Closed passive consumer-surround receipt/container inspection; no codec imports."""

import hashlib
import math
from pathlib import Path
import re

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_media import mp3_info
from .spatial_surround import validate_plan, MAX_BYTES
from .spatial_surround_media import inspect as mp4_info

FILES = {"plan.json", "reference-binaural.mp3", "ATTRIBUTION.txt"} | {
    "music-5.1-" + codec + suffix
    for codec in ("eac3", "aac")
    for suffix in (".mp4", ".encode.log", ".decode.log", ".levels.log")
}
ENGINE_FILES = (
    "spatial_surround_render.py",
    "spatial_surround_export.py",
    "spatial_surround_media.py",
)
SCOPE = "Actual encoded/decoded digital surround. Device recognition and head tracking unobserved; not Atmos."


def identity():
    value = {
        "contract": "spatial-surround-export-implementation-v1",
        "files_sha256": {
            n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest()
            for n in ENGINE_FILES
        },
    }
    return {**value, "id": digest(value)}


def _pcm(row, frames, *, decoded=False):
    required = {
        "frames",
        "bytes",
        "channels",
        "sample_rate",
        "format",
        "sha256",
        "channel_sample_peak",
        "channel_rms",
        "statistics",
    }
    if (
        set(row) != required
        or type(row["frames"]) is not int
        or not (1 <= row["frames"] and abs(row["frames"] - frames) <= (4096 if decoded else 0))
        or row["bytes"] != row["frames"] * 24
        or row["channels"] != 6
        or row["sample_rate"] != 48000
        or row["format"] != "IEEE-float32-little-endian"
        or row["statistics"] != "binary64-products-math-fsum-ordered-stream-blocks-v1"
        or not isinstance(row["sha256"], str)
        or not re.fullmatch("[a-f0-9]{64}", row["sha256"])
        or any(
            not isinstance(row[k], list) or len(row[k]) != 6
            for k in ("channel_rms", "channel_sample_peak")
        )
    ):
        raise BalagError("Invalid surround stored PCM observation geometry/policy.")
    for rms, peak in zip(row["channel_rms"], row["channel_sample_peak"]):
        if (
            type(rms) not in (int, float)
            or type(peak) not in (int, float)
            or not math.isfinite(rms)
            or not math.isfinite(peak)
            or not 0 <= rms <= peak < 10 ** (-1 / 20)
        ):
            raise BalagError("Invalid surround stored PCM levels/headroom.")
    if row["channel_sample_peak"][3] != 0 or row["channel_rms"][3] != 0:
        raise BalagError("Surround LFE must remain exactly silent.")


def read_export(directory):
    try:
        root = _directory(directory)
        if {p.name for p in root.iterdir()} != FILES | {"receipt.json"}:
            raise BalagError("Surround export requires exactly its closed file inventory.")
        value = validate_plan(read_json(root / "plan.json", 1024**2))
        row = read_json(root / "receipt.json", 1024**2)
        if (
            set(row)
            != {
                "contract",
                "plan_id",
                "implementation",
                "files",
                "codecs",
                "encoder",
                "scope",
                "id",
            }
            or row["contract"] != "spatial-surround-export-v1"
            or row["plan_id"] != value["id"]
            or row["id"] != digest({k: v for k, v in row.items() if k != "id"})
            or row["scope"] != SCOPE
        ):
            raise BalagError("Invalid surround export receipt binding.")
        engine = row["implementation"]
        if (
            set(engine) != {"contract", "files_sha256", "id"}
            or engine["contract"] != "spatial-surround-export-implementation-v1"
            or engine["id"] != digest({k: v for k, v in engine.items() if k != "id"})
            or set(engine["files_sha256"]) != set(ENGINE_FILES)
            or any(not re.fullmatch("[a-f0-9]{64}", h) for h in engine["files_sha256"].values())
        ):
            raise BalagError("Invalid surround export implementation identity.")
        actual = {
            n: jobs._hash_file(
                root / n, maximum=1024**2 if n.endswith((".log", ".json", ".txt")) else MAX_BYTES
            )
            for n in FILES
        }
        if row["files"] != actual:
            raise BalagError("Surround export actual bytes differ from its receipt.")
        total = (
            sum(f["bytes"] for f in actual.values())
            + jobs._hash_file(root / "receipt.json")["bytes"]
        )
        if total > min(MAX_BYTES, value["budget"]["maximum_derivative_bytes"]):
            raise BalagError("Surround export exceeds its bound derivative budget.")
        if (
            actual["reference-binaural.mp3"] != value["source"]["reference_binaural"]
            or actual["ATTRIBUTION.txt"] != value["source"]["attribution"]
        ):
            raise BalagError("Surround export changed the existing reference ears/attribution.")
        frames = value["geometry"]["frames"]
        mp3_info(root / "reference-binaural.mp3", frames=frames)
        if set(row["codecs"]) != {"eac3", "aac"}:
            raise BalagError("Surround export requires both declared compatibility encodes.")
        for codec, observed in row["codecs"].items():
            if set(observed) != {"native_pcm", "container", "decoded_pcm", "levels"}:
                raise BalagError("Surround codec observations are incomplete.")
            info = mp4_info(
                root / ("music-5.1-" + codec + ".mp4"),
                codec,
                frames,
                maximum=value["budget"]["maximum_derivative_bytes"],
            )
            if observed["container"] != info:
                raise BalagError("Surround MP4 descriptor differs from its stored observation.")
            _pcm(observed["native_pcm"], frames)
            _pcm(observed["decoded_pcm"], frames, decoded=True)
            level = observed["levels"]
            if (
                set(level) != {"input_i", "input_tp", "input_lra"}
                or any(type(x) not in (int, float) or not math.isfinite(x) for x in level.values())
                or not -200 <= level["input_i"] <= 0
                or not -200 <= level["input_tp"] < -1
                or not 0 <= level["input_lra"] <= 200
            ):
                raise BalagError("Invalid stored decoded true-peak/loudness report.")
        if row["codecs"]["eac3"]["native_pcm"] != row["codecs"]["aac"]["native_pcm"]:
            raise BalagError("Surround encoders consumed different native PCM.")
        executable = row["encoder"]
        if (
            set(executable) != {"ffmpeg"}
            or set(executable["ffmpeg"]) != {"bytes", "sha256"}
            or type(executable["ffmpeg"]["bytes"]) is not int
            or not 0 < executable["ffmpeg"]["bytes"] <= 128 * 1024**2
            or not re.fullmatch("[a-f0-9]{64}", executable["ffmpeg"]["sha256"])
        ):
            raise BalagError("Surround export requires its actual encoder executable identity.")
        return row, value
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, StopIteration) as error:
        raise BalagError("Invalid surround export shape or observation binding.") from error


def inspect_export(directory):
    row, value = read_export(directory)
    return {
        "contract": "spatial-surround-export-inspection-v1",
        "export_id": row["id"],
        "plan_id": value["id"],
        "source_export_id": value["source"]["export_id"],
        "geometry": value["geometry"],
        "profile": value["profile"],
        "files": len(row["files"]) + 1,
        "codecs": row["codecs"],
        "scope": "Actual byte/container inspection and bound stored worker measurements; no local decoding or device inference.",
    }
