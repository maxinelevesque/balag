"""Indexed sequence snapshots reuse qualified per-chunk capsules; no large call blob."""

from contextlib import nullcontext
import os
from pathlib import Path
import re
import tempfile

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field_export import write_json
from .spatial_field_sequence import MAX_BYTES, MAX_PLAN_BYTES
from .field_validation import validate_plan, semantic_id, transaction
from .spatial_field_sequence_cache import locked, read_binding, _inspect, inspect_cache
from .spatial_field_sequence_export import read_export as read_sequence
from .spatial_field_transport import export_capsule, import_capsule
from .job_transport import _publish_new

CONTRACT = "spatial-field-sequence-snapshot-v1"
CONTENT = {
    "export": {"plan.json", "receipt.json", "stereo.mp3", "binaural.mp3", "ATTRIBUTION.txt"},
    "cache": {"plan.json", "cache.json"},
}


def _copy(source, target, expected):
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        actual = jobs._hash_file(source, copy_to=stream, maximum=128 * 1024**2)
    if actual != expected:
        raise BalagError("Sequence snapshot input changed during copying.")


@transaction
def freeze(directory, output, *, kind="export"):
    if kind not in CONTENT:
        raise BalagError("Sequence snapshot kind must be cache or export.")
    source = _directory(directory)
    output = Path(os.path.abspath(output))
    parent = _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(source):
        raise BalagError("Sequence snapshot requires a new directory outside its input.")
    context = locked(source) if kind == "cache" else nullcontext(source)
    with context, tempfile.TemporaryDirectory(prefix=".sequence-freeze-", dir=parent) as folder:
        stage = Path(folder) / "snapshot"
        stage.mkdir()
        (stage / "content").mkdir()
        (stage / "chunks").mkdir()
        omitted = {}
        if kind == "cache":
            state = _inspect(source)
            value, marker = read_binding(source)
            if value is None or marker["published_export_id"] is not None:
                raise BalagError(
                    "Restore/freeze the published export instead of its reference-only cache."
                )
            bundle = source / "bundle"
            indices = [r["index"] for r in state["completed_chunks"]]
            expected_chunks = {r["index"]: r for r in state["completed_chunks"]}
            for path in (source / "attempts").rglob("*"):
                if path.is_file():
                    omitted[path.relative_to(source).as_posix()] = jobs._hash_file(
                        path, maximum=MAX_BYTES
                    )
            for name in ("receipt.json", "stereo.mp3", "binaural.mp3", "ATTRIBUTION.txt"):
                if (bundle / name).exists():
                    omitted["bundle/" + name] = jobs._hash_file(bundle / name, maximum=32 * 1024**2)
            roots = {"plan.json": bundle / "plan.json", "cache.json": source / "cache.json"}
        else:
            record, value = read_sequence(source)
            bundle = source
            indices = list(range(len(value["work"]["chunks"])))
            expected_chunks = {r["index"]: r for r in record["chunks"]}
            roots = {name: source / name for name in CONTENT[kind]}
        if len(omitted) > 4096:
            raise BalagError("Too many incomplete sequence scratch files to describe.")
        files = {}
        for name, path in roots.items():
            expected = jobs._hash_file(path, maximum=32 * 1024**2)
            if kind == "export":
                if name == "receipt.json":
                    if read_json(path, MAX_PLAN_BYTES) != record:
                        raise BalagError("Sequence receipt changed while freezing.")
                elif record["files"][name] != expected:
                    raise BalagError("Sequence root file changed while freezing.")
            _copy(path, stage / "content" / name, expected)
            files["content/" + name] = expected
        rows = []
        for index in indices:
            row = value["work"]["chunks"][index]
            name = "chunks/" + row["key"] + ".tar.gz"
            capsule = export_capsule(
                bundle / "chunks" / row["key"], stage / name, profile_version=2
            )
            files[name] = {k: capsule[k] for k in ("bytes", "sha256")}
            if any(capsule[k] != expected_chunks[index][k] for k in ("export_id", "plan_id")):
                raise BalagError("Sequence checkpoint changed while freezing.")
            rows.append({"index": index, "key": row["key"], "file": name, "capsule": capsule})
            if sum(v["bytes"] for v in files.values()) > MAX_BYTES:
                raise BalagError("Sequence indexed snapshot exceeds512MiB.")
        manifest = {
            "contract": CONTRACT,
            "kind": kind,
            "plan_id": value["id"],
            "semantic_id": semantic_id(value),
            "files": files,
            "chunks": rows,
            "export_id": record["id"] if kind == "export" else None,
            "omitted_unclaimed_work": omitted,
            "scope": "Closed completed checkpoints and bound root metadata only. Incomplete DSP/codec scratch remains at the source and is explicitly omitted; it is never presented as reusable work.",
        }
        manifest["snapshot_id"] = digest(manifest)
        write_json(stage / "manifest.json", manifest, maximum=MAX_PLAN_BYTES)
        if (
            sum(v["bytes"] for v in files.values())
            + jobs._hash_file(stage / "manifest.json")["bytes"]
            > MAX_BYTES
        ):
            raise BalagError("Sequence snapshot index and payload exceed512MiB.")
        receipt = inspect_snapshot(
            stage,
            expected_snapshot_id=manifest["snapshot_id"],
            expected_sha256=jobs._hash_file(stage / "manifest.json")["sha256"],
        )
        _publish_new(stage, output)
    return receipt


