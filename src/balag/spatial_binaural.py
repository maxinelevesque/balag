"""Remote-only static measured-head decode of verified ordinary job stems."""

import hashlib
import json
import os
from pathlib import Path

from .errors import BalagError
from .project import digest
from .spatial_objects import normalize, paths


def identity():
    names = ("spatial_geometry.py", "spatial_objects.py", "spatial_sofa.py",
             "spatial_static.py", "spatial_binaural.py")
    files = {n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names}
    return {"contract": "spatial-binaural-implementation-v1", "files_sha256": files, "id": digest(files)}


def _guard():
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise BalagError("Binaural rendering is remote-worker-only; no local audio was started.")
    from .runtime import require_memory, limit_threads

    require_memory()
    limit_threads()


def observe(values, rate):
    """Actual received digital levels; no perceptual or physical SPL inference."""
    _guard()
    import numpy as np

    rms = np.sqrt(np.mean(values ** 2, axis=0))
    peak = np.max(np.abs(values), axis=0)
    spectrum = np.fft.rfft(values, axis=0)
    power = np.abs(spectrum) ** 2
    weights = np.full(len(power), 2.0)
    weights[0] = 1
    if len(values) % 2 == 0:
        weights[-1] = 1
    power *= weights[:, None] / len(values) ** 2
    hz = np.fft.rfftfreq(len(values), 1 / rate)
    bands = []
    edges = [0, 200, 1000, 5000, rate / 2]
    for index, (lo, hi) in enumerate(zip(edges, edges[1:])):
        mask = (hz >= lo) & ((hz <= hi) if index == 3 else (hz < hi))
        energy = np.sum(power[mask], axis=0)
        eligible = bool(np.all(energy > 1e-18))
        bands.append({
            "hz": [lo, hi], "ear_rms": np.sqrt(energy).tolist(),
            "rms_balance_db_left_minus_right": float(10 * np.log10(energy[0] / energy[1]))
            if eligible else None,
            "balance_valid": eligible,
            "unavailable_reason": None if eligible else "one-or-both-ears-below-energy-floor",
        })
    return {
        "contract": "received-digital-ear-levels-v1",
        "ear_rms": rms.tolist(), "ear_sample_peak": peak.tolist(),
        "bands": bands,
        "band_method": "Whole-record rectangular FFT; one-sided Parseval energy, exact disjoint bin masks.",
        "scope": "Digital ear level/spectrum balance, not general-music ITD, acoustic SPL or perceived direction.",
    }


def convolve_ears(mono, filters, gain):
    """Full linear FIR history before any output crop; no hidden filter shaping."""
    _guard()
    import numpy as np
    from scipy.signal import oaconvolve

    if filters["delays_seconds"] != [0, 0]:
        raise BalagError("This initial measured-head path requires explicit zero dataset delay.")
    coefficients = np.asarray(filters["coefficients"], dtype=np.float64)
    if (coefficients.ndim != 2 or coefficients.shape != (2, filters["frames"])
            or not np.isfinite(coefficients).all() or not np.isfinite(mono).all()):
        raise BalagError("Invalid finite source/filter geometry.")
    return np.stack([oaconvolve(mono, h, mode="full") * gain for h in coefficients], axis=1)


