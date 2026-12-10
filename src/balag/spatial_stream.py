"""Remote bounded canonical-history receiver filtering and complete-block reuse."""

from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path

from .errors import BalagError
from .project import digest
from .spatial_binaural import _guard
from .spatial_objects import paths
from .spatial_production_scene import control_intervals, checkpoint_intervals
from .spatial_trajectory import sample

INTERPOLATION = "output-time-linear-gain-weighted-fir-global-blocks-v1"
HISTORY = "complete-global-control-interval-plus-finite-source-history-v1"


class Sources:
    """Open immutable canonical stems, with bounded mono reads in declared order."""

    def __init__(self, files, scene, binding):
        _guard()
        self.files, self.scene, self.binding = files, scene, binding

    def mono(self, source, first, last):
        import numpy as np

        result = np.zeros(last - first, dtype=np.float64)
        for track in source["signal"]["tracks"]:
            stream = self.files["stem-" + track + ".wav"]
            stream.seek(first)
            data = stream.read(last - first, dtype="float64", always_2d=True)
            if (data.shape != (last - first, 2) or not np.isfinite(data).all()
                    or not np.array_equal(data[:, 0], data[:, 1])):
                raise BalagError("Received source slice is not actual finite identical stereo.")
            result += data[:, 0]
        return result


@contextmanager
def source_files(job, scene):
    _guard()
    if scene.get("schema_version") == 6:
        from .spatial_projection_audio import source_files as projection_files
        with projection_files(job, scene) as sources:
            yield sources
        return
    import numpy as np
    import soundfile as sf
    from . import jobs
    from .job_worker import _receipt_files

    files, snapshots = {}, {}
    try:
        with jobs._locked(job) as root:
            request = jobs._request(root)
            state = jobs._inspect(root, request)
            frames = round(scene["duration_seconds"] * 48000)
            if (not state["implementation_matches"] or "render" not in state["verified_stages"]
                    or request["selection"]["solo"] or not request["selection"]["stems"]
                    or request["source_id"] != scene["sources"][0]["signal"]["source_id"]
                    or request["geometry"] != {"sample_rate": 48000, "channels": 2, "frames": frames}):
                raise BalagError("Streaming receiver requires matching full canonical source stems.")
            inputs = _receipt_files(root, request, "render")
            expected = {"stem-" + t + ".wav" for s in scene["sources"] for t in s["signal"]["tracks"]}
            if expected != {n for n in inputs if n.startswith("stem-")}:
                raise BalagError("Production objects must partition every canonical stem.")
            receipts = state["verified_stages"]["render"]["files"]
            for name in sorted(expected):
                stream = sf.SoundFile(inputs[name])
                files[name] = stream
                snapshots[name] = inputs[name].stat()
                if stream.samplerate != 48000 or stream.channels != 2 or stream.frames != frames:
                    raise BalagError("Canonical source stem has a different rate/channel/frame geometry.")
                for block in stream.blocks(blocksize=65536, dtype="float64", always_2d=True):
                    if not np.isfinite(block).all() or not np.array_equal(block[:, 0], block[:, 1]):
                        raise BalagError("Production object policy requires actual finite identical stereo throughout.")
            binding = {"job_id": request["job_id"], "source_id": request["source_id"],
                       "render_receipt_id": state["verified_stages"]["render"]["receipt_id"],
                       "stem_files": {name: receipts[name] for name in sorted(expected)}}
            yield Sources(files, scene, binding)
            for name, before in snapshots.items():
                after = inputs[name].stat()
                if any(getattr(before, k) != getattr(after, k) for k in
                       ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink")):
                    raise BalagError("Canonical source changed during receiver work; no result may be published.")
    finally:
        for stream in files.values():
            stream.close()


class Kernels:
    def __init__(self, receiver):
        self.receiver, self.cache = receiver, OrderedDict()

    def at(self, source, pose, frame):
        import numpy as np

        if "logical_source" in source:
            from .spatial_projection_scene import emitter_at
            sampled = emitter_at(source, frame)
        else:
            sampled = sample(source, frame)
        path = paths(sampled, sample(pose, frame))
        key = tuple(path["head_direction_unit"])
        if key not in self.cache:
            value = self.receiver.filter(list(key))
            if value["delays_seconds"] != [0, 0]:
                raise BalagError("Streaming measured-head filtering requires explicit zero dataset delay.")
            self.cache[key] = {"coefficients": np.asarray(value["coefficients"], dtype="<f4"),
                               "id": value["id"], "query_position_m": value["query_position_m"]}
            if len(self.cache) > 128:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key], path


