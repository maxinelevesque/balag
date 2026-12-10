"""Pure opt-in receiver request/assets over ordinary audition jobs."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest
from .spatial_objects import normalize as normalize_static
from .spatial_sofa import descriptor

CONTRACT = "audition-spatial-v1"
MAX_SPEC = 192 * 1024


def implementation():
    names = ("job_spatial.py", "spatial_job_worker.py", "spatial_job_cache.py", "spatial_media.py",
             "spatial_binaural.py", "spatial_geometry.py", "spatial_objects.py",
             "spatial_scene.py", "spatial_sofa.py", "spatial_static.py", "spatial_job_blocks.py",
             "spatial_production_scene.py", "spatial_trajectory.py", "spatial_stream.py",
             "spatial_stream_metrics.py", "spatial_stream_wave.py", "spatial_room_job.py",
             "spatial_room_bundle.py", "spatial_room_rebind.py", "spatial_room_response.py",
             "spatial_room_render.py", "spatial_room_scene.py", "spatial_room_geometry.py",
             "spatial_room_report.py", "spatial_room_seed.py", "spatial_projection_scene.py",
             "spatial_projection_audio.py", "spatial_projection_stats.py", "bounded_io.py")
    files = {n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names}
    return {"contract": "spatial-job-implementation-v1", "files_sha256": files, "id": digest(files)}


def input_names():
    return ("spatial-input/" + descriptor()["file"], "spatial-input/ATTRIBUTION.txt")


def allowed_input(name):
    return name in input_names()


def normalize(scene):
    if isinstance(scene, dict) and scene.get("schema_version") == 6:
        from .spatial_projection_scene import normalize as normalize_projection
        return normalize_projection(scene)
    if isinstance(scene, dict) and scene.get("schema_version") == 4:
        from .spatial_room_scene import normalize as normalize_room
        return normalize_room(scene)
    if isinstance(scene, dict) and scene.get("schema_version") == 5:
        from .spatial_production_scene import normalize as normalize_production
        return normalize_production(scene)
    return normalize_static(scene)


def _policy(project, selection, scene):
    from .spatial_projection_scene import is_mix
    whole_mix = scene.get("schema_version") == 6 and is_mix(scene)
    if scene.get("schema_version") not in (2, 4, 5, 6):
        raise BalagError("Spatial jobs require static2, room4, production5or explicit output-projection6scenes.")
    if (project.config["sample_rate"] != 48000 or (not whole_mix and not selection["stems"])
            or selection["solo"] is not None or selection["bars"][0] != 1):
        raise BalagError("Initial spatial jobs require48k, full stems, no solo and canonical history from bar1.")
    if not whole_mix and (project.config.get("buses") or project.config.get("master_effects")):
        raise BalagError("Initial spatial job stems require no shared buses/master effects; their source policy is not yet qualified.")
    # A complete canonical track may contain native circuitry or an entire
    # coupled bank. Its actual stereo channels still have to be identical on
    # the receiver worker. No per-key wet decomposition or implicit downmix.
    # Native inventory/ABI guards belong to the ordinary job source contract.
    frames = project.frame_at_bar(selection["bars"][1] + 1)
    if round(scene["duration_seconds"] * scene["sample_rate"]) != frames:
        raise BalagError("Spatial scene duration differs from the selected canonical job frames.")
    tracks = {t for s in scene["sources"] for t in s["signal"].get("tracks", [])}
    if not whole_mix and tracks != {t["id"] for t in project.tracks}:
        raise BalagError("Spatial scene must partition every canonical track exactly.")
    if any(s["signal"]["source_id"] != project.identity for s in scene["sources"]):
        raise BalagError("Spatial object source IDs differ from the immutable canonical project.")
    # Include canonical source stages and conservative receiver/metadata allowance.
    room = scene["schema_version"] == 4
    roles = 7 if room else 6
    if len(scene["poses"]) > 20 or 6 + roles * len(scene["poses"]) > 128:
        raise BalagError("Spatial poses exceed the existing128file audition stage bound.")
    count = 1 + (len(project.tracks) + len(project.config.get("buses", [])) if selection["stems"] else 0)
    canonical = frames * 8 * count
    receiver = frames * 8 * 2 * len(scene["poses"])  # raw and common-gain PCM
    from .spatial_room_bundle import bound
    responses = bound(len(scene["sources"])) * len(scene["poses"]) if room else 0
    if canonical + receiver + responses + 48 * 1024**2 > 512 * 1024**2:
        raise BalagError("Spatial canonical/receiver return exceeds its conservative512MiB plan.")


def return_budget(root, request):
    """Conservative full source/stages/receiver expansion before starting DSP."""
    from . import jobs

    frames = request["geometry"]["frames"]
    poses = len(request["spatial"]["scene"]["poses"])
    scene = request["spatial"]["scene"]
    tracks = len({t for s in scene["sources"] for t in s["signal"].get("tracks", [])})
    buses = 0
    if scene["schema_version"] == 6:
        from .project import load
        project = load(Path(root) / "source")
        tracks = len(project.tracks) if request["selection"]["stems"] else 0
        buses = len(project.config.get("buses", [])) if request["selection"]["stems"] else 0
    names = ["source/" + n for n in request["source_files_sha256"]]
    names += ["source/" + n for n in request.get("asset_files_sha256", {})]
    native_names = ["native/" + n for n in (request.get("native_dependency") or {}).get("files_sha256", {})]
    names += native_names
    names += list(request["spatial"]["input_files"])
    inputs = sum(jobs._hash_file(Path(root) / name)["bytes"] for name in names)
    canonical = frames * 8 * (tracks + buses + 1)
    receiver = frames * 16 * poses
    room = request["spatial"]["scene"]["schema_version"] == 4
    from .spatial_room_bundle import bound
    responses = bound(len(request["spatial"]["scene"]["sources"])) * poses if room else 0
    roles = 7 if room else 6
    mp3 = (frames / 48000 + 1) * 24000 * (poses + 1)
    # Includes image, metadata, WAV headers and closed archive inventories.
    maximum = inputs + canonical + receiver + responses + int(mp3) + 48 * 1024**2
    if maximum > 512 * 1024**2 or len(names) + tracks + buses + 3 + roles * poses + 16 > 511:
        raise BalagError("Spatial planned return exceeds the existing512MiB/512member capsule bound.")
    return {"conservative_return_bytes": maximum, "maximum_bytes": 512 * 1024**2,
            "input_bytes": inputs, "poses": poses, "audition_files": roles * poses + 6,
            **({"native_input_bytes": sum(jobs._hash_file(Path(root) / n)["bytes"] for n in native_names)} if native_names else {}),
            **({"room_response_bundle_bytes": responses} if room else {})}


def snapshot(project, selection, scene, root, dataset_path=None):
    value = normalize(read_json(Path(scene), 128 * 1024) if isinstance(scene, (str, Path)) else scene)
    _policy(project, selection, value)
    declared = descriptor()
    if value["receiver"]["dataset_sha256"] != declared["sha256"]:
        raise BalagError("Spatial receiver and filter asset identities differ.")
    path = Path(dataset_path) if dataset_path is not None else Path("/usr/share/libmysofa") / declared["file"]
    raw = read_regular(path, 2 * 1024**2)
    if len(raw) != declared["bytes"] or hashlib.sha256(raw).hexdigest() != declared["sha256"]:
        raise BalagError("Spatial filter asset differs from the pinned licensed rendering dataset.")
    attribution = (declared["attribution"] + "\n" + declared["license_id"] + "\n" + declared["source"] + "\n").encode()
    names = input_names()
    files = {}
    for name, data in zip(names, (raw, attribution)):
        destination = Path(root) / name
        destination.parent.mkdir(exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(data)
        files[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    spec = {"contract": CONTRACT, "scene": value, "scene_id": digest(value),
            "implementation": implementation(), "filter_dataset": declared, "input_files": files,
            "source_policy": source_policy(value),
            "receiver_clock": "canonical-job-output-frames-zero-before-origin-v1"}
    spec["spatial_id"] = digest(spec)
    if len(json.dumps(spec, allow_nan=False).encode()) > MAX_SPEC:
        raise BalagError("Spatial receiver request exceeds192KiB.")
    return spec


def verify(root, project, selection, spec):
    if (not isinstance(spec, dict) or set(spec) != {
            "contract", "scene", "scene_id", "implementation", "filter_dataset", "input_files",
            "source_policy", "receiver_clock", "spatial_id"}
            or spec["contract"] != CONTRACT
            or spec["spatial_id"] != digest({k: v for k, v in spec.items() if k != "spatial_id"})):
        raise BalagError("Invalid sealed spatial receiver request.")
    value = normalize(spec["scene"])
    _policy(project, selection, value)
    if (spec["scene_id"] != digest(value) or spec["filter_dataset"] != descriptor()
            or not isinstance(spec["input_files"], dict)
            or set(spec["input_files"]) != set(input_names())
            or spec["source_policy"] != source_policy(value)
            or spec["receiver_clock"] != "canonical-job-output-frames-zero-before-origin-v1"):
        raise BalagError("Spatial receiver/input/clock binding is invalid.")
    for name, expected in spec["input_files"].items():
        raw = read_regular(Path(root) / name, 2 * 1024**2)
        if expected != {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}:
            raise BalagError("Spatial rendering-filter input changed.")
    data = spec["input_files"][input_names()[0]]
    if data != {k: descriptor()[k] for k in ("bytes", "sha256")}:
        raise BalagError("Spatial input is not the pinned rendering-filter asset.")
    impl = spec["implementation"]
    if (not isinstance(impl, dict) or set(impl) != {"contract", "files_sha256", "id"}
            or impl["contract"] != "spatial-job-implementation-v1"
            or not isinstance(impl["files_sha256"], dict)
            or impl["id"] != digest(impl["files_sha256"])):
        raise BalagError("Spatial implementation binding is invalid.")
    return deepcopy(spec)


def source_policy(scene):
    if scene["schema_version"] == 6:
        from .spatial_projection_scene import POLICY
        return POLICY
    return "canonical-track-stems-identical-stereo-point-objects-v1"


def plan(root, request, *, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError("Spatial job plan max-bytes must be1024..131072.")
    spec = request.get("spatial")
    if spec is None:
        return {"contract": "spatial-job-plan-v1", "configured": False, "execution": "not_started"}
    result = {"contract": "spatial-job-plan-v1", "configured": True,
              "job_id": request["job_id"], "source_id": request["source_id"],
              "spatial_id": spec["spatial_id"], "scene_id": spec["scene_id"],
              "implementation_matches_current": spec["implementation"] == implementation(),
              "pose_ids": [p["id"] for p in spec["scene"]["poses"]],
              "canonical_geometry": request["geometry"], "input_files": spec["input_files"],
              "execution": "plan_only", "cache": None,
              "scope": "Canonical job plus explicitly bound receiver derivatives; actual input channel eligibility is checked on the remote worker."}
    from .spatial_job_cache import inspect as inspect_cache
    result["cache"] = inspect_cache(root, request)
    result["budget"] = return_budget(root, request)
    if spec["scene"]["schema_version"] == 6:
        from .spatial_projection_scene import emitter_count, is_mix
        result["projection"] = {"policy": spec["source_policy"], "ownership": "whole-mix" if is_mix(spec["scene"]) else "complete-track-partition",
                                "declared_physical_emitters": emitter_count(spec["scene"])}
    if len(json.dumps(result, separators=(",", ":"), allow_nan=False).encode()) + 1 > max_bytes:
        raise BalagError("Spatial job plan exceeds max-bytes.")
    return result


def verify_stage(root, request, folder, inventory):
    """Passive typed receiver validation in addition to ordinary stage hashes."""
    from . import jobs, spatial_job_cache as cache

    manifest = read_json(folder / "spatial-manifest.json", jobs.MAX_METADATA)
    required = {"contract", "job_id", "spatial_id", "scene_id", "implementation", "source_render_receipt_id",
                "source_runtime", "receiver_runtime", "geometry", "source_policy", "receiver_clock",
                "channel_labels", "common_audition_gain_db", "canonical_files", "poses", "scope", "scene_file", "id"}
    if (not isinstance(manifest, dict) or set(manifest) != required
            or manifest["contract"] != "spatial-job-artifacts-v1"
            or manifest["id"] != digest({k: v for k, v in manifest.items() if k != "id"})):
        raise BalagError("Invalid sealed spatial artifact manifest.")
    spec = request["spatial"]
    for field, expected in {"job_id": request["job_id"], "spatial_id": spec["spatial_id"],
                            "scene_id": spec["scene_id"], "implementation": spec["implementation"],
                            "geometry": request["geometry"], "source_policy": spec["source_policy"],
                            "receiver_clock": spec["receiver_clock"], "channel_labels": ["left-ear", "right-ear"],
                            "common_audition_gain_db": 24}.items():
        if manifest[field] != expected:
            raise BalagError("Spatial artifact " + field + " differs from its receiver request.")
    source = jobs._stage(root, "render", request, None)
    if (source is None or manifest["source_render_receipt_id"] != source["receipt_id"]
            or manifest["source_runtime"] != source["runtime"]):
        raise BalagError("Spatial artifacts refer to a different canonical source stage.")
    receiver = manifest["receiver_runtime"]
    if (not isinstance(receiver, dict) or receiver.get("id") != digest({k: v for k, v in receiver.items() if k != "id"})
            or receiver.get("dataset") != spec["filter_dataset"]
            or receiver.get("adapter_sha256") != spec["implementation"]["files_sha256"]["spatial_sofa.py"]):
        raise BalagError("Spatial receiver runtime/filter binding is invalid.")
    scene_file = manifest["scene_file"]
    if (scene_file != {"file": "spatial-scene.json", **inventory.get("spatial-scene.json", {})}
            or read_json(folder / "spatial-scene.json", MAX_SPEC) != spec["scene"]):
        raise BalagError("Spatial scene artifact differs from its immutable request.")
    poses = manifest["poses"]
    if not isinstance(poses, dict) or set(poses) != {p["id"] for p in spec["scene"]["poses"]}:
        raise BalagError("Spatial stage does not close over all requested receiver poses.")
    names = {"spatial-scene.json", "spatial-manifest.json"}
    for pose_id, files in poses.items():
        suffixes = cache.pose_suffixes(request)
        if not isinstance(files, dict) or set(files) != set(suffixes):
            raise BalagError("Spatial pose is missing a required typed derivative.")
        paths = {}
        for role, item in files.items():
            name = "spatial-" + pose_id + suffixes[role]
            if item != {"file": name, **inventory.get(name, {})} or name not in inventory:
                raise BalagError("Spatial artifact role/inventory hash is invalid.")
            paths[role] = folder / name
            names.add(name)
        binding = {"source_render_receipt_id": source["receipt_id"],
                   "source_stem_files": {n: v for n, v in source["files"].items() if n.startswith("stem-")}}
        if spec["scene"]["schema_version"] == 6:
            from .spatial_projection_scene import output_inventory
            binding["source_output_files"] = output_inventory(spec["scene"], source["files"])
        cache.validate_outputs(paths, binding, request, pose_id)
        receipt = read_json(paths["receipt"], 512 * 1024)
        if receipt.get("filter_metadata") != receiver:
            raise BalagError("Spatial pose's actual receiver runtime differs from its manifest.")
    canonical = manifest["canonical_files"]
    if (not isinstance(canonical, dict) or "listening.mp3" not in canonical
            or any(name.startswith("spatial-") for name in canonical)
            or set(inventory) != names | set(canonical)
            or any(inventory.get(name) != row for name, row in canonical.items())):
        raise BalagError("Spatial audition stage has missing or untyped files.")
    return manifest
