"""Pure contracts for genuine processed track/whole-return outputs of ordinary jobs.

No rendering, spatial eligibility relaxation or post-master source separation.
The renderer already evaluates full project history before its selected crop.
"""

import hashlib
from pathlib import Path

from . import jobs
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import load
from .routing import routing_specs, BUS_STEM_STAGE
from .track_effects import STEM_STAGE

CONTRACT = "processed-source-outputs-v1"
MAX_HISTORY_FRAMES = 28800000
RESERVE_BYTES = 32 * 1024**2


def implementation():
    root = Path(__file__).parent
    files = {name: hashlib.sha256(read_regular(root / name, 2 * 1024**2)).hexdigest()
             for name in ("processed_source.py", "spatial_media.py", "bounded_io.py", "portable_render.py")}
    return {"files_sha256": files, "id": jobs.digest(files)}


def _bounded(value, maximum):
    if type(maximum) is not int or not 1024 <= maximum <= jobs.MAX_METADATA:
        raise BalagError("Processed output JSON budget must be1024..262144bytes.")
    if len(jobs._json(value)) > maximum:
        raise BalagError("Processed output report exceeds the requested JSON budget.")
    return value


def _plan(root, request, project):
    if request["implementation"] != jobs.implementation_identity():
        raise BalagError("Processed output planning requires its pinned source renderer implementation.")
    selection = request["selection"]
    if (project.config["schema_version"] < 8 or request["geometry"]["sample_rate"] != 48000
            or not selection["stems"] or selection["solo"] is not None):
        raise BalagError("Processed outputs require source8+,48kHz, all stems and no solo.")
    start, end = project.frame_bounds(*selection["bars"])
    history = round(project.duration_seconds * 48000)
    if not 0 <= start < end <= history <= MAX_HISTORY_FRAMES:
        raise BalagError("Processed output history exceeds the explicit600second contract.")
    routes = routing_specs(project)
    active = sorted({bus for sends in routes["sends"].values() for bus in sends})
    outputs = [{"id": "track:" + t["id"], "kind": "track", "member": t["id"],
                "file": "stem-" + t["id"] + ".wav", "stage": STEM_STAGE}
               for t in project.tracks]
    outputs += [{"id": "bus:" + name, "kind": "whole_shared_return", "member": name,
                 "file": "bus-" + name + ".wav", "stage": BUS_STEM_STAGE} for name in active]
    from .context import MAX_SOURCE_FILE
    # Source text may legitimately be empty (inline-note projects often have
    # an empty patterns.toml). Do not apply the nonempty artifact guard to it.
    inputs = sum(len(read_regular(root / "source" / n, MAX_SOURCE_FILE))
                 for n in request["source_files_sha256"])
    input_names = ["source/" + n for n in request.get("asset_files_sha256", {})]
    input_names += ["native/" + n for n in (request.get("native_dependency") or {}).get("files_sha256", {})]
    # _request already checks the source/native/asset closure; count real bytes.
    inputs += sum(jobs._hash_file(root / name)["bytes"] for name in set(input_names))
    count = len(outputs) + 1  # Includes the separate, final processed stereo mix.
    frames = end - start
    pcm = frames * 8 * count
    headers = count * 1024**2  # Same per-WAV upper bound as passive wave_info.
    total = inputs + pcm + headers + RESERVE_BYTES
    if (count + 1 > 128 or frames * 8 + 1024**2 > jobs.MAX_FILE
            or total > jobs.MAX_TOTAL):
        raise BalagError("Processed selected outputs exceed the existing file/stage/512MiB return bound.")
    value = {"contract": CONTRACT, "implementation": implementation(), "job_id": request["job_id"], "source_id": request["source_id"],
        "selection": selection, "geometry": request["geometry"],
        "clock": {"selected_original_frames": [start, end], "file_frames": [0, frames],
                  "original_frame_at_file_zero": start, "processing_history_frames": [0, history],
                  "history_policy": "full_project_processing_then_crop_render8_v1",
                  "tail_policy": routes["tail_policy"]},
        "outputs": outputs, "active_buses": active,
        "pre_master_sum": {"members": [v["id"] for v in outputs],
                           "stage": "post_master_gain_pre_master_effects",
                           "includes_final_master_effects": False,
                           "target_file_exported": False},
        "final_master_effects": project.config.get("master_effects", []),
        "budget": {"source_input_bytes": inputs, "selected_pcm_bytes": pcm,
                   "wave_header_allowance_bytes": headers, "reserve_bytes": RESERVE_BYTES,
                   "maximum_selected_return_bytes": total, "limit_bytes": jobs.MAX_TOTAL,
                   "full_clock_pcm_floor_bytes": history * 8 * count,
                   "scratch_scope": "Full-clock PCM floor only; not a scratch-space admission or render authorization."},
        "execution": "plan_only",
        "scope": "Whole processed tracks/returns with explicit original-clock window. New shared-return spatial routing/mastering remains separately unqualified."}
    return jobs._seal(value, "id")