def render_interval(scene, pose, sources, kernels, first_frame, last_frame):
    """Same full global DSP intervals before slicing, independent of checkpoints."""
    _guard()
    import numpy as np
    from scipy.signal import oaconvolve
    from .spatial_stream_metrics import measure

    if not 1 <= last_frame - first_frame <= 96000:
        raise BalagError("Streaming DSP work is bounded to one two-second output block.")
    intervals = control_intervals(scene, first_frame=first_frame, last_frame=last_frame)
    result = np.zeros((last_frame - first_frame, 2), dtype=np.float64)
    source_stats, trace = {}, hashlib.sha256()
    for source in scene["sources"]:
        contribution = np.zeros_like(result)
        if scene.get("schema_version") == 6:
            from .spatial_projection_scene import emitters
            channels = emitters(source)
        else:
            channels = [source]
        for emitter_index, emitter in enumerate(channels):
            for interval in intervals:
                start, next_frame = interval["control_frames"]
                end = interval["work_frames"][1]
                endpoints = [kernels.at(emitter, pose, f) for f in (start, next_frame)]
                length = len(endpoints[0][0]["coefficients"][0])
                history = max(0, start - length + 1)
                mono = sources.mono(emitter, history, end)
                alpha = np.arange(end - start, dtype=np.float64) / (next_frame - start)
                left, right = interval["output_frames"]
                for ear in range(2):
                    signals = [oaconvolve(mono, k["coefficients"][ear].astype(np.float64) * p["distance_gain"], mode="full")
                               [start - history:end - history] for k, p in endpoints]
                    values = signals[0] * (1 - alpha) + signals[1] * alpha
                    if emitter_index == 0:
                        contribution[left - first_frame:right - first_frame, ear] = values[left - start:right - start]
                    else:
                        contribution[left - first_frame:right - first_frame, ear] += values[left - start:right - start]
                row = {"source_id": source["id"], "control_frames": [start, next_frame], "history_frames": [history, end],
                       "endpoints": [{"filter_id": k["id"], "query_position_m": k["query_position_m"],
                                      "distance_gain": p["distance_gain"]} for k, p in endpoints]}
                if scene.get("schema_version") == 6:
                    row.update(emitter_id=emitter["id"], matrix=emitter["matrix"], local_offset_m=emitter["local_offset_m"])
                trace.update((json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode())
        result += contribution
        source_stats[source["id"]] = measure(contribution, first_frame)
    if not np.isfinite(result).all():
        raise BalagError("Non-finite streaming receiver result.")
    rounded = result.astype(np.float32)
    return rounded, {"mix": measure(rounded, first_frame), "sources": source_stats,
                     "kernel_trace_sha256": trace.hexdigest(), "global_control_intervals": len(intervals)}


def tail_bounds(scene, pose, sources, kernels):
    _guard()
    import numpy as np

    frames = round(scene["duration_seconds"] * 48000)
    result = {}
    for source in scene["sources"]:
        if scene.get("schema_version") == 6:
            from .spatial_projection_scene import emitters
            channels = emitters(source)
        else:
            channels = [source]
        bounds = []
        for emitter in channels:
            kernel, path = kernels.at(emitter, pose, frames - 1)
            coefficients = kernel["coefficients"].astype(np.float64)
            mono = sources.mono(emitter, max(0, frames - coefficients.shape[1] + 1), frames)
            bounds.append(float(np.max(np.abs(mono))) * float(np.max(np.sum(np.abs(coefficients), axis=1))) * path["distance_gain"])
        result[source["id"]] = sum(bounds)
    if sum(result.values()) > 1e-7:
        raise BalagError("Held-final-kernel tail cannot be bounded below1e-7; reserve a longer source tail.")
    return result


def assemble(blocks, output, frames):
    """Copy only deterministic verified block PCM; no numerical/audio imports."""
    from .spatial_stream_wave import header

    expected, pcm_sha = 0, hashlib.sha256()
    with Path(output).open("xb") as destination:
        destination.write(header(frames))
        for paths_, receipt in blocks:
            first, last = receipt["file_frames"]
            if first != expected:
                raise BalagError("Receiver assembly has a missing/overlapping block.")
            h, count = hashlib.sha256(), 0
            with paths_["audio"].open("rb") as source:
                if source.read(56) != header(last - first):
                    raise BalagError("Receiver block header differs from the deterministic float32 layout.")
                while block := source.read(1024**2):
                    count += len(block)
                    if count > (last - first) * 8:
                        raise BalagError("Receiver block PCM exceeds its frame interval.")
                    h.update(block)
                    pcm_sha.update(block)
                    destination.write(block)
            if count != (last - first) * 8 or h.hexdigest() != receipt["pcm_sha256"]:
                raise BalagError("Receiver block PCM changed during assembly.")
            expected = last
        if expected != frames:
            raise BalagError("Receiver assembly does not cover the full canonical output.")
    return pcm_sha.hexdigest()


def render_pose(scene, pose_id, job, sofa_path, output, *, stop_after_blocks=None):
    _guard()
    from . import jobs, spatial_job_cache as cache
    from .spatial_job_blocks import PoseBlocks, POLICY
    from .spatial_job_worker import PauseAfterSpatialCache
    from .spatial_sofa import SofaFilters
    from .spatial_static import _wave
    from .spatial_stream_metrics import combine, display_windows

    output = Path(output)
    pose = next((p for p in scene["poses"] if p["id"] == pose_id), None)
    if pose is None:
        raise BalagError("Unknown production receiver pose.")
    root = Path(job)
    request = jobs._request(root)
    if scene != request.get("spatial", {}).get("scene") or scene.get("schema_version") not in (5, 6):
        raise BalagError("Streaming block work must match the immutable production scene request exactly.")
    if output.exists() or output.is_symlink() or output.with_suffix(".receipt.json").exists():
        raise BalagError("Streaming receiver output and receipt must be new files.")
    generation, binding, _, resolution = cache.state(root, request)
    frames = request["geometry"]["frames"]
    retained, executed, reused = [], [], []
    with source_files(root, scene) as sources, SofaFilters(sofa_path, 48000) as receiver:
        if receiver.metadata != resolution["receiver_runtime"]:
            raise BalagError("Receiver runtime changed from its first resolved block cache.")
        kernels = Kernels(receiver)
        tail = tail_bounds(scene, pose, sources, kernels)
        checkpoint = PoseBlocks(generation, binding, request, pose_id)
        checkpoints = checkpoint_intervals(scene)
        for item in checkpoints:
            interval = item["checkpoint_frames"]
            hit = checkpoint.hit(interval)
            if hit is not None:
                paths_, receipt = hit
                reused.append(interval)
                from .progress import emit
                emit("receiver-block", "cache_hit", item=pose_id,
                     current=len(retained) + 1, total=len(checkpoints))
            else:
                paths_ = checkpoint.new_paths(interval)
                values, statistics = render_interval(scene, pose, sources, kernels, *interval)
                pcm = _wave(paths_["audio"], values, 48000)
                receipt = {"contract": "spatial-receiver-block-v1", "binding_id": binding["binding_id"],
                    "spatial_id": request["spatial"]["spatial_id"], "scene_id": request["spatial"]["scene_id"],
                    "pose_id": pose_id, "pose": pose, "file_frames": interval, "block_policy": POLICY,
                    "control_quantum_frames": scene["control_quantum_frames"],
                    "source_render_receipt_id": binding["source_render_receipt_id"],
                    "resolution_id": binding["resolution_id"], "sample_rate": 48000, "channels": 2,
                    "pcm_sha256": pcm, "file_sha256": jobs._hash_file(paths_["audio"])["sha256"],
                    "kernel_interpolation": INTERPOLATION, "history_policy": HISTORY, "statistics": statistics}
                receipt["id"] = digest(receipt)
                with paths_["receipt"].open("x") as stream:
                    stream.write(jobs._json(receipt).decode())
                checkpoint.publish(interval, paths_)
                executed.append(interval)
                from .progress import emit
                emit("receiver-block", "complete", item=pose_id,
                     current=len(retained) + 1, total=len(checkpoints))
                if stop_after_blocks is not None and len(executed) >= stop_after_blocks:
                    raise PauseAfterSpatialCache()
            retained.append((paths_, receipt))
        pcm = assemble(retained, output, frames)
        record = {"contract": "spatial-production-render-v1", "implementation": request["spatial"]["implementation"],
                  "scene_id": request["spatial"]["scene_id"], "pose_id": pose_id, "pose": pose,
                  "job": sources.binding, "receiver": scene["receiver"], "filter_metadata": receiver.metadata,
                  "sample_rate": 48000, "channels": 2, "full_frames": frames, "file_frames": [0, frames],
                  "pcm_sha256": pcm, "file_sha256": jobs._hash_file(output)["sha256"],
                  "control_quantum_frames": scene["control_quantum_frames"], "kernel_interpolation": INTERPOLATION,
                  "history_policy": HISTORY, "block_policy": POLICY,
                  "blocks": {"executed": len(executed), "reused": len(reused),
                             "receipts_sha256": digest([r["id"] for _, r in retained])},
                  "sources": {s["id"]: _source_record(scene, s, sources, tail[s["id"]],
                      combine([r["statistics"]["sources"][s["id"]] for _, r in retained], expected_frames=[0, frames]))
                      for s in scene["sources"]},
                  "observed": combine([r["statistics"]["mix"] for _, r in retained], expected_frames=[0, frames]),
                  "windows": display_windows([r["statistics"]["mix"] for _, r in retained]),
                  "scope": "Bounded output-time measured-head FIR with canonical history; no room/flight-time, Doppler, personalized hearing or Atmos claim."}
    record["id"] = digest(record)
    with output.with_suffix(".receipt.json").open("xb") as stream:
        stream.write(jobs._json(record))
    return record


def _source_record(scene, source, inputs, tail, observed):
    if scene["schema_version"] == 6:
        from .spatial_projection_scene import mapping
        return {"signal": source["signal"], "projection": source["projection"], "emitter_mapping": mapping(source),
                "projection_input": inputs.projections[source["id"]],
                "held_final_kernel_tail_peak_bound": tail, "observed": observed}
    return {"tracks": source["signal"]["tracks"], "held_final_kernel_tail_peak_bound": tail, "observed": observed}