def render_pose(scene, pose_id, job, sofa_path, output, *, first_frame=0, last_frame=None):
    _guard()
    value = normalize(scene)
    pose = next((p for p in value["poses"] if p["id"] == pose_id), None)
    if pose is None:
        raise BalagError("Unknown measured-head pose.")
    rate = value["sample_rate"]
    frames = round(value["duration_seconds"] * rate)
    last_frame = frames if last_frame is None else last_frame
    if (type(first_frame) is not int or type(last_frame) is not int
            or not 0 <= first_frame < last_frame <= frames):
        raise BalagError("Binaural crop requires an explicit nonempty frame interval.")
    output = Path(output)
    if output.exists() or output.is_symlink() or output.with_suffix(".receipt.json").exists():
        raise BalagError("Binaural output/receipt must be new files.")
    from . import jobs
    from .job_worker import _receipt_files
    from .runtime import audio_job
    from .spatial_sofa import SofaFilters
    from .spatial_static import _wave

    with audio_job():
        import numpy as np
        import soundfile as sf

        with jobs._locked(job) as root:
            request = jobs._request(root)
            state = jobs._inspect(root, request)
            if (not state["implementation_matches"] or "render" not in state["verified_stages"] or request["selection"]["solo"]
                    or not request["selection"]["stems"]
                    or request["source_id"] != value["sources"][0]["signal"]["source_id"]
                    or request["geometry"] != {"sample_rate": rate, "channels": 2, "frames": frames}):
                raise BalagError("Spatial scene requires matching verified full-source stereo stems.")
            inputs = _receipt_files(root, request, "render")
            expected = {"stem-" + t + ".wav" for s in value["sources"] for t in s["signal"]["tracks"]}
            if expected != {n for n in inputs if n.startswith("stem-")}:
                raise BalagError("Spatial objects must partition all canonical source stems exactly.")
            arrays, bindings = {}, {}
            for name in sorted(expected):
                raw, actual_rate = sf.read(inputs[name], dtype="float64", always_2d=True)
                if (actual_rate != rate or raw.shape != (frames, 2)
                        or not np.isfinite(raw).all() or not np.array_equal(raw[:, 0], raw[:, 1])):
                    raise BalagError("Object channel policy requires actual finite identical stereo channels.")
                arrays[name] = raw[:, 0].copy()
                bindings[name] = jobs._hash_file(inputs[name])
            job_binding = {
                "job_id": request["job_id"], "source_id": request["source_id"],
                "render_receipt_id": state["verified_stages"]["render"]["receipt_id"],
                "stem_files": bindings,
            }
        decoded, source_rows = [], {}
        with SofaFilters(sofa_path, rate) as receiver:
            metadata = receiver.metadata
            for source in value["sources"]:
                path = paths(source, pose)
                filters = receiver.filter(path["head_direction_unit"])
                mono = np.zeros(frames, dtype=np.float64)
                for track in source["signal"]["tracks"]:
                    mono += arrays["stem-" + track + ".wav"]
                result = convolve_ears(mono, filters, path["distance_gain"])
                decoded.append(result)
                source_rows[source["id"]] = {
                    "tracks": source["signal"]["tracks"], "path": path, "filter": filters,
                    "source_f64_pcm_sha256": hashlib.sha256(mono.astype("<f8").tobytes()).hexdigest(),
                    "observed": observe(result[:frames], rate),
                }
        result = np.sum(decoded, axis=0)
        if not np.isfinite(result).all():
            raise BalagError("Non-finite measured-head output.")
        tail_peak = float(np.max(np.abs(result[frames:])))
        if tail_peak > 1e-7:
            raise BalagError("Measured-head tail would be truncated; reserve a longer source tail.")
        cropped = result[first_frame:last_frame].astype(np.float32)
        observation = observe(cropped.astype(np.float64), rate)
        pcm_id = _wave(output, cropped, rate)
    record = {
        "contract": "spatial-binaural-render-v1", "scene_id": digest(value),
        "implementation": identity(), "job": job_binding,
        "pose_id": pose_id, "pose": pose, "receiver": value["receiver"],
        "filter_metadata": metadata, "sources": source_rows,
        "sample_rate": rate, "channels": 2, "full_frames": frames,
        "file_frames": [first_frame, last_frame], "dropped_tail_sample_peak": tail_peak,
        "pcm_sha256": pcm_id, "file_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "observed": observation,
        "scope": "Static far-field mannequin HRTF, inverse-distance gain, measurement-window timing; no room/flight-time, personalized hearing or Atmos claim.",
    }
    record["id"] = digest(record)
    with output.with_suffix(".receipt.json").open("x") as stream:
        stream.write(json.dumps(record, indent=2, allow_nan=False) + "\n")
    return record
