"""Bounded CBI16 source conversion on the render host, from saved master PCM.

This writes one owned scratch WAV for direct upload from that host. It returns
content references and a compact receipt, never a WAV transport archive. AWS
submission, credentials and budgets belong to the existing delivery controller.
"""

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import sys

RATE = 48000
MAP = (0, 1, 2, 3, 4, 5, 6, 7, None, None, 8, 9, None, None, 10, 11)
MAX_OUTPUT_BYTES = 1024**3
CONTRACT = "saved-master-cbi16-source-v1"


def wave_header(frames):
    """The same PCM24/16-channel RIFF shape accepted by the official pilot."""
    if type(frames) is not int or frames <= 0 or 44 + frames * 48 > MAX_OUTPUT_BYTES:
        raise ValueError("CBI16 source exceeds its 1 GiB output bound.")
    size = frames * 48
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size + 36, b"WAVE",
                       b"fmt ", 16, 1, 16, RATE, RATE * 48, 48, 24, b"data", size)


def map_pcm32(raw):
    """Transpose already-quantized little-endian int32 into CBI16 PCM24."""
    if not isinstance(raw, bytes) or len(raw) % 48:
        raise ValueError("Expected complete 12-channel int32 frames.")
    result = bytearray(len(raw))  # 12*4 input bytes == 16*3 output bytes/frame.
    for target, source in enumerate(MAP):
        if source is not None:
            for byte in range(3):
                result[target * 3 + byte::48] = raw[source * 4 + byte::48]
    return bytes(result)


def _blocks(root, value, np):
    """One bounded closed read per chunk, hashing the bytes being consumed."""
    from balag import master_programme as programme, spatial_master_stage as stage
    from balag.authoring import _directory
    from balag.bounded_io import read_regular

    start, end = value["selection"]
    for row in value["chunks"]:
        a, b = programme.chunk_frames(row)
        path = root / row["file"]
        _directory(path.parent)
        raw = read_regular(path, stage.MAX_BYTES)
        if {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} != programme.chunk_fact(row):
            raise ValueError("Saved master bytes changed during conversion.")
        header = stage.speaker_header(b - a, value["profile"])
        if raw[:len(header)] != header or len(raw) != len(header) + (b - a) * 48:
            raise ValueError("Saved master header/frames differ.")
        data = np.frombuffer(raw, dtype="<f4", offset=len(header)).reshape(-1, 12)
        if not np.isfinite(data).all() or data[:, 3].any():
            raise ValueError("Saved master contains nonfinite PCM or nonzero LFE.")
        low, high = max(a, start), min(b, end)
        for first in range(low, high, 8192):
            yield data[first - a:min(first + 8192, high) - a]


