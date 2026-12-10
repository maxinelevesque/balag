"""Pure verified receiver-block indices selected by the ordinary spatial cache.

Block files and per-pose indices are immutable. The existing generation index is
the only mutable selector, so ordinary capsule adoption needs no new dispatcher.
"""

from pathlib import Path
import hashlib
import re
import uuid

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_media import wave_info
from .spatial_production_scene import CHECKPOINT_FRAMES

INDEX = re.compile(r"b-[a-f0-9]{16}-[a-f0-9]{32}\.index\.json\Z")
LEAF = re.compile(r"b-[a-f0-9]{32}-[0-9]{8}-[0-9]{8}-[a-f0-9]{16}\.(wav|receipt\.json)\Z")
POLICY = "canonical-96000-output-frames-v1"


def leaf_allowed(name):
    return bool(INDEX.fullmatch(name) or LEAF.fullmatch(name))


def _pose_key(binding, pose):
    return digest({"binding_id": binding["binding_id"], "pose": pose})


def _bounds(request, interval):
    frames = request["geometry"]["frames"]
    if (not isinstance(interval, list) or len(interval) != 2 or any(type(v) is not int for v in interval)
            or not 0 <= interval[0] < interval[1] <= frames or interval[0] % CHECKPOINT_FRAMES
            or interval[1] != min(interval[0] + CHECKPOINT_FRAMES, frames)):
        raise BalagError("Receiver block is not one complete canonical checkpoint interval.")
    return interval


def _index_name(value, binding, pose):
    return "b-" + _pose_key(binding, pose)[:16] + "-" + value["index_id"][:32] + ".index.json"


def load_index(generation, binding, request, pose_id, pointer):
    from . import spatial_job_cache as cache, jobs

    pose = cache._pose(request, pose_id)
    name = pointer.get("file") if isinstance(pointer, dict) else None
    if (not isinstance(name, str) or not INDEX.fullmatch(name)
            or set(pointer) != {"file", "bytes", "sha256"}
            or jobs._hash_file(generation / name, maximum=cache.MAX_METADATA)
            != {k: pointer[k] for k in ("bytes", "sha256")}):
        raise BalagError("Receiver block-index pointer/hash differs from its bytes.")
    value = cache._read(generation / name, "index_id")
    if (set(value) != {"contract", "binding_id", "pose_id", "block_policy", "entries", "omitted_blocks", "index_id"}
            or value["contract"] != "spatial-completed-blocks-v1" or value["binding_id"] != binding["binding_id"]
            or value["pose_id"] != pose_id or value["block_policy"] != POLICY
            or name != _index_name(value, binding, pose)
            or not isinstance(value["entries"], dict) or len(value["entries"]) > 300
            or not isinstance(value["omitted_blocks"], list) or len(value["omitted_blocks"]) > 300):
        raise BalagError("Invalid bounded receiver block index.")
    for first, row in value["entries"].items():
        if not isinstance(row, dict) or first != str(_bounds(request, row.get("file_frames"))[0]):
            raise BalagError("Receiver block-index interval/key differs.")
    for interval in value["omitted_blocks"]:
        _bounds(request, interval)
        if str(interval[0]) in value["entries"]:
            raise BalagError("Receiver block is advertised as both omitted and complete.")
    return value