def plan(directory, *, max_bytes=65536):
    with jobs._locked(directory) as root:
        request = jobs._request(root)
        return _bounded(_plan(root, request, load(root / "source")), max_bytes)


def inspect(directory, *, max_bytes=65536):
    """Bind actual portable render bytes and geometry; perform no PCM arithmetic."""
    from .spatial_media import wave_info

    with jobs._locked(directory) as root:
        request = jobs._request(root)
        project = load(root / "source")
        selected = _plan(root, request, project)
        receipt = jobs._stage(root, "render", request, None)
        if receipt is None:
            raise BalagError("Processed output inspection requires a verified ordinary render stage.")
        folder = root / "objects" / receipt["object"]
        portable = read_json(folder / "render.json", jobs.MAX_METADATA)
        from .portable_render import resolve
        portable = resolve(folder,portable,receipt["files"])
        renderer = portable.get("renderer", {})
        frames = request["geometry"]["frames"]
        if (portable.get("contract") != "audition-render-v1" or portable.get("source_id") != request["source_id"]
                or portable.get("exported_files") != sorted(n for n in receipt["files"] if n != "render.json")
                or renderer.get("project_hash") != request["source_id"]
                or renderer.get("source_schema_version") != project.config["schema_version"]
                or renderer.get("bars") != request["selection"]["bars"]
                or renderer.get("sample_rate") != 48000 or renderer.get("frames") != frames
                or renderer.get("stem_stage") != STEM_STAGE or renderer.get("bus_stem_stage") != BUS_STEM_STAGE
                or renderer.get("stem_sum_members") != ["stems", "bus_stems"]
                or renderer.get("stem_sum_target") != "dry_mix"
                or renderer.get("stem_sum_to_pre_master_mix_guaranteed") is not True
                or renderer.get("stem_sum_to_mix_guaranteed") is not (not bool(project.config.get("master_effects")))
                or renderer.get("routing") != routing_specs(project)
                or renderer.get("master_effects") != project.config.get("master_effects", [])
                or renderer.get("active_buses") != selected["active_buses"]):
            raise BalagError("Portable render does not bind the exact processed-output stage/window policy.")
        expected = {v["file"] for v in selected["outputs"]}
        actual = {n for n in receipt["files"] if n.startswith(("stem-", "bus-"))}
        if actual != expected:
            raise BalagError("Processed output ownership requires every track and whole active return exactly once.")
        files = {}
        for name in sorted(expected | {"mix.wav"}):
            row = wave_info(folder / name, sample_rate=48000, frames=frames)
            if {k: row[k] for k in ("bytes", "sha256")} != receipt["files"][name]:
                raise BalagError("Processed output bytes differ from the verified render stage.")
            files[name] = row
        value = {"contract": CONTRACT, "plan_id": selected["id"], "job_id": request["job_id"],
                 "source_id": request["source_id"], "source_implementation": request["implementation"],
                 "source_render_receipt_id": receipt["receipt_id"], "source_runtime": receipt["runtime"],
                 "inspector_implementation": selected["implementation"], "clock": selected["clock"], "geometry": selected["geometry"],
                 "outputs": selected["outputs"], "files": files, "pre_master_sum": selected["pre_master_sum"],
                 "master_effects": selected["final_master_effects"], "render_metadata": receipt["files"]["render.json"],
                 "scope": "Passive source/stage/window/byte binding only. No new rendering, PCM sum measurement, shared-output spatial eligibility or mastering acceptance."}
        return _bounded(jobs._seal(value, "id"), max_bytes)


def verify(directory, manifest):
    jobs._unseal(manifest, "id")
    if manifest != inspect(directory, max_bytes=jobs.MAX_METADATA):
        raise BalagError("Processed output manifest differs from this verified immutable source/window.")
    return {"contract": CONTRACT, "manifest_id": manifest["id"], "verified": True,
            "execution": "not_started"}
