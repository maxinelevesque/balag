"""Verified completed receiver poses in the ordinary job checkpoint namespace."""

import os
from pathlib import Path, PurePosixPath
import re
import uuid

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .render_journal import _atomic_json
from .spatial_media import wave_info, mp3_info

MAX_METADATA = 256 * 1024
HASH = re.compile(r"[a-f0-9]{64}\Z")
LEAF = re.compile(r"p-[a-f0-9]{32}-[a-f0-9]{16}\.(wav|receipt\.json|analysis\.json|gain\.wav|gain-analysis\.json|mp3|responses\.tar)\Z")
SUFFIXES = {"audio": ".wav", "receipt": ".receipt.json", "analysis": ".analysis.json",
            "gain_audio": ".gain.wav", "gain_analysis": ".gain-analysis.json", "mp3": ".mp3"}


def pose_suffixes(request):
    return SUFFIXES | ({"responses": ".responses.tar"} if request["spatial"]["scene"]["schema_version"] == 4 else {})


def _seal(row, field):
    return {**row, field: digest(row)}


def _read(path, field):
    value = read_json(path, MAX_METADATA)
    if not isinstance(value, dict) or value.get(field) != digest({k: v for k, v in value.items() if k != field}):
        raise BalagError("Spatial cache metadata seal differs from its content.")
    return value


