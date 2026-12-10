"""Remote-only static geometric ear renderer; diagnostic, without head/pinna filters."""

import hashlib
import json
import math
import os
from pathlib import Path
import struct

from .errors import BalagError
from .project import digest
from .spatial_geometry import two_ear_paths
from .spatial_scene import normalize


def identity():
    root = Path(__file__).parent
    files = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in ("spatial_geometry.py", "spatial_scene.py", "spatial_static.py")
    }
    return {
        "contract": "spatial-static-implementation-v1",
        "files_sha256": files,
        "id": digest(files),
    }


def _guard():
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise BalagError("Spatial rendering is remote-worker-only; no local audio was started.")
    from .runtime import require_memory, limit_threads

    require_memory()
    limit_threads()


def _wave(path, values, rate):
    """Deterministic IEEE float32 WAV with fact count; no timestamped PEAK chunk."""
    import numpy as np

    frames = len(values)
    pcm = np.asarray(values, dtype="<f4").tobytes()
    chunks = (
        b"fmt "
        + struct.pack("<IHHIIHH", 16, 3, 2, rate, rate * 8, 8, 32)
        + b"fact"
        + struct.pack("<II", 4, frames)
        + b"data"
        + struct.pack("<I", len(pcm))
    )
    with path.open("xb") as stream:
        stream.write(b"RIFF" + struct.pack("<I", 4 + len(chunks) + len(pcm)) + b"WAVE" + chunks)
        stream.write(pcm)
    return hashlib.sha256(pcm).hexdigest()


def render_pose(scene, pose_id, output, *, first_frame=0, last_frame=None):
    _guard()
    value = normalize(scene)
    if value["duration_seconds"] > 30:
        raise BalagError("The initial static renderer accepts at most30seconds per pose.")
    pose = next((p for p in value["poses"] if p["id"] == pose_id), None)
    if pose is None:
        raise BalagError("Unknown spatial pose.")
    rate = value["sample_rate"]
    frames = round(rate * value["duration_seconds"])
    last_frame = frames if last_frame is None else last_frame
    if (
        type(first_frame) is not int
        or type(last_frame) is not int
        or not 0 <= first_frame < last_frame <= frames
    ):
        raise BalagError("Spatial crop must be an explicit nonempty frame interval.")
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise BalagError("Spatial render needs a new output file.")
    from .runtime import audio_job

    with audio_job():
        import numpy as np

        result = np.zeros((frames, 2), dtype=np.float64)
        sources, paths = {}, {}
        for source in value["sources"]:
            spec = source["signal"]
            raw = np.zeros(frames, dtype=np.float32)
            start = round(spec["at_seconds"] * rate)
            if spec["kind"] == "impulse":
                raw[start] = spec["amplitude"]
            else:
                n = round(spec["duration_seconds"] * rate)
                fade = round(spec["fade_seconds"] * rate)
                phase = 2 * np.pi * spec["frequency_hz"] * np.arange(n, dtype=np.float64) / rate
                envelope = np.ones(n)
                envelope[:fade] = np.arange(fade) / fade
                envelope[-fade:] = np.arange(fade - 1, -1, -1) / fade
                raw[start : start + n] = spec["amplitude"] * np.sin(phase) * envelope
            sources[source["id"]] = hashlib.sha256(
                raw.astype("<f4", copy=False).tobytes()
            ).hexdigest()
            directions = two_ear_paths(source["position_m"], pose, value["receiver"])
            paths[source["id"]] = directions
            # Explicit linear fractional-delay FIR, not a full-band HRTF model.
            for channel, ear in enumerate(("left", "right")):
                path = directions["ear_paths"][ear]
                delay = path["delay_seconds"] * rate
                base = math.floor(delay)
                fraction = delay - base
                for shift, gain in ((base, 1 - fraction), (base + 1, fraction)):
                    n = frames - shift
                    if n > 0:
                        result[shift:, channel] += raw[:n].astype(np.float64) * path["gain"] * gain
        if not np.isfinite(result).all():
            raise BalagError("Non-finite spatial ear audio.")
        pcm_id = _wave(output, result[first_frame:last_frame], rate)
    record = {
        "contract": "spatial-static-render-v1",
        "scene_id": digest(value),
        "implementation": identity(),
        "pose_id": pose_id,
        "pose": pose,
        "source_pcm_sha256": sources,
        "predicted_paths": paths,
        "sample_rate": rate,
        "channels": 2,
        "full_frames": frames,
        "file_frames": [first_frame, last_frame],
        "pcm_sha256": pcm_id,
        "file_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "fractional_delay": "linear-two-tap-fir-output-history-then-crop-v1",
        "scope": "Mathematical point ears; no head shadow/pinna, room, SPL calibration or perceived localization claim.",
    }
    record["id"] = digest(record)
    with output.with_suffix(".receipt.json").open("x") as stream:
        stream.write(json.dumps(record, indent=2, allow_nan=False) + "\n")
    return record


