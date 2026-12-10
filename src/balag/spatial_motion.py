"""Remote output-time interpolated measured-head FIRs with global crop history."""

import hashlib
import json
from pathlib import Path

from .errors import BalagError
from .project import digest
from .spatial_binaural import _guard, observe
from .spatial_objects import paths
from .spatial_trajectory import control_frames, normalize, sample


def identity():
    names = ("spatial_motion.py", "spatial_trajectory.py", "spatial_binaural.py",
             "spatial_objects.py", "spatial_geometry.py", "spatial_sofa.py", "spatial_static.py")
    files = {n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names}
    return {"contract": "spatial-motion-implementation-v1", "files_sha256": files, "id": digest(files)}


def interpolate_fir(mono, controls, coefficients, gains, *, first_frame=0, last_frame=None):
    """Compute identical global blocks for a full output or mid-block crop.

    Endpoint kernels include distance gain. This is an output-time LTV filter,
    not a Doppler/retarded-time acoustic solver.
    """
    _guard()
    import numpy as np
    from scipy.signal import oaconvolve

    frames = len(mono)
    last_frame = frames if last_frame is None else last_frame
    if (type(first_frame) is not int or type(last_frame) is not int
            or not 0 <= first_frame < last_frame <= frames
            or controls[0] != 0 or controls[-1] != frames - 1
            or any(type(f) is not int for f in controls)
            or any(a >= b for a, b in zip(controls, controls[1:]))
            or coefficients.ndim != 3 or coefficients.shape[:2] != (len(controls), 2)
            or not 1 <= coefficients.shape[2] <= 4096 or len(gains) != len(controls)
            or not np.isfinite(mono).all() or not np.isfinite(coefficients).all()
            or not np.isfinite(gains).all()):
        raise BalagError("Invalid bounded time-varying filter geometry.")
    result = np.zeros((last_frame - first_frame, 2), dtype=np.float64)
    length = coefficients.shape[2]
    for i, (start, next_frame) in enumerate(zip(controls, controls[1:])):
        end = next_frame + (1 if i == len(controls) - 2 else 0)
        if end <= first_frame or start >= last_frame:
            continue
        history = max(0, start - length + 1)
        chunk = mono[history:end]
        alpha = np.arange(end - start, dtype=np.float64) / (next_frame - start)
        left, right = max(first_frame, start), min(last_frame, end)
        for ear in range(2):
            kernels = [coefficients[j, ear].astype(np.float64) * gains[j] for j in (i, i + 1)]
            a, b = [oaconvolve(chunk, h, mode="full")[start - history:end - history] for h in kernels]
            values = a * (1 - alpha) + b * alpha
            result[left - first_frame:right - first_frame, ear] = values[left - start:right - start]
    return result


def _sources(job, scene):
    """Read a single verified immutable canonical generation while holding its lock."""
    import numpy as np
    import soundfile as sf
    from . import jobs
    from .job_worker import _receipt_files

    frames = round(scene["sample_rate"] * scene["duration_seconds"])
    with jobs._locked(job) as root:
        request = jobs._request(root)
        state = jobs._inspect(root, request)
        if (not state["implementation_matches"] or "render" not in state["verified_stages"]
                or request["selection"]["solo"] or not request["selection"]["stems"]
                or request["source_id"] != scene["sources"][0]["signal"]["source_id"]
                or request["geometry"] != {"sample_rate": 48000, "channels": 2, "frames": frames}):
            raise BalagError("Motion scene requires matching verified canonical job stems.")
        inputs = _receipt_files(root, request, "render")
        expected = {"stem-" + t + ".wav" for s in scene["sources"] for t in s["signal"]["tracks"]}
        if expected != {n for n in inputs if n.startswith("stem-")}:
            raise BalagError("Motion objects must partition all canonical source stems.")
        arrays, bindings = {}, {}
        for name in sorted(expected):
            values, rate = sf.read(inputs[name], dtype="float64", always_2d=True)
            if (rate != 48000 or values.shape != (frames, 2) or not np.isfinite(values).all()
                    or not np.array_equal(values[:, 0], values[:, 1])):
                raise BalagError("Motion channel policy requires actual finite identical stereo channels.")
            arrays[name] = values[:, 0].copy()
            bindings[name] = jobs._hash_file(inputs[name])
        return arrays, {"job_id": request["job_id"], "source_id": request["source_id"],
                        "render_receipt_id": state["verified_stages"]["render"]["receipt_id"],
                        "stem_files": bindings}