@transaction
def inspect_snapshot(directory, *, expected_snapshot_id, expected_sha256):
    root = _directory(directory)
    if any(
        not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v)
        for v in (expected_snapshot_id, expected_sha256)
    ):
        raise BalagError(
            "Sequence restore requires explicit snapshot and manifest SHA256 identities."
        )
    manifest_file = jobs._hash_file(root / "manifest.json", maximum=MAX_PLAN_BYTES)
    if manifest_file["sha256"] != expected_sha256:
        raise BalagError("Sequence snapshot manifest SHA256 differs.")
    value = read_json(root / "manifest.json", MAX_PLAN_BYTES)
    try:
        if (
            set(value)
            != {
                "contract",
                "kind",
                "plan_id",
                "semantic_id",
                "files",
                "chunks",
                "export_id",
                "omitted_unclaimed_work",
                "scope",
                "snapshot_id",
            }
            or value["contract"] != CONTRACT
            or value["kind"] not in CONTENT
            or value["snapshot_id"] != expected_snapshot_id
            or value["snapshot_id"]
            != digest({k: v for k, v in value.items() if k != "snapshot_id"})
        ):
            raise BalagError("Invalid sealed sequence snapshot index.")
        if (
            value["kind"] == "cache"
            and value["export_id"] is not None
            or value["kind"] == "export"
            and (
                not isinstance(value["export_id"], str)
                or not re.fullmatch("[a-f0-9]{64}", value["export_id"])
            )
        ):
            raise BalagError("Sequence snapshot export identity/kind differs.")
        if {p.name for p in root.iterdir()} != {"manifest.json", "content", "chunks"}:
            raise BalagError("Sequence snapshot directory inventory differs.")
        content = _directory(root / "content")
        chunk_root = _directory(root / "chunks")
        if {p.name for p in content.iterdir()} != CONTENT[value["kind"]]:
            raise BalagError("Sequence snapshot root-content inventory differs.")
        plan = validate_plan(read_json(content / "plan.json", MAX_PLAN_BYTES))
        if value["plan_id"] != plan["id"] or value["semantic_id"] != semantic_id(plan):
            raise BalagError("Sequence snapshot plan/source/work differs.")
        rows = value["chunks"]
        indices = [r["index"] for r in rows]
        if (
            any(type(i) is not int for i in indices)
            or indices != sorted(set(indices))
            or any(not 0 <= i < len(plan["work"]["chunks"]) for i in indices)
        ):
            raise BalagError("Sequence snapshot checkpoint indices differ.")
        if value["kind"] == "export" and indices != list(range(len(plan["work"]["chunks"]))):
            raise BalagError("Complete sequence snapshot is missing checkpoints.")
        if {p.name for p in chunk_root.iterdir()} != {r["key"] + ".tar.gz" for r in rows}:
            raise BalagError("Sequence snapshot capsule inventory differs.")
        names = {"content/" + n for n in CONTENT[value["kind"]]}
        for row in rows:
            selected = plan["work"]["chunks"][row["index"]]
            name = "chunks/" + selected["key"] + ".tar.gz"
            if (
                set(row) != {"index", "key", "file", "capsule"}
                or row["key"] != selected["key"]
                or row["file"] != name
            ):
                raise BalagError("Sequence snapshot checkpoint key/path differs.")
            names.add(name)
            cap = row["capsule"]
            if (
                set(cap) != {"contract", "export_id", "plan_id", "bytes", "sha256"}
                or cap["contract"] != "spatial-field-stream-capsule-v1"
                or any(
                    not isinstance(cap[k], str) or not re.fullmatch("[a-f0-9]{64}", cap[k])
                    for k in ("export_id", "plan_id", "sha256")
                )
            ):
                raise BalagError("Sequence snapshot field capsule identity differs.")
            if value["files"][name] != {k: row["capsule"][k] for k in ("bytes", "sha256")}:
                raise BalagError("Sequence snapshot capsule hash binding differs.")
        if set(value["files"]) != names:
            raise BalagError("Sequence snapshot closed file index differs.")
        total = manifest_file["bytes"]
        for name, expected in value["files"].items():
            if jobs._hash_file(root / name, maximum=128 * 1024**2) != expected:
                raise BalagError("Sequence snapshot payload bytes differ.")
            total += expected["bytes"]
        if total > MAX_BYTES:
            raise BalagError("Sequence snapshot exceeds512MiB.")
        return {
            "contract": CONTRACT,
            "kind": value["kind"],
            "snapshot_id": value["snapshot_id"],
            "plan_id": value["plan_id"],
            "export_id": value["export_id"],
            "manifest": manifest_file,
            "chunks": len(rows),
            "bytes": total,
            "omitted_incomplete_files": len(value["omitted_unclaimed_work"]),
        }
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid sequence snapshot shape or numerical binding.") from error


