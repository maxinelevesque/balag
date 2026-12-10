"""Remote job-stem convolution with bound model-generated directional room IRs."""

import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys

from .errors import BalagError
from .project import digest
from .spatial_binaural import _guard, observe
from .spatial_room_response import identity as response_identity, response_key
from .spatial_room_scene import PROBE_AMPLITUDE, normalize


def identity():
    names = ("spatial_room_render.py", "spatial_motion.py")
    files = {n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names}
    value = {"response_implementation": response_identity(), "files_sha256": files}
    return {"contract": "early-room-music-implementation-v1", **value, "id": digest(value)}


def _response(path, scene_id, source_id, pose_id):
    from . import jobs
    from .bounded_io import read_json

    import numpy as np
    import soundfile as sf

    path = Path(path)
    record = read_json(path.with_suffix(".receipt.json"), 512 * 1024)
    if (record.get("contract") != "spatial-early-room-response-v1"
            or record.get("id") != digest({k: v for k, v in record.items() if k != "id"})
            or record.get("response_id") != response_key(record)
            or record.get("implementation") != response_identity()
            or record.get("scene_id") != scene_id or record.get("source_id") != source_id
            or record.get("pose_id") != pose_id or record.get("receiver_kind") != "measured_head"
            or record.get("impulse_amplitude") != PROBE_AMPLITUDE
            or record.get("sample_rate") != 48000 or record.get("frames") != 14400
            or not record.get("observed", {}).get("complete_response")):
        raise BalagError("Room music requires a matching complete model-generated measured-head response.")
    before = jobs._hash_file(path)
    if before["sha256"] != record["file_sha256"]:
        raise BalagError("Room impulse response bytes differ from the receipt.")
    raw, rate = sf.read(path, dtype="float32", always_2d=True)
    if rate != 48000 or raw.shape != (14400, 2) or not np.isfinite(raw).all():
        raise BalagError("Room response PCM geometry is invalid.")
    if (hashlib.sha256(raw.astype("<f4").tobytes()).hexdigest() != record["pcm_sha256"]
            or jobs._hash_file(path) != before):
        raise BalagError("Room response PCM changed or differs from its receipt.")
    return raw.astype(np.float64) / PROBE_AMPLITUDE, {
        "id": record["id"], "response_id": record["response_id"], "wav_sha256": record["file_sha256"],
        "pcm_sha256": record["pcm_sha256"], "scene_id": scene_id,
        "source_id": source_id, "pose_id": pose_id, "receiver_kind": "measured_head",
        "role": "model-generated-directional-room-response",
        "probe_amplitude_divisor": PROBE_AMPLITUDE,
    }


def render_music(scene, pose_id, job, responses, output, *, first_frame=0, last_frame=None):
    _guard()
    value = normalize(scene)
    pose = next((p for p in value["poses"] if p["id"] == pose_id), None)
    if pose is None or set(responses) != {s["id"] for s in value["sources"]}:
        raise BalagError("Room music needs one matching response per scene object and a known pose.")
    rate = value["sample_rate"]
    frames = round(rate * value["duration_seconds"])
    last_frame = frames if last_frame is None else last_frame
    if (type(first_frame) is not int or type(last_frame) is not int
            or not 0 <= first_frame < last_frame <= frames):
        raise BalagError("Room music crop requires a nonempty explicit frame interval.")
    output = Path(output)
    receipt_path = output.with_suffix(".receipt.json")
    if any(p.exists() or p.is_symlink() for p in (output, receipt_path)):
        raise BalagError("Room music output/receipt must be new.")
    from .runtime import audio_job
    from .spatial_motion import _sources
    from .spatial_static import _wave

    with audio_job():
        import numpy as np
        from scipy.signal import oaconvolve

        arrays, binding = _sources(job, value)
        result = np.zeros((frames + 14399, 2), dtype=np.float64)
        source_rows = {}
        for source in value["sources"]:
            mono = np.zeros(frames, dtype=np.float64)
            for track in source["signal"]["tracks"]:
                mono += arrays["stem-" + track + ".wav"]
            kernel, response = _response(responses[source["id"]], digest(value), source["id"], pose_id)
            contribution = np.stack([oaconvolve(mono, kernel[:, ear], mode="full") for ear in range(2)], axis=1)
            result += contribution
            source_rows[source["id"]] = {
                "tracks": source["signal"]["tracks"], "response": response,
                "source_f64_pcm_sha256": hashlib.sha256(mono.astype("<f8").tobytes()).hexdigest(),
                "observed": observe(contribution[first_frame:last_frame], rate),
            }
        if not np.isfinite(result).all():
            raise BalagError("Non-finite early-room musical ear output.")
        tail = float(np.max(np.abs(result[frames:])))
        if tail > 1e-7:
            raise BalagError("Musical room response would truncate a nonquiet tail.")
        cropped = result[first_frame:last_frame].astype(np.float32)
        observed = observe(cropped.astype(np.float64), rate)
        pcm = _wave(output, cropped, rate)
    record = {
        "contract": "spatial-early-room-music-v1", "implementation": identity(),
        "scene_id": digest(value), "pose_id": pose_id, "pose": pose, "room": value["room"],
        "receiver": value["receiver"], "job": binding, "sources": source_rows,
        "sample_rate": rate, "channels": 2, "full_frames": frames,
        "file_frames": [first_frame, last_frame], "observed": observed,
        "dropped_tail_sample_peak": tail, "pcm_sha256": pcm,
        "file_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "runtime": {"python": sys.version, "libraries": {n: importlib.metadata.version(n) for n in ("numpy", "scipy")}},
        "scope": "Static first-order directional room decode, actual canonical stems, full IR history then crop. No moving-room/Doppler, diffuse decay, calibrated SPL or Atmos claim.",
    }
    record["id"] = digest(record)
    with receipt_path.open("x") as stream:
        stream.write(json.dumps(record, indent=2, allow_nan=False) + "\n")
    return record