def render_motion(scene, pose_id, job, sofa_path, output, *, first_frame=0, last_frame=None):
    _guard()
    value = normalize(scene)
    pose = next((p for p in value["poses"] if p["id"] == pose_id), None)
    if pose is None:
        raise BalagError("Unknown moving receiver path.")
    rate = value["sample_rate"]
    frames = round(rate * value["duration_seconds"])
    last_frame = frames if last_frame is None else last_frame
    if (type(first_frame) is not int or type(last_frame) is not int
            or not 0 <= first_frame < last_frame <= frames):
        raise BalagError("Motion crop requires an explicit nonempty frame interval.")
    output = Path(output)
    receipt_path = output.with_suffix(".receipt.json")
    filter_root = output.with_suffix(".filters")
    if any(p.exists() or p.is_symlink() for p in (output, receipt_path, filter_root)):
        raise BalagError("Motion output, receipt and filter directory must be new.")
    from .runtime import audio_job
    from .spatial_sofa import SofaFilters
    from .spatial_static import _wave

    with audio_job():
        import numpy as np

        arrays, binding = _sources(job, value)
        controls = control_frames(value)
        result = np.zeros((last_frame - first_frame, 2), dtype=np.float64)
        filter_root.mkdir()
        source_rows = {}

        def file_row(path):
            return {"file": path.relative_to(output.parent).as_posix(),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size}

        with SofaFilters(sofa_path, rate) as receiver:
            metadata = receiver.metadata
            for source in value["sources"]:
                kernels = np.empty((len(controls), 2, receiver.frames), dtype="<f4")
                gains = np.empty(len(controls), dtype=np.float64)
                rows = []
                for index, frame in enumerate(controls):
                    path = paths(sample(source, frame), sample(pose, frame))
                    filters = receiver.filter(path["head_direction_unit"])
                    if filters["delays_seconds"] != [0, 0]:
                        raise BalagError("Initial motion renderer requires zero explicit dataset delay.")
                    kernels[index] = filters["coefficients"]
                    gains[index] = path["distance_gain"]
                    rows.append({"frame": frame, "path": path, "filter_id": filters["id"],
                                 "query_position_m": filters["query_position_m"]})
                kernel_path = filter_root / (source["id"] + ".f32")
                with kernel_path.open("xb") as stream:
                    stream.write(kernels.tobytes())
                indices = []
                for start in range(0, len(rows), 256):
                    part = filter_root / (source["id"] + f"-{start // 256:03d}.json")
                    text = json.dumps({"contract": "motion-filter-control-index-v1", "first_index": start,
                                       "controls": rows[start:start + 256]}, indent=2, allow_nan=False) + "\n"
                    if len(text.encode()) > 512 * 1024:
                        raise BalagError("Motion control index exceeds its512KiB part bound.")
                    with part.open("x") as stream:
                        stream.write(text)
                    indices.append(file_row(part))
                mono = np.zeros(frames, dtype=np.float64)
                for track in source["signal"]["tracks"]:
                    mono += arrays["stem-" + track + ".wav"]
                tail_bound = float(np.max(np.abs(mono[-receiver.frames + 1:]))) * float(
                    np.max(np.sum(np.abs(kernels[-1].astype(np.float64)), axis=1))) * gains[-1]
                if tail_bound > 1e-7:
                    raise BalagError("Source tail cannot bound a held-final-filter extension below1e−7.")
                contribution = interpolate_fir(mono, controls, kernels, gains,
                                               first_frame=first_frame, last_frame=last_frame)
                result += contribution
                source_rows[source["id"]] = {
                    "tracks": source["signal"]["tracks"],
                    "source_f64_pcm_sha256": hashlib.sha256(mono.astype("<f8").tobytes()).hexdigest(),
                    "kernel_bank": {**file_row(kernel_path), "shape": list(kernels.shape), "dtype": "little-endian-float32"},
                    "control_indices": indices, "held_final_kernel_tail_peak_bound": tail_bound,
                    "observed": observe(contribution, rate),
                }
        if not np.isfinite(result).all():
            raise BalagError("Non-finite moving ear output.")
        result = result.astype(np.float32)
        observation = observe(result.astype(np.float64), rate)
        windows = []
        for start in range(0, len(result), rate):
            end = min(start + rate, len(result))
            windows.append({"file_frames": [first_frame + start, first_frame + end],
                            "observed": observe(result[start:end].astype(np.float64), rate)})
        pcm_id = _wave(output, result, rate)
    record = {
        "contract": "spatial-motion-render-v1", "implementation": identity(),
        "scene_id": digest(value), "pose_id": pose_id, "pose": pose,
        "job": binding, "receiver": value["receiver"], "filter_metadata": metadata,
        "control_quantum_frames": value["control_quantum_frames"], "control_count": len(controls),
        "kernel_interpolation": "output-time-linear-gain-weighted-fir-global-blocks-v1",
        "geometry_validation": "Actual sampled control points only; not continuous path coverage.",
        "sources": source_rows, "sample_rate": rate, "channels": 2,
        "full_frames": frames, "file_frames": [first_frame, last_frame],
        "pcm_sha256": pcm_id, "file_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "observed": observation, "windows": windows,
        "scope": "Unwrapped Euler/position keys, static measured kernels interpolated in output time; no Doppler, physical flight time, room, device head tracking or Atmos claim.",
    }
    record["id"] = digest(record)
    with receipt_path.open("x") as stream:
        stream.write(json.dumps(record, indent=2, allow_nan=False) + "\n")
    return record
