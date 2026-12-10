"""Bounded multi-part qualification evidence, reusing the existing pack format.

Only qualification artifacts use this container. Engine source and production
capsule limits are unchanged. Every inner and outer archive retains its original
512-file/byte/security checks; the expanded workspace has separate aggregate caps.
"""

import hashlib
import json
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile

from scripts import expanded_transport as transport

MAX_FILES = 4096
MAX_BYTES = transport.MAX_PACK_BYTES
PART_FILES = 256
PART_BYTES = 128 * 1024 * 1024
INDEX = "qualification-parts.json"


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            h.update(block)
    return h.hexdigest()


def _extract(path, output):
    transport.inspect_pack(path)
    output.mkdir()
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            target = output / member.name.removeprefix(transport.PREFIX + "/")
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open("xb") as destination:
                shutil.copyfileobj(source, destination, 1024 * 1024)


def pack(output, archive, commit, *, _directory=False):
    """Partition without deleting or rewriting any original evidence file."""
    transport.validate_commit(commit)
    if type(_directory) is not bool:
        raise ValueError("Explicit qualification container mode required")
    output, archive = Path(output), Path(archive)
    if output.is_symlink() or not output.is_dir():
        raise ValueError("Qualification output must be a real directory")
    files, total = {}, 0
    for path in sorted(output.rglob("*")):
        name = path.relative_to(output).as_posix()
        transport._public_pack_name(name)
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > PART_BYTES:
            raise ValueError("Qualification needs bounded regular, unlinked files")
        total += info.st_size
        if len(files) >= MAX_FILES or total > MAX_BYTES:
            raise ValueError("Qualification aggregate exceeds fixed bounds")
        files[name] = {"bytes": info.st_size, "sha256": sha(path)}
    if not files or "attempt.json" not in files or INDEX in files:
        raise ValueError("Qualification needs an attempt and no reserved index")
    with tempfile.TemporaryDirectory(prefix="qualification-parts-", dir=archive.parent) as tmp:
        root = Path(tmp)
        container = root / "container"
        container.mkdir()
        shutil.copyfile(output / "attempt.json", container / "attempt.json")
        parts = {}
        pending = [n for n in files if n != "attempt.json"]
        while pending:
            chosen, used = [], 0
            while (
                pending
                and len(chosen) < PART_FILES
                and used + files[pending[0]]["bytes"] <= PART_BYTES
            ):
                name = pending.pop(0)
                chosen.append(name)
                used += files[name]["bytes"]
            assert chosen
            stage = root / "stage"
            stage.mkdir()
            for name in chosen:
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(output / name, target)
                if (
                    target.stat().st_size != files[name]["bytes"]
                    or sha(target) != files[name]["sha256"]
                ):
                    raise ValueError("Qualification file changed during packaging")
            name = f"part-{len(parts):03d}.tar.gz"
            parts[name] = {
                "receipt": transport.pack_output(stage, container / name, commit),
                "files": chosen,
            }
            shutil.rmtree(stage)
        index = {
            "contract": "qualification-parts-v1",
            "commit": commit,
            "files": files,
            "parts": parts,
            "total_bytes": total,
        }
        (container / INDEX).write_text(json.dumps(index, sort_keys=True, allow_nan=False) + "\n")
        if (container / "attempt.json").stat().st_size != files["attempt.json"]["bytes"] or sha(
            container / "attempt.json"
        ) != files["attempt.json"]["sha256"]:
            raise ValueError("Qualification attempt changed during packaging")
        if _directory:
            if archive.exists() or archive.is_symlink():
                raise ValueError("Qualification directory already exists")
            transport.publish_directory(container, archive)
            return None
        return transport.pack_output(container, archive, commit)


def unpack(archive, output, commit, *, _container=False):
    """Authenticate all partitions and publish one new bounded expanded workspace."""
    transport.validate_commit(commit)
    if type(_container) is not bool:
        raise ValueError("Explicit qualification container mode required")
    archive, output = Path(archive), Path(output)
    if output.exists() or output.is_symlink():
        raise ValueError("Qualification destination already exists")
    with tempfile.TemporaryDirectory(prefix="qualification-unpack-", dir=output.parent) as tmp:
        root = Path(tmp)
        if _container:
            container = archive
        else:
            _extract(archive, root / "container")
            container = root / "container"
        raw = (container / INDEX).read_bytes()
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("Qualification index exceeds bounds")
        index = json.loads(raw)
        if index["contract"] != "qualification-parts-v1" or index["commit"] != commit:
            raise ValueError("Qualification identity mismatch")
        files, parts = index["files"], index["parts"]
        if not 1 <= len(files) <= MAX_FILES or not 1 <= len(parts) <= MAX_FILES:
            raise ValueError("Qualification inventory exceeds bounds")
        total = 0
        for name, row in files.items():
            transport._public_pack_name(name)
            if type(row["bytes"]) is not int or not 0 <= row["bytes"] <= PART_BYTES:
                raise ValueError("Invalid qualification file size")
            total += row["bytes"]
        if total > MAX_BYTES or total != index["total_bytes"]:
            raise ValueError("Qualification expanded bytes exceed bounds")
        expected = {"attempt.json", INDEX, *parts}
        if _container:
            expected.add("collection.json")
        if {p.name for p in container.iterdir()} != expected:
            raise ValueError("Unexpected qualification container entry")
        expanded = root / "expanded"
        expanded.mkdir()
        shutil.copyfile(container / "attempt.json", expanded / "attempt.json")
        seen = {"attempt.json"}
        for number, (name, row) in enumerate(sorted(parts.items())):
            if name != f"part-{number:03d}.tar.gz":
                raise ValueError("Invalid qualification partition name")
            packet = container / name
            receipt = row["receipt"]
            transport._receipt(receipt, commit)
            if packet.stat().st_size != receipt["bytes"] or sha(packet) != receipt["sha256"]:
                raise ValueError("Qualification partition bytes changed")
            stage = root / "stage"
            _extract(packet, stage)
            actual = {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()}
            if (
                actual != set(row["files"])
                or len(actual) != receipt["files"]
                or actual & seen
                or not actual <= files.keys()
            ):
                raise ValueError("Duplicate or unexpected qualification files")
            for relative in actual:
                target = expanded / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(stage / relative, target)
            seen.update(actual)
            shutil.rmtree(stage)
        if seen != set(files):
            raise ValueError("Missing qualification evidence")
        for name, row in files.items():
            path = expanded / name
            if path.stat().st_size != row["bytes"] or sha(path) != row["sha256"]:
                raise ValueError("Qualification evidence binding mismatch")
        expanded.rename(output)
    return {"files": len(files), "bytes": total, "parts": len(parts)}