def _write(root, name, value):
    from .authoring import _directory

    root = _directory(root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _atomic_json(fd, name, value, MAX_METADATA)
    finally:
        os.close(fd)


def allowed(name):
    from .spatial_job_blocks import leaf_allowed
    from .spatial_room_seed import LEAF as SEED_LEAF
    if not isinstance(name, str) or "\\" in name:
        return False
    p = PurePosixPath(name)
    if p.is_absolute() or p.as_posix() != name or ".." in p.parts:
        return False
    if name in ("spatial-cache/resolution.json", "spatial-cache/current.json"):
        return True
    return bool(len(p.parts) == 3 and p.parts[0] == "spatial-cache" and HASH.fullmatch(p.parts[1])
                and (p.name in ("binding.json", "index.json") or LEAF.fullmatch(p.name)
                     or leaf_allowed(p.name) or SEED_LEAF.fullmatch(p.name)))


def _spec_check(request, row):
    if row.get("job_id") != request["job_id"] or row.get("spatial_id") != request["spatial"]["spatial_id"]:
        raise BalagError("Spatial cache belongs to another job or receiver request.")


def open_cache(root, request, source_receipt, source_runtime, receiver_runtime):
    from .authoring import _directory
    from . import jobs

    source = jobs._stage(Path(root), "render", request, None)
    if source is None or source["receipt_id"] != source_receipt or source["runtime"] != source_runtime:
        raise BalagError("Receiver cache cannot bind an unverified/different canonical source.")
    root = Path(root) / "spatial-cache"
    root.mkdir(exist_ok=True)
    _directory(root)
    resolution = _seal({"contract": "spatial-runtime-resolution-v1", "job_id": request["job_id"],
                        "spatial_id": request["spatial"]["spatial_id"],
                        "implementation": request["spatial"]["implementation"],
                        "receiver_runtime": receiver_runtime}, "resolution_id")
    path = root / "resolution.json"
    if path.exists() or path.is_symlink():
        if _read(path, "resolution_id") != resolution:
            raise BalagError("Resolved receiver runtime changed; use its pinned worker or a new job.")
    else:
        _write(root, path.name, resolution)
    binding = _seal({"contract": "spatial-completed-pose-cache-v1", "job_id": request["job_id"],
                     "spatial_id": request["spatial"]["spatial_id"], "resolution_id": resolution["resolution_id"],
                     "source_render_receipt_id": source_receipt, "source_runtime": source_runtime,
                     "source_stem_files": {n: v for n, v in source["files"].items() if n.startswith("stem-")},
                     "geometry": request["geometry"]}, "binding_id")
    if request["spatial"]["scene"]["schema_version"] == 6:
        from .spatial_projection_scene import output_inventory
        binding.pop("binding_id")
        binding["source_output_files"] = output_inventory(request["spatial"]["scene"], source["files"])
        binding = _seal(binding, "binding_id")
    generation = root / binding["binding_id"]
    generation.mkdir(exist_ok=True)
    _directory(generation)
    if (generation / "binding.json").exists():
        if _read(generation / "binding.json", "binding_id") != binding:
            raise BalagError("Receiver cache generation binding changed.")
    else:
        _write(generation, "binding.json", binding)
    if not (generation / "index.json").exists():
        index = {"contract": "spatial-completed-poses-v1", "binding_id": binding["binding_id"],
                 "entries": {}, "omitted_poses": []}
        if request["spatial"]["scene"]["schema_version"] in (5, 6):
            index.update(contract="spatial-completed-poses-v2", blocks={}, omitted_block_poses=[])
        elif request["spatial"]["scene"]["schema_version"] == 4:
            index.update(contract="spatial-completed-poses-v3", room_seeds={}, omitted_room_seeds=[])
        _write(generation, "index.json", _seal(index, "index_id"))
    _write(root, "current.json", _seal({"contract": "spatial-current-cache-v1", "job_id": request["job_id"],
            "spatial_id": request["spatial"]["spatial_id"], "binding_id": binding["binding_id"]}, "pointer_id"))
    return generation, binding


def state(root, request):
    from .authoring import _directory

    base = Path(root) / "spatial-cache"
    if not base.exists() and not base.is_symlink():
        return None
    _directory(base)
    resolution = _read(base / "resolution.json", "resolution_id")
    _spec_check(request, resolution)
    if resolution.get("implementation") != request["spatial"]["implementation"]:
        raise BalagError("Receiver cache implementation differs from its request.")
    receiver = resolution.get("receiver_runtime")
    if (not isinstance(receiver, dict) or receiver.get("id") != digest({k: v for k, v in receiver.items() if k != "id"})
            or receiver.get("dataset") != request["spatial"]["filter_dataset"]
            or receiver.get("adapter_sha256") != request["spatial"]["implementation"]["files_sha256"]["spatial_sofa.py"]):
        raise BalagError("Receiver cache runtime/filter metadata binding is invalid.")
    pointer = _read(base / "current.json", "pointer_id")
    _spec_check(request, pointer)
    if not isinstance(pointer.get("binding_id"), str) or not HASH.fullmatch(pointer["binding_id"]):
        raise BalagError("Invalid spatial cache generation path.")
    generation = _directory(base / pointer["binding_id"])
    binding = _read(generation / "binding.json", "binding_id")
    _spec_check(request, binding)
    if binding["binding_id"] != pointer["binding_id"] or binding["resolution_id"] != resolution["resolution_id"]:
        raise BalagError("Spatial cache pointer/resolution differs from its generation.")
    index = _read(generation / "index.json", "index_id")
    block_mode = request["spatial"]["scene"]["schema_version"] in (5, 6)
    room_mode = request["spatial"]["scene"]["schema_version"] == 4 and index.get("contract") == "spatial-completed-poses-v3"
    fields = {"contract", "binding_id", "entries", "omitted_poses", "index_id"}
    if block_mode:
        fields.update(("blocks", "omitted_block_poses"))
    if room_mode:
        fields.update(("room_seeds", "omitted_room_seeds"))
    if (set(index) != fields
            or index["contract"] != ("spatial-completed-poses-v2" if block_mode else "spatial-completed-poses-v3" if room_mode else "spatial-completed-poses-v1")
            or index["binding_id"] != binding["binding_id"] or not isinstance(index["entries"], dict)
            or len(index["entries"]) > 20 or not isinstance(index["omitted_poses"], list)
            or len(index["omitted_poses"]) > 20):
        raise BalagError("Invalid bounded completed receiver index.")
    declared = {p["id"] for p in request["spatial"]["scene"]["poses"]}
    if (not set(index["entries"]) <= declared or not set(index["omitted_poses"]) <= declared
            or set(index["entries"]) & set(index["omitted_poses"])):
        raise BalagError("Receiver cache advertises undeclared or omitted poses as complete.")
    if block_mode and (not isinstance(index["blocks"], dict) or not set(index["blocks"]) <= declared
            or not isinstance(index["omitted_block_poses"], list) or not set(index["omitted_block_poses"]) <= declared
            or set(index["blocks"]) & (set(index["entries"]) | set(index["omitted_block_poses"]))):
        raise BalagError("Invalid receiver block-index selection/omission.")
    if room_mode and (not isinstance(index["room_seeds"], dict) or not set(index["room_seeds"]) <= declared
            or not isinstance(index["omitted_room_seeds"], list) or not set(index["omitted_room_seeds"]) <= declared
            or len(index["omitted_room_seeds"]) != len(set(index["omitted_room_seeds"]))
            or set(index["room_seeds"]) & (set(index["entries"]) | set(index["omitted_room_seeds"]))):
        raise BalagError("Invalid room response-seed selection/omission.")
    from . import jobs
    source = jobs._stage(Path(root), "render", request, None)
    if (source is None or binding.get("source_render_receipt_id") != source["receipt_id"]
            or binding.get("source_runtime") != source["runtime"] or binding.get("geometry") != request["geometry"]):
        raise BalagError("Receiver cache is not bound to the current verified source stage.")
    stems = {n: v for n, v in source["files"].items() if n.startswith("stem-")}
    if binding.get("source_stem_files", stems) != stems:
        raise BalagError("Receiver cache source stem binding differs from canonical bytes.")
    if request["spatial"]["scene"]["schema_version"] == 6:
        from .spatial_projection_scene import output_inventory
        if binding.get("source_output_files") != output_inventory(request["spatial"]["scene"], source["files"]):
            raise BalagError("Projection cache selected canonical output binding differs.")
    return generation, binding, index, resolution


def _pose(request, pose_id):
    for pose in request["spatial"]["scene"]["poses"]:
        if pose["id"] == pose_id:
            return pose
    raise BalagError("Receiver cache contains an undeclared pose.")


def entry(generation, binding, request, pose_id, row):
    from . import jobs

    pose = _pose(request, pose_id)
    suffixes = pose_suffixes(request)
    expected_key = digest({"binding_id": binding["binding_id"], "pose": pose})
    if (not isinstance(row, dict) or set(row) != {"key", "files"} or row["key"] != expected_key
            or not isinstance(row["files"], dict) or set(row["files"]) != set(suffixes)):
        raise BalagError("Spatial completed-pose cache key/files differ from its bound plan.")
    paths = {}
    for role, item in row["files"].items():
        if not isinstance(item, dict) or set(item) != {"file", "bytes", "sha256"}:
            raise BalagError("Invalid receiver cache file metadata.")
        name = item.get("file")
        if (not isinstance(name, str) or not LEAF.fullmatch(name) or not name.endswith(suffixes[role])
                or name != "p-" + expected_key[:32] + "-" + name[35:51] + suffixes[role]):
            raise BalagError("Invalid receiver cache file role/path.")
        path = generation / name
        if jobs._hash_file(path) != {k: item[k] for k in ("bytes", "sha256")}:
            raise BalagError("Spatial cached artifact bytes changed.")
        paths[role] = path
    validate_outputs(paths, binding, request, pose_id)
    receipt = read_json(paths["receipt"], 512 * 1024)
    resolution = _read(generation.parent / "resolution.json", "resolution_id")
    if receipt.get("filter_metadata") != resolution["receiver_runtime"]:
        raise BalagError("Cached pose used a different resolved receiver runtime.")
    return paths


def validate_outputs(paths, binding, request, pose_id):
    pose = _pose(request, pose_id)
    frames = request["geometry"]["frames"]
    raw = wave_info(paths["audio"], sample_rate=48000, frames=frames)
    gain = wave_info(paths["gain_audio"], sample_rate=48000, frames=frames)
    receipt = read_json(paths["receipt"], 512 * 1024)
    files = request["spatial"]["implementation"]["files_sha256"]
    code = {n: files[n] for n in ("spatial_geometry.py", "spatial_objects.py", "spatial_sofa.py",
                                "spatial_static.py", "spatial_binaural.py")}
    production = request["spatial"]["scene"]["schema_version"] in (5, 6)
    room = request["spatial"]["scene"]["schema_version"] == 4
    expected_implementation = request["spatial"]["implementation"] if production or room else {
        "contract": "spatial-binaural-implementation-v1", "files_sha256": code, "id": digest(code)}
    if (receipt.get("id") != digest({k: v for k, v in receipt.items() if k != "id"})
            or receipt.get("contract") != ("spatial-production-render-v1" if production else "spatial-room-production-render-v1" if room else "spatial-binaural-render-v1")
            or receipt.get("implementation") != expected_implementation
            or receipt.get("scene_id") != request["spatial"]["scene_id"] or receipt.get("pose") != pose
            or receipt.get("pose_id") != pose_id or receipt.get("sample_rate") != 48000
            or receipt.get("channels") != 2 or receipt.get("full_frames") != frames
            or receipt.get("file_frames") != [0, frames] or receipt.get("pcm_sha256") != raw["pcm_sha256"]
            or receipt.get("file_sha256") != raw["sha256"]
            or receipt.get("job", {}).get("job_id") != request["job_id"]
            or receipt.get("job", {}).get("source_id") != request["source_id"]
            or "source_stem_files" in binding and receipt.get("job", {}).get("stem_files") != binding["source_stem_files"]
            or receipt.get("job", {}).get("render_receipt_id") != binding["source_render_receipt_id"]):
        raise BalagError("Cached ear receipt differs from its actual job/pose/PCM.")
    if production:
        from .spatial_stream import HISTORY, INTERPOLATION
        from .spatial_job_blocks import POLICY
        from .spatial_reports import measurements
        if (receipt.get("history_policy") != HISTORY or receipt.get("kernel_interpolation") != INTERPOLATION
                or receipt.get("block_policy") != POLICY
                or receipt.get("control_quantum_frames") != request["spatial"]["scene"]["control_quantum_frames"]):
            raise BalagError("Production receiver clock/history/processing contract differs.")
        measurements(receipt)
        if request["spatial"]["scene"]["schema_version"] == 6:
            from .spatial_projection_stats import validate_receipt
            if receipt.get("job", {}).get("output_files") != binding.get("source_output_files"):
                raise BalagError("Projection ear receipt used different canonical outputs.")
            validate_receipt(receipt, request["spatial"]["scene"], binding["source_output_files"], frames)
    if room:
        from .spatial_room_job import validate_receipt
        validate_receipt(paths, receipt, request, pose_id)
    for role, audio in (("analysis", raw), ("gain_analysis", gain)):
        report = read_json(paths[role], MAX_METADATA)
        if (report.get("id") != digest({k: v for k, v in report.items() if k != "id"})
                or report.get("spatial_id") != request["spatial"]["spatial_id"]
                or report.get("contract") != "spatial-job-ear-analysis-v1"
                or report.get("pose_id") != pose_id or report.get("source_wav_sha256") != audio["sha256"]
                or report.get("gain_db") != (0 if role == "analysis" else 24)):
            raise BalagError("Cached receiver measurements differ from the completed audio.")
    mp3_info(paths["mp3"], frames=frames)
    return {"raw": raw, "gain": gain}


def hit(root, request, pose_id):
    current = state(root, request)
    if current is None:
        return None
    generation, binding, index, _ = current
    row = index["entries"].get(pose_id)
    if row is None:
        return None
    try:
        return entry(generation, binding, request, pose_id, row)
    except (BalagError, OSError, ValueError, KeyError, TypeError):
        return None  # Preserve bad originals; a new immutable generation file is used.


def publish(root, request, pose_id, paths):
    from . import jobs

    generation, binding, index, _ = state(root, request)
    row = {"key": digest({"binding_id": binding["binding_id"], "pose": _pose(request, pose_id)}),
           "files": {role: {"file": Path(path).name, **jobs._hash_file(path)} for role, path in paths.items()}}
    entry(generation, binding, request, pose_id, row)
    index["entries"][pose_id] = row
    index["omitted_poses"] = [p for p in index["omitted_poses"] if p != pose_id]
    if "blocks" in index:
        index["blocks"].pop(pose_id, None)
        index["omitted_block_poses"] = [p for p in index["omitted_block_poses"] if p != pose_id]
    if "room_seeds" in index:
        index["room_seeds"].pop(pose_id, None)
        index["omitted_room_seeds"] = [p for p in index["omitted_room_seeds"] if p != pose_id]
    index.pop("index_id")
    _write(generation, "index.json", _seal(index, "index_id"))
    return row


def new_paths(root, request, pose_id):
    generation, binding, _, _ = state(root, request)
    key = digest({"binding_id": binding["binding_id"], "pose": _pose(request, pose_id)})
    base = "p-" + key[:32] + "-" + uuid.uuid4().hex[:16]
    return {role: generation / (base + suffix) for role, suffix in pose_suffixes(request).items()}


def inspect(root, request):
    if "spatial" not in request:
        return {"configured": False}
    if not (Path(root) / "spatial-cache").exists():
        return {"configured": True, "state": "not_started", "verified_poses": [], "invalid_poses": []}
    try:
        generation, binding, index, resolution = state(root, request)
        valid, invalid = [], []
        for pose_id, row in index["entries"].items():
            try:
                entry(generation, binding, request, pose_id, row)
                valid.append(pose_id)
            except (BalagError, OSError, ValueError, KeyError, TypeError):
                invalid.append(pose_id)
        result = {"configured": True, "state": "completed_pose_cache", "binding_id": binding["binding_id"],
                "resolution_id": resolution["resolution_id"], "verified_poses": valid, "invalid_poses": invalid,
                "omitted_poses": index["omitted_poses"]}
        if "room_seeds" in index:
            from .spatial_room_seed import entry as seed_entry
            good, bad = [], []
            for pose_id, row in index["room_seeds"].items():
                try:
                    seed_entry(generation, binding, request, pose_id, row, resolution)
                    good.append(pose_id)
                except (BalagError, OSError, KeyError, ValueError, TypeError):
                    bad.append(pose_id)
            result["response_seeds"] = {"verified": good, "invalid": bad,
                                        "omitted": index["omitted_room_seeds"]}
        if "blocks" in index:
            from .spatial_job_blocks import load_index, entry as block_entry
            result["blocks"] = {}
            result["omitted_block_poses"] = index["omitted_block_poses"]
            for pose_id, pointer in index["blocks"].items():
                row = load_index(generation, binding, request, pose_id, pointer)
                good, bad = 0, 0
                for item in row["entries"].values():
                    try:
                        block_entry(generation, binding, request, pose_id, item)
                        good += 1
                    except (BalagError, OSError, ValueError, KeyError, TypeError):
                        bad += 1
                result["blocks"][pose_id] = {"verified": good, "invalid": bad, "omitted": len(row["omitted_blocks"])}
        return result
    except (BalagError, OSError, ValueError, KeyError, TypeError) as error:
        return {"configured": True, "state": "invalid_metadata", "verified_poses": [],
                "invalid_poses": [], "reason": str(error)[:300]}


def dispatch_identity(root):
    from . import jobs

    base = Path(root) / "spatial-cache"
    if not base.exists():
        return None
    pointer = _read(base / "current.json", "pointer_id")
    if not isinstance(pointer.get("binding_id"), str) or not HASH.fullmatch(pointer["binding_id"]):
        raise BalagError("Invalid receiver dispatch cache pointer.")
    generation = base / pointer["binding_id"]
    return digest({p.relative_to(base).as_posix(): jobs._hash_file(p) for p in
                   (base / "resolution.json", base / "current.json", generation / "binding.json", generation / "index.json")})


def freeze(root, request, destination, *, maximum, max_files=512):
    """Freeze complete verified poses only; explicitly report all omitted entries."""
    from . import jobs

    if type(maximum) is not int or maximum < 0 or type(max_files) is not int or not 0 <= max_files <= 512:
        raise BalagError("Invalid spatial-cache transfer budget.")
    if "spatial" not in request or not (Path(root) / "spatial-cache").exists():
        return []
    generation, binding, index, resolution = state(root, request)
    prefix = "spatial-cache/" + binding["binding_id"] + "/"
    pointer = _read(Path(root) / "spatial-cache/current.json", "pointer_id")
    metadata = {"spatial-cache/resolution.json": resolution, "spatial-cache/current.json": pointer,
                prefix + "binding.json": binding}
    kept, copies = {}, {}
    # Reserve all bounded metadata before accepting optional audio members.
    total = sum(len(jobs._json(v)) for v in metadata.values()) + MAX_METADATA
    if max_files < 4 or total > maximum:
        return []  # No cache metadata implies no advertised cache hits.
    omitted = set(index["omitted_poses"])
    for pose_id, row in sorted(index["entries"].items()):
        try:
            paths = entry(generation, binding, request, pose_id, row)
        except (BalagError, OSError, ValueError, KeyError, TypeError):
            omitted.add(pose_id)
            continue
        size = sum(item["bytes"] for item in row["files"].values())
        if total + size > maximum or len(copies) + len(paths) + 4 > max_files:
            omitted.add(pose_id)
            continue
        total += size
        kept[pose_id] = row
        for role, path in paths.items():
            copies[prefix + path.name] = (path, row["files"][role])
    extra = {}
    if "room_seeds" in index:
        from .spatial_room_seed import freeze as freeze_seeds
        seeded, room_seeds, omitted_seeds = freeze_seeds(generation, binding, request, index, resolution,
            maximum=max(0, maximum - total), max_files=max(0, max_files - len(copies) - 4))
        copies.update({prefix + n: pair for n, pair in seeded.items()})
        extra = {"room_seeds": room_seeds, "omitted_room_seeds": omitted_seeds}
    if "blocks" in index:
        from .spatial_job_blocks import freeze as freeze_blocks
        block_copies, block_metadata, pointers, omitted_blocks = freeze_blocks(generation, binding, request,
            index["blocks"], maximum=max(0, maximum - total), max_files=max(0, max_files - len(copies) - 4))
        copies.update({prefix + n: pair for n, pair in block_copies.items()})
        metadata.update({prefix + n: value for n, value in block_metadata.items()})
        extra = {"blocks": pointers, "omitted_block_poses": sorted(set(index["omitted_block_poses"]) | set(omitted_blocks))}
    metadata[prefix + "index.json"] = _seal({k: v for k, v in index.items()
        if k not in ("entries", "omitted_poses", "index_id")} | {
            "entries": kept, "omitted_poses": sorted(omitted)} | extra, "index_id")
    for name, (source, expected) in copies.items():
        target = Path(destination) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            actual = jobs._hash_file(source, copy_to=stream)
        if actual != {k: expected[k] for k in ("bytes", "sha256")}:
            raise BalagError("Receiver cache changed during freeze.")
    for name, value in metadata.items():
        target = Path(destination) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(jobs._json(value))
    return [*copies, *metadata]


def verify_inventory(root, request, names):
    """Imported cache closure is exact; no hidden/stale generation is accepted."""
    actual = {n for n in names if n.startswith("spatial-cache/")}
    if not actual:
        return
    if "spatial" not in request:
        raise BalagError("Ordinary source job cannot import a receiver cache.")
    generation, binding, index, _ = state(root, request)
    prefix = "spatial-cache/" + binding["binding_id"] + "/"
    expected = {"spatial-cache/resolution.json", "spatial-cache/current.json",
                prefix + "binding.json", prefix + "index.json"}
    for pose_id, row in index["entries"].items():
        paths = entry(generation, binding, request, pose_id, row)
        expected.update(prefix + p.name for p in paths.values())
    if "blocks" in index:
        from .spatial_job_blocks import inventory
        expected.update(prefix + n for n in inventory(generation, binding, request, index["blocks"]))
    if "room_seeds" in index:
        from .spatial_room_seed import entry as seed_entry
        resolution = _read(Path(root) / "spatial-cache/resolution.json", "resolution_id")
        expected.update(prefix + seed_entry(generation, binding, request, pose_id, row, resolution).name
                        for pose_id, row in index["room_seeds"].items())
    if actual != expected:
        raise BalagError("Receiver checkpoint cache inventory is not closed over its verified entries.")
