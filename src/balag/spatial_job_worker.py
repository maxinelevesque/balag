"""Remote receiver derivatives inside the ordinary audition stage.

The initial production candidate reuses the qualified short static renderer.
Only a complete pose (PCM, measurements, receipt and MP3) is a checkpoint.
"""

import os
import shutil

from .errors import BalagError
from .project import digest


class PauseAfterSpatialCache(Exception):
    """A completed receiver pose is durable; audition is still unpublished."""


def _write(path, row):
    from .jobs import _json

    with path.open("xb") as stream:
        stream.write(_json(row))


def _analysis(path, output, request, pose_id, gain_db):
    from .analysis import analyze_file
    from .jobs import _hash_file

    metrics = analyze_file(path)
    metrics.pop("path", None)
    row = {"contract": "spatial-job-ear-analysis-v1", "spatial_id": request["spatial"]["spatial_id"],
           "pose_id": pose_id, "gain_db": gain_db, "source_wav_sha256": _hash_file(path)["sha256"],
           "metrics": metrics, "scope": "Actual digital ear signal; no SPL, localization or preference claim."}
    _write(output, {**row, "id": digest(row)})


def augment(root, request, output, files, runtime, *, stop_after_spatial_cache=None):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise BalagError("Spatial production execution is remote-worker-only; no local DSP was started.")
    from .runtime import require_memory, limit_threads, audio_job, run_audio, executable

    require_memory()
    limit_threads()
    from . import jobs, job_spatial, spatial_job_cache as cache
    from .spatial_binaural import render_pose
    from .spatial_sofa import SofaFilters

    if request["spatial"]["implementation"] != job_spatial.implementation():
        raise BalagError("Receiver implementation is stale; use its pinned worker or a new job.")
    job_spatial.return_budget(root, request)
    source = jobs._stage(root, "render", request, None)
    if source is None or source["runtime"] != runtime:
        raise BalagError("Receiver needs the current runtime's verified canonical source stage.")
    scene = request["spatial"]["scene"]
    sofa = root / job_spatial.input_names()[0]
    with audio_job():
        with SofaFilters(sofa, scene["sample_rate"]) as receiver:
            receiver_runtime = receiver.metadata
        cache.open_cache(root, request, source["receipt_id"], runtime, receiver_runtime)
        executed, reused, rows = [], [], {}
        reused_responses, generated_responses = [], []
        remaining_blocks = stop_after_spatial_cache
        for pose in scene["poses"]:
            pose_id = pose["id"]
            paths = cache.hit(root, request, pose_id)
            if paths is not None and scene["schema_version"] == 4:
                from .spatial_room_job import response_runtime
                from .bounded_io import read_json
                if read_json(paths["receipt"], 512 * 1024).get("response_runtime") != response_runtime():
                    paths = None  # Retain old files; a different actual response runtime is not a hit.
            if paths is not None:
                reused.append(pose_id)
            else:
                paths = cache.new_paths(root, request, pose_id)
                if scene["schema_version"] in (5, 6):
                    from .spatial_stream import render_pose as stream_pose
                    receipt = stream_pose(scene, pose_id, root, sofa, paths["audio"], stop_after_blocks=remaining_blocks)
                    if remaining_blocks is not None:
                        remaining_blocks -= receipt["blocks"]["executed"]
                elif scene["schema_version"] == 4:
                    from .spatial_room_job import render_pose as room_pose, response_runtime
                    from .spatial_room_seed import hit as seed_hit
                    seed = seed_hit(root, request, pose_id, runtime=response_runtime(), metadata=receiver_runtime)
                    room_pose(scene, pose_id, root, sofa, paths, response_bundle=seed)
                    (reused_responses if seed is not None else generated_responses).append(pose_id)
                else:
                    render_pose(scene, pose_id, root, sofa, paths["audio"])
                _analysis(paths["audio"], paths["analysis"], request, pose_id, 0)
                from .spatial_stream_wave import gain
                gain(paths["audio"], paths["gain_audio"], request["geometry"]["frames"])
                _analysis(paths["gain_audio"], paths["gain_analysis"], request, pose_id, 24)
                run_audio([executable("ffmpeg"), "-v", "error", "-nostdin", "-threads", "1",
                           "-i", str(paths["gain_audio"]), "-map_metadata", "-1", "-c:a", "libmp3lame",
                           "-b:a", "192k", "-ar", "48000", str(paths["mp3"])], timeout=300)
                cache.publish(root, request, pose_id, paths)
                executed.append(pose_id)
                from .progress import emit
                emit("receiver-pose", "complete", item=pose_id, current=len(rows) + 1, total=len(scene["poses"]))
                if scene["schema_version"] not in (5, 6) and stop_after_spatial_cache is not None and len(executed) >= stop_after_spatial_cache:
                    raise PauseAfterSpatialCache()
            if pose_id in reused:
                from .progress import emit
                emit("receiver-pose", "cache_hit", item=pose_id, current=len(rows) + 1, total=len(scene["poses"]))
            rows[pose_id] = paths
    manifest = {"contract": "spatial-job-artifacts-v1", "job_id": request["job_id"],
                "spatial_id": request["spatial"]["spatial_id"], "scene_id": request["spatial"]["scene_id"],
                "implementation": request["spatial"]["implementation"],
                "source_render_receipt_id": source["receipt_id"], "source_runtime": runtime,
                "receiver_runtime": receiver_runtime, "geometry": request["geometry"],
                "source_policy": request["spatial"]["source_policy"],
                "receiver_clock": request["spatial"]["receiver_clock"],
                "channel_labels": ["left-ear", "right-ear"], "common_audition_gain_db": 24,
                "canonical_files": {name: jobs._hash_file(path) for name, path in files.items()},
                "poses": {}, "scope": "Reference binaural music and digital measurements; no Atmos or personalized hearing claim."}
    for pose_id, paths in rows.items():
        manifest["poses"][pose_id] = {}
        for role, source_path in paths.items():
            name = "spatial-" + pose_id + cache.pose_suffixes(request)[role]
            target = output / name
            shutil.copyfile(source_path, target)
            files[name] = target
            manifest["poses"][pose_id][role] = {"file": name, **jobs._hash_file(target)}
    _write(output / "spatial-scene.json", scene)
    manifest["scene_file"] = {"file": "spatial-scene.json", **jobs._hash_file(output / "spatial-scene.json")}
    _write(output / "spatial-manifest.json", {**manifest, "id": digest(manifest)})
    files.update({name: output / name for name in ("spatial-scene.json", "spatial-manifest.json")})
    return {"executed_poses": executed, "reused_poses": reused,
            "receiver_runtime_id": receiver_runtime["id"],
            **({"reused_response_poses": reused_responses, "generated_response_poses": generated_responses}
               if scene["schema_version"] == 4 else {})}