def entry(generation, binding, request, pose_id, row):
    from . import spatial_job_cache as cache, jobs

    pose = cache._pose(request, pose_id)
    interval = _bounds(request, row.get("file_frames"))
    key = digest({"binding_id": binding["binding_id"], "pose": pose, "file_frames": interval,
                  "block_policy": POLICY})
    if (set(row) != {"key", "file_frames", "files"} or row["key"] != key
            or not isinstance(row["files"], dict) or set(row["files"]) != {"audio", "receipt"}):
        raise BalagError("Receiver block key/files differ from its source/pose/clock binding.")
    paths = {}
    for role, suffix in (("audio", ".wav"), ("receipt", ".receipt.json")):
        item = row["files"][role]
        if not isinstance(item, dict) or set(item) != {"file", "bytes", "sha256"}:
            raise BalagError("Invalid receiver block file metadata.")
        name = item["file"]
        prefix = "b-" + _pose_key(binding, pose)[:32] + f"-{interval[0]:08d}-{interval[1]:08d}-"
        if (not isinstance(name, str) or not LEAF.fullmatch(name) or not name.startswith(prefix)
                or not name.endswith(suffix) or name != prefix + name[len(prefix):len(prefix) + 16] + suffix):
            raise BalagError("Receiver block file name/role differs from its pose/interval.")
        path = generation / name
        if jobs._hash_file(path) != {k: item[k] for k in ("bytes", "sha256")}:
            raise BalagError("Receiver block bytes changed.")
        paths[role] = path
    actual = wave_info(paths["audio"], sample_rate=48000, frames=interval[1] - interval[0])
    receipt = read_json(paths["receipt"], cache.MAX_METADATA)
    expected = {"contract": "spatial-receiver-block-v1", "binding_id": binding["binding_id"],
                "spatial_id": request["spatial"]["spatial_id"], "scene_id": request["spatial"]["scene_id"],
                "pose_id": pose_id, "pose": pose, "file_frames": interval, "block_policy": POLICY,
                "control_quantum_frames": request["spatial"]["scene"]["control_quantum_frames"],
                "source_render_receipt_id": binding["source_render_receipt_id"],
                "resolution_id": binding["resolution_id"], "sample_rate": 48000, "channels": 2,
                "pcm_sha256": actual["pcm_sha256"], "file_sha256": actual["sha256"]}
    if (not isinstance(receipt, dict) or receipt.get("id") != digest({k: v for k, v in receipt.items() if k != "id"})
            or any(receipt.get(k) != v for k, v in expected.items())):
        raise BalagError("Receiver block receipt differs from its actual source/runtime/pose/PCM.")
    from .spatial_stream import HISTORY, INTERPOLATION
    from .spatial_stream_metrics import combine
    statistics = receipt.get("statistics")
    if (receipt.get("history_policy") != HISTORY or receipt.get("kernel_interpolation") != INTERPOLATION
            or not isinstance(statistics, dict) or set(statistics) != {"mix", "sources", "kernel_trace_sha256", "global_control_intervals"}
            or not isinstance(statistics["sources"], dict)
            or set(statistics["sources"]) != {s["id"] for s in request["spatial"]["scene"]["sources"]}
            or not isinstance(statistics["kernel_trace_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", statistics["kernel_trace_sha256"])):
        raise BalagError("Receiver block lacks complete control/history/statistics bindings.")
    combine([statistics["mix"]], expected_frames=interval)
    final = request["geometry"]["frames"] - 1
    quantum = request["spatial"]["scene"]["control_quantum_frames"]
    count = min((interval[1] - 1) // quantum, (final - 1) // quantum) - min(interval[0] // quantum, (final - 1) // quantum) + 1
    if type(statistics["global_control_intervals"]) is not int or statistics["global_control_intervals"] != count:
        raise BalagError("Receiver block control count differs from the complete global intervals.")
    for observation in statistics["sources"].values():
        combine([observation], expected_frames=interval)
    return paths, receipt


class PoseBlocks:
    """One immutable source binding, already verified by the serial job worker."""

    def __init__(self, generation, binding, request, pose_id):
        from . import spatial_job_cache as cache

        if request["spatial"]["scene"]["schema_version"] not in (5, 6):
            raise BalagError("Receiver blocks require explicit production5or projection6scene.")
        self.generation, self.binding, self.request, self.pose_id = generation, binding, request, pose_id
        self.pose = cache._pose(request, pose_id)
        global_index = cache._read(generation / "index.json", "index_id")
        pointer = global_index.get("blocks", {}).get(pose_id)
        self.index = load_index(generation, binding, request, pose_id, pointer) if pointer else {
            "contract": "spatial-completed-blocks-v1", "binding_id": binding["binding_id"],
            "pose_id": pose_id, "block_policy": POLICY, "entries": {}, "omitted_blocks": []}
        self.index.pop("index_id", None)

    def hit(self, interval):
        _bounds(self.request, interval)
        row = self.index["entries"].get(str(interval[0]))
        if row is None:
            return None
        try:
            return entry(self.generation, self.binding, self.request, self.pose_id, row)
        except (BalagError, OSError, ValueError, TypeError, KeyError):
            return None

    def new_paths(self, interval):
        _bounds(self.request, interval)
        base = "b-" + _pose_key(self.binding, self.pose)[:32] + f"-{interval[0]:08d}-{interval[1]:08d}-" + uuid.uuid4().hex[:16]
        return {"audio": self.generation / (base + ".wav"), "receipt": self.generation / (base + ".receipt.json")}

    def publish(self, interval, paths):
        from . import jobs, spatial_job_cache as cache

        _bounds(self.request, interval)
        row = {"key": digest({"binding_id": self.binding["binding_id"], "pose": self.pose,
                              "file_frames": interval, "block_policy": POLICY}),
               "file_frames": interval, "files": {role: {"file": Path(path).name, **jobs._hash_file(path)}
                                                  for role, path in paths.items()}}
        entry(self.generation, self.binding, self.request, self.pose_id, row)
        self.index["entries"][str(interval[0])] = row
        self.index["omitted_blocks"] = [p for p in self.index["omitted_blocks"] if p != interval]
        value = cache._seal(self.index, "index_id")
        name = _index_name(value, self.binding, self.pose)
        raw = jobs._json(value)
        target = self.generation / name
        if target.exists() or target.is_symlink():
            if jobs._hash_file(target) != {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}:
                raise BalagError("Immutable block index conflicts; original was preserved.")
        else:
            with target.open("xb") as stream:
                stream.write(raw)
        global_index = cache._read(self.generation / "index.json", "index_id")
        if self.pose_id in global_index["entries"]:
            raise BalagError("A completed pose cannot be replaced by partial receiver blocks.")
        global_index["blocks"][self.pose_id] = {"file": name, **jobs._hash_file(target)}
        global_index["omitted_block_poses"] = [p for p in global_index["omitted_block_poses"] if p != self.pose_id]
        global_index.pop("index_id")
        cache._write(self.generation, "index.json", cache._seal(global_index, "index_id"))
        return row


def freeze(generation, binding, request, pointers, *, maximum, max_files):
    """Select optional block bytes; callers copy the returned closed inventory."""
    from . import jobs, spatial_job_cache as cache

    copies, metadata, selected, omitted_poses = {}, {}, {}, []
    for pose_id, pointer in sorted(pointers.items()):
        value = load_index(generation, binding, request, pose_id, pointer)
        kept, omitted = {}, {tuple(p) for p in value["omitted_blocks"]}
        reserve = cache.MAX_METADATA
        if maximum < reserve or max_files < 1:
            omitted_poses.append(pose_id)
            continue
        maximum -= reserve
        max_files -= 1
        for first, row in sorted(value["entries"].items(), key=lambda pair: int(pair[0])):
            try:
                paths, _ = entry(generation, binding, request, pose_id, row)
            except (BalagError, OSError, ValueError, TypeError, KeyError):
                omitted.add(tuple(row["file_frames"]))
                continue
            size = sum(item["bytes"] for item in row["files"].values())
            if size > maximum or max_files < 2:
                omitted.add(tuple(row["file_frames"]))
                continue
            maximum -= size
            max_files -= 2
            kept[first] = row
            for role, path in paths.items():
                copies[path.name] = (path, row["files"][role])
        value = cache._seal({k: v for k, v in value.items() if k not in ("entries", "omitted_blocks", "index_id")}
                           | {"entries": kept, "omitted_blocks": [list(p) for p in sorted(omitted)]}, "index_id")
        name = _index_name(value, binding, cache._pose(request, pose_id))
        raw = jobs._json(value)
        metadata[name] = value
        selected[pose_id] = {"file": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    return copies, metadata, selected, omitted_poses


def inventory(generation, binding, request, pointers):
    expected = set()
    for pose_id, pointer in pointers.items():
        value = load_index(generation, binding, request, pose_id, pointer)
        expected.add(pointer["file"])
        for row in value["entries"].values():
            paths, _ = entry(generation, binding, request, pose_id, row)
            expected.update(p.name for p in paths.values())
    return expected
