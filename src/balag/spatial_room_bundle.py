"""Bounded closed response bundles for ordinary spatial jobs; no DSP imports."""

from contextlib import contextmanager
import hashlib
import io
from pathlib import Path
import re
import tarfile
import tempfile

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_room_rebind import plan as response_plan, rebind as response_rebind
from .spatial_room_scene import normalize

MAX_BYTES = 16 * 1024**2
MAX_MEMBER = 512 * 1024
LEAF = re.compile(r"[a-z][a-z0-9_.-]{0,126}\Z")
CONTRACT = "spatial-job-room-responses-v1"


def bound(objects):
    if type(objects) is not int or not 1 <= objects <= 16:
        raise BalagError("Room response bundles require1..16point objects.")
    return ((128 * 1024 + objects * (MAX_MEMBER + 3 * 115256 + 8 * 512) + 10239) // 10240) * 10240


def _files(receipt):
    receipt = Path(receipt)
    record = read_json(receipt, MAX_MEMBER)
    audio = receipt.with_name(receipt.name.removesuffix(".receipt.json") + ".wav")
    return record, {"receipt": receipt, "audio": audio,
                    **{name: receipt.parent / record["components"][name]["file"] for name in ("direct", "reflected")}}


@contextmanager
def opened(path, scene, pose_id, *, expected_runtime, expected_filter_metadata):
    """Verify every response and expose temporary files only inside this context."""
    from . import jobs

    value = normalize(scene)
    if pose_id not in {p["id"] for p in value["poses"]}:
        raise BalagError("Unknown room-bundle receiver pose.")
    before = jobs._hash_file(Path(path), maximum=MAX_BYTES)
    if before["bytes"] > bound(len(value["sources"])):
        raise BalagError("Room response bundle exceeds its declared object byte bound.")
    with tempfile.TemporaryDirectory(prefix="balag-room-bundle-") as temporary:
        root, actual = Path(temporary), {}
        try:
            with tarfile.open(path, "r:") as archive:
                for member in archive:
                    parts = member.name.split("/")
                    valid_name = member.name == "manifest.json" or (len(parts) == 2
                        and parts[0] in {s["id"] for s in value["sources"]} and LEAF.fullmatch(parts[1]))
                    if (not valid_name or not member.isfile() or member.pax_headers
                            or member.name in actual or not 0 < member.size <= MAX_MEMBER or len(actual) >= 65):
                        raise BalagError("Room response bundle has unsafe, duplicate or out-of-bound members.")
                    target = root / member.name
                    target.parent.mkdir(exist_ok=True)
                    raw = archive.extractfile(member).read(MAX_MEMBER + 1)
                    if len(raw) != member.size:
                        raise BalagError("Room response bundle member is truncated.")
                    with target.open("xb") as stream:
                        stream.write(raw)
                    actual[member.name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                end = archive.offset
                archive.fileobj.seek(end)
                tail = archive.fileobj.read(MAX_BYTES + 1)
                if (before["bytes"] != ((end + 1024 + 10239) // 10240) * 10240 or any(tail)):
                    raise BalagError("Room response bundle has noncanonical trailing bytes.")
        except (tarfile.TarError, EOFError) as error:
            raise BalagError("Room response bundle is not a bounded plain TAR.") from error
        manifest = read_json(root / "manifest.json", 128 * 1024)
        if (set(manifest) != {"contract", "scene_id", "pose_id", "runtime", "filter_metadata", "responses", "id"}
                or manifest["id"] != digest({k: v for k, v in manifest.items() if k != "id"})
                or manifest["contract"] != CONTRACT or manifest["scene_id"] != digest(value)
                or manifest["pose_id"] != pose_id or manifest["runtime"] != expected_runtime
                or manifest["filter_metadata"] != expected_filter_metadata
                or not isinstance(manifest["responses"], dict)
                or set(manifest["responses"]) != {s["id"] for s in value["sources"]}):
            raise BalagError("Room response bundle differs from its scene/resolved receiver/runtime.")
        expected, responses = {"manifest.json"}, {}
        for source_id, row in manifest["responses"].items():
            if (not isinstance(row, dict) or set(row) != {"receipt_id", "response_id", "files"}
                    or not isinstance(row["files"], dict) or set(row["files"]) != {"receipt", "audio", "direct", "reflected"}):
                raise BalagError("Room response bundle requires four exact typed files per object.")
            for item in row["files"].values():
                if (not isinstance(item, dict) or set(item) != {"file", "bytes", "sha256"}
                        or not isinstance(item["file"], str) or item["file"].split("/")[0] != source_id
                        or item["file"] in expected or actual.get(item["file"]) != {k: item[k] for k in ("bytes", "sha256")}):
                    raise BalagError("Room response bundle typed file inventory is invalid.")
                expected.add(item["file"])
            receipt = root / row["files"]["receipt"]["file"]
            record, files = _files(receipt)
            if (record["receiver_kind"] != "measured_head" or record["id"] != row["receipt_id"]
                    or record["response_id"] != row["response_id"]
                    or any(path != root / row["files"][role]["file"] for role, path in files.items())):
                raise BalagError("Room response bundle receipt/component names or IDs differ.")
            response_plan(receipt, value, value, source_id, pose_id,
                          expected_runtime=expected_runtime, expected_filter_metadata=expected_filter_metadata)
            responses[source_id] = files["audio"]
        if set(actual) != expected or jobs._hash_file(Path(path), maximum=MAX_BYTES) != before:
            raise BalagError("Room response bundle contains undeclared members or changed during verification.")
        yield manifest, responses


def inspect(path, scene, pose_id, *, expected_runtime, expected_filter_metadata):
    with opened(path, scene, pose_id, expected_runtime=expected_runtime,
                expected_filter_metadata=expected_filter_metadata) as (manifest, _):
        return manifest


def pack(scene, pose_id, responses, output, *, runtime, filter_metadata):
    from . import jobs
    from .authoring import _directory
    from .job_transport import _publish_new

    value, output = normalize(scene), Path(output).absolute()
    _directory(output.parent)
    if output.exists() or output.is_symlink() or set(responses) != {s["id"] for s in value["sources"]}:
        raise BalagError("Room response packing needs a new file and exactly one response per object.")
    manifest = {"contract": CONTRACT, "scene_id": digest(value), "pose_id": pose_id,
                "runtime": runtime, "filter_metadata": filter_metadata, "responses": {}}
    inputs = {}
    for source_id, receipt in responses.items():
        response_plan(receipt, value, value, source_id, pose_id,
                      expected_runtime=runtime, expected_filter_metadata=filter_metadata)
        record, files = _files(receipt)
        row = {"receipt_id": record["id"], "response_id": record["response_id"], "files": {}}
        for role, path in files.items():
            if not LEAF.fullmatch(path.name):
                raise BalagError("Room response file needs a portable bounded basename.")
            name = source_id + "/" + path.name
            row["files"][role] = {"file": name, **jobs._hash_file(path, maximum=MAX_MEMBER)}
            inputs[name] = path
        manifest["responses"][source_id] = row
    manifest["id"] = digest(manifest)
    raw = jobs._json(manifest)
    if len(raw) > 128 * 1024:
        raise BalagError("Room response bundle manifest exceeds128KiB.")
    with tempfile.TemporaryDirectory(prefix=".room-pack-", dir=output.parent) as temporary:
        archive_path = Path(temporary) / "responses.tar"
        with tarfile.open(archive_path, "w:", format=tarfile.USTAR_FORMAT) as archive:
            for name in ["manifest.json", *sorted(inputs)]:
                data = raw if name == "manifest.json" else None
                item = tarfile.TarInfo(name)
                item.size = len(data) if data is not None else jobs._hash_file(inputs[name], maximum=MAX_MEMBER)["bytes"]
                item.mode = 0o600
                if data is not None:
                    archive.addfile(item, io.BytesIO(data))
                else:
                    with inputs[name].open("rb") as source:
                        archive.addfile(item, source)
        inspect(archive_path, value, pose_id, expected_runtime=runtime, expected_filter_metadata=filter_metadata)
        _publish_new(archive_path, output)
    return manifest


def rebind(path, origin_scene, origin_pose_id, target_scene, target_pose_id, output, *, runtime,
           filter_metadata, source_map=None):
    """Reuse exact physical kernels in a new musical/label context, explicitly."""
    target = normalize(target_scene)
    mapping = source_map if source_map is not None else {s["id"]: s["id"] for s in target["sources"]}
    if (not isinstance(mapping, dict) or set(mapping) != {s["id"] for s in target["sources"]}
            or any(not isinstance(v, str) for v in mapping.values()) or len(set(mapping.values())) != len(mapping)):
        raise BalagError("Room response reuse needs a closed one-to-one target/source mapping.")
    with opened(path, origin_scene, origin_pose_id, expected_runtime=runtime,
                expected_filter_metadata=filter_metadata) as (_, responses):
        with tempfile.TemporaryDirectory(prefix="balag-room-rebind-") as temporary:
            selected = {}
            for target_id, origin_id in mapping.items():
                if origin_id not in responses:
                    raise BalagError("Room response reuse references an unknown original object.")
                receipt = responses[origin_id].with_suffix(".receipt.json")
                args = (receipt, origin_scene, target, target_id, target_pose_id)
                binding = response_plan(*args, expected_runtime=runtime, expected_filter_metadata=filter_metadata)
                response_rebind(*args, Path(temporary) / target_id, expected_runtime=runtime,
                                expected_filter_metadata=filter_metadata, expected_plan_id=binding["id"])
                selected[target_id] = Path(temporary) / target_id / "response.receipt.json"
            return pack(target, target_pose_id, selected, output, runtime=runtime, filter_metadata=filter_metadata)