@transaction
def restore(directory, output, *, expected_snapshot_id, expected_sha256):
    source = _directory(directory)
    info = inspect_snapshot(
        source, expected_snapshot_id=expected_snapshot_id, expected_sha256=expected_sha256
    )
    value = read_json(source / "manifest.json", MAX_PLAN_BYTES)
    output = Path(os.path.abspath(output))
    parent = _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(source):
        raise BalagError("Sequence restore requires a new destination outside the snapshot.")
    with tempfile.TemporaryDirectory(prefix=".sequence-restore-", dir=parent) as folder:
        stage = Path(folder) / "restored"
        stage.mkdir()
        if value["kind"] == "cache":
            (stage / "bundle").mkdir()
            (stage / "attempts").mkdir()
            (stage / "cache.lock").touch(mode=0o600)
            bundle = stage / "bundle"
            _copy(
                source / "content/cache.json",
                stage / "cache.json",
                value["files"]["content/cache.json"],
            )
            _copy(
                source / "content/plan.json",
                bundle / "plan.json",
                value["files"]["content/plan.json"],
            )
        else:
            bundle = stage
            for name in CONTENT["export"]:
                _copy(source / "content" / name, bundle / name, value["files"]["content/" + name])
        (bundle / "chunks").mkdir()
        for row in value["chunks"]:
            cap = row["capsule"]
            restored = import_capsule(
                source / row["file"],
                bundle / "chunks" / row["key"],
                expected_export_id=cap["export_id"],
                expected_sha256=cap["sha256"],
                profile_version=2,
            )
            if restored["export_id"] != cap["export_id"] or restored["plan_id"] != cap["plan_id"]:
                raise BalagError("Restored field capsule plan identity differs.")
        if value["kind"] == "cache":
            observed = inspect_cache(stage)
            if [r["index"] for r in observed["completed_chunks"]] != [
                r["index"] for r in value["chunks"]
            ]:
                raise BalagError("Restored sequence checkpoint set differs.")
        else:
            record, _ = read_sequence(stage)
            if record["id"] != value["export_id"]:
                raise BalagError("Restored complete sequence export ID differs.")
        if (
            inspect_snapshot(
                source, expected_snapshot_id=expected_snapshot_id, expected_sha256=expected_sha256
            )
            != info
        ):
            raise BalagError("Sequence snapshot changed during restoration.")
        _publish_new(stage, output)
    return info