def convert(directory, output, *, expected_programme_id):
    """Two authenticated streaming passes; no synthesis or mastering."""
    from balag.spatial_binaural import _guard
    _guard()  # Before numerical imports, reading inputs or creating output.
    import numpy as np
    from balag import jobs, master_programme as programme
    from balag.authoring import _directory
    from balag.render_artifact_cache import publish_closed
    from balag.render_calls import save

    root = _directory(directory)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if (output.exists() or output.is_symlink() or output.is_relative_to(root)
            or root.is_relative_to(output)):
        raise ValueError("CBI16 export requires a new independent scratch directory.")
    value = programme.read(root, expected_id=expected_programme_id, verify=False)
    if value["sample_rate"] != RATE or len(value["channels"]) != 12:
        raise ValueError("CBI16 export requires the saved 48 kHz 7.1.4 master.")
    frames = value["selection"][1] - value["selection"][0]
    header = wave_header(frames)
    peaks, energy = np.zeros(12), np.zeros(12)
    count = 0
    for data in _blocks(root, value, np):
        peaks = np.maximum(peaks, np.max(np.abs(data), axis=0))
        energy += np.sum(data.astype(np.float64)**2, axis=0)
        count += len(data)
    if count != frames or max(peaks) <= 0:
        raise ValueError("Saved master selection is incomplete or silent.")
    # Preserve the accepted Honey quantization policy: one scalar gain, at most
    # +16dB, with -3dBFS sample headroom. Decoded true-peak checks remain separate.
    gain_db = min(16., -3. - 20 * math.log10(float(max(peaks))))
    gain = 10**(gain_db / 20)
    if shutil.disk_usage(output.parent).free < len(header) + frames * 48 + 1024**3:
        raise ValueError("Insufficient render-host scratch space plus 1 GiB headroom.")
    output.mkdir()
    state = {"contract": CONTRACT, "programme_id": expected_programme_id,
             "source_commit": os.environ["BALAG_SOURCE_COMMIT"], "outcome": "started"}
    try:
        temporary = output / "cbi16.wav.partial"
        hashed, size, count, error = hashlib.sha256(), 0, 0, 0.
        with temporary.open("xb") as sink:
            def write(raw):
                nonlocal size
                sink.write(raw)
                hashed.update(raw)
                size += len(raw)
            write(header)
            for data in _blocks(root, value, np):
                scaled = data.astype(np.float64) * gain
                if np.max(np.abs(scaled)) >= 1:
                    raise ValueError("CBI16 quantization would clip.")
                samples = np.rint(scaled * (2**23 - 1)).astype("<i4")
                error = max(error, float(np.max(np.abs(samples.astype(np.float64) / (2**23 - 1) - scaled))))
                write(map_pcm32(samples.tobytes()))
                count += len(data)
        if count != frames or size != len(header) + frames * 48 or error > .50001 / (2**23 - 1):
            raise ValueError("CBI16 frame count or quantization error differs.")
        if programme.read(root, expected_id=expected_programme_id, verify=False) != value:
            raise ValueError("Saved master manifest changed during conversion.")
        os.rename(temporary, output / "cbi16.wav")
        receipt = jobs._seal({
            "contract": CONTRACT, "programme_id": expected_programme_id,
            "intent_id": value["intent_id"], "source_id": value["source_id"],
            "scene_id": value["scene_id"], "original_frames": value["selection"],
            "frames": frames, "sample_rate": RATE, "channels": 16, "bits": 24,
            "mapping_from_master": list(MAP), "pcm24_gain_db": gain_db,
            "channel_peaks": peaks.tolist(), "channel_energy": energy.tolist(),
            "maximum_quantization_error": error,
            "file": {"name": "cbi16.wav", "bytes": size, "sha256": hashed.hexdigest()},
            "implementation": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "scope": "Saved final 7.1.4 PCM to static CBI16 PCM24; no second master, source render, AWS submission, object/height or listening acceptance.",
        }, "id")
        publish_closed(output / "export.json", (json.dumps(receipt, allow_nan=False) + "\n").encode())
        state.update(outcome="complete", export_id=receipt["id"])
        return receipt
    except BaseException:
        state["outcome"] = "failed"
        raise
    finally:
        save(output / "attempt.json", jobs._seal(state, "id"))


def main():
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("installed", "cache", "programme-id", "output"):
        p.add_argument("--" + name, required=True)
    a = p.parse_args()
    sys.path[:0] = [a.installed, str(Path(__file__).resolve().parents[1])]
    from balag.spatial_binaural import _guard
    _guard()
    import balag
    if Path(balag.__file__).parent != Path(a.installed) / "balag":
        raise ValueError("Atmos conversion requires the installed captured package.")
    from scripts.master_programme_export_child import cached_programme
    target, hit = cached_programme(a.cache, a.programme_id)
    if not hit:
        raise ValueError("Expected an existing saved master; no source fallback.")
    value = convert(target, a.output, expected_programme_id=a.programme_id)
    print("ATMOS_SOURCE=" + json.dumps(value), flush=True)


if __name__ == "__main__":
    main()
