"""Bounded passive inspection of stored early-room response observations."""

import hashlib
import json
from pathlib import Path
import struct

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest


def inspect_response(path, *, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError("Room response report max-bytes must be1024..131072.")
    path = Path(path)
    if not path.name.endswith(".receipt.json"):
        raise BalagError("Room response inspection needs a.receipt.json file.")
    value = read_json(path, 512 * 1024)
    from .spatial_room_response import response_key

    if (value.get("contract") != "spatial-early-room-response-v1"
            or value.get("id") != digest({k: v for k, v in value.items() if k != "id"})
            or value.get("response_id") != response_key(value)
            or value.get("sample_rate") != 48000 or value.get("frames") != 14400
            or value.get("channels") != 2 or value.get("receiver_kind") not in ("measured_head", "omnidirectional_pressure")):
        raise BalagError("Invalid sealed early-room observation/geometry.")
    audio = path.with_name(path.name.removesuffix(".receipt.json") + ".wav")
    files = [(audio, value["file_sha256"], value["pcm_sha256"])]
    for name in ("direct", "reflected"):
        row = value["components"][name]
        filename = row["file"]
        if not isinstance(filename, str) or Path(filename).name != filename or "\\" in filename:
            raise BalagError("Room component path must be a portable basename.")
        files.append((path.parent / filename, row["sha256"], None))
    # This response contract fixes the deterministic56byte float header. Do not
    # generalize it to arbitrary reference/owned IRs or silently decode another codec.
    for audio, expected_sha, expected_pcm in files:
        raw = read_regular(audio, 128 * 1024)
        frames = 14400
        header = (b"RIFF" + struct.pack("<I", 48 + frames * 8) + b"WAVEfmt "
                  + struct.pack("<IHHIIHH", 16, 3, 2, 48000, 384000, 8, 32)
                  + b"fact" + struct.pack("<II", 4, frames) + b"data" + struct.pack("<I", frames * 8))
        if (raw[:56] != header or len(raw) != 56 + frames * 8
                or hashlib.sha256(raw).hexdigest() != expected_sha
                or expected_pcm is not None and hashlib.sha256(raw[56:]).hexdigest() != expected_pcm):
            raise BalagError("Stored early-response audio differs from its sealed byte/PCM binding.")
    result = {"contract": "spatial-room-response-inspection-v1", "receipt_id": value["id"], "response_id": value["response_id"],
              "scene_id": value["scene_id"], "source_id": value["source_id"], "pose_id": value["pose_id"],
              "receiver_kind": value["receiver_kind"], "receiver": value["receiver"],
              "sample_rate": 48000, "frames": 14400, "impulse_amplitude": value["impulse_amplitude"],
              "channel_labels": value["channel_labels"], "implementation": value["implementation"]["id"],
              "observed": value["observed"], "tail_sample_peak": value["tail_sample_peak"],
              "path_count": len(value["paths"]), "active_path_count": sum(p["active"] for p in value["paths"]),
              "scope": "Sealed stored receiver observations and verified combined/component WAV bytes. No new DSP, physical-room/device calibration, hearing or Atmos validation."}
    if len(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) + 1 > max_bytes:
        raise BalagError("Room response report exceeds max-bytes; raise the explicit budget.")
    return result