def measure_impulses(scene, pose_id, path):
    """Observe received impulse support/centroid/area; never substitute predictions."""
    _guard()
    value = normalize(scene)
    if any(s["signal"]["kind"] != "impulse" for s in value["sources"]):
        raise BalagError("Impulse measurements require declared impulse probes.")
    if pose_id not in {p["id"] for p in value["poses"]}:
        raise BalagError("Unknown measured spatial pose.")
    rate = value["sample_rate"]
    from .runtime import audio_job

    with audio_job():
        import numpy as np
        import soundfile as sf

        with sf.SoundFile(path) as stream:
            if (
                stream.samplerate != rate
                or stream.channels != 2
                or stream.frames != round(rate * value["duration_seconds"])
            ):
                raise BalagError("Spatial probe PCM geometry differs from the scene.")
            rows = {}
            bounds = []
            for source in value["sources"]:
                start = round(source["signal"]["at_seconds"] * rate)
                end = min(stream.frames, start + math.ceil(rate * 0.18))
                bounds.append((start, end))
            ordered = sorted(bounds)
            if any(left[1] > right[0] for left, right in zip(ordered, ordered[1:])):
                raise BalagError("Impulse observation windows overlap; separate the probes.")
            for source, (start, end) in zip(value["sources"], bounds):
                stream.seek(start)
                signal = stream.read(end - start, dtype="float64", always_2d=True)
                ears = {}
                for channel, ear in enumerate(("left", "right")):
                    x = signal[:, channel]
                    nonzero = np.flatnonzero(x)
                    if len(nonzero) == 0 or len(nonzero) > 2 or np.any(x < 0):
                        raise BalagError(
                            "Received probe is missing or differs from the declared two-tap positive impulse."
                        )
                    area = float(np.sum(x))
                    centroid = float(np.dot(np.arange(start, end), x) / area)
                    amplitude = float(np.float32(source["signal"]["amplitude"]))
                    ears[ear] = {
                        "first_nonzero_frame": int(nonzero[0]) + start,
                        "last_nonzero_frame": int(nonzero[-1]) + start,
                        "centroid_frame": centroid,
                        "amplitude_area": area,
                        "measured_gain": area / amplitude,
                    }
                rows[source["id"]] = {
                    "ears": ears,
                    "observed_centroid_itd_seconds_right_minus_left": (
                        ears["right"]["centroid_frame"] - ears["left"]["centroid_frame"]
                    )
                    / rate,
                    "measured_area_ild_db_left_minus_right": 20
                    * math.log10(ears["left"]["amplitude_area"] / ears["right"]["amplitude_area"]),
                }
    report = {
        "contract": "spatial-static-impulse-observation-v1",
        "scene_id": digest(value),
        "pose_id": pose_id,
        "rate": rate,
        "probes": rows,
        "method": "Nonoverlapping180ms windows; actual positive impulse support, area and amplitude centroid.",
        "limitations": [
            "Centroid/area are controlled impulse diagnostics, not general-music ITD/ILD estimates.",
            "No acoustic SPL, pinna/head-shadow response or perceived-direction estimate.",
        ],
    }
    report["id"] = digest(report)
    return report
