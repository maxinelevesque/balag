"""Closed production field attachments; standard library only at worker bootstrap."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat

MAX_SOURCE = 512 * 1024**2
MAX_FIELD = 512 * 1024**2
MAX_CONTEXT = 8 * 1024**2
MAX_MANIFEST = 128 * 1024


def fact(path, maximum, *, empty=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or not (0 if empty else 1) <= before.st_size <= maximum
        ):
            raise ValueError("Field attachment must be a bounded single-link regular file")
        result = {
            "bytes": before.st_size,
            "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
        }
        after = os.fstat(fd)
        named = os.stat(path, follow_symlinks=False)
        for state in (after, named):
            if any(
                getattr(before, k) != getattr(state, k)
                for k in ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
            ):
                raise ValueError("Field attachment changed during verification")
    return result


def bindings(directory, source_capsule):
    """Source and field data are independent attachments; no bulk RPC argument."""
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Field input must be a real directory")
    files, context_bytes, snapshot_bytes = {}, 0, 0
    for path in sorted(root.rglob("*")):
        state = path.lstat()
        if stat.S_ISDIR(state.st_mode):
            continue
        name = path.relative_to(root).as_posix()
        if name == "dispatch.json":
            maximum = MAX_MANIFEST
        elif name == "remote.json" or name.startswith("context/"):
            maximum = 4 * 1024**2
        elif name.startswith("snapshot/"):
            maximum = 128 * 1024**2
        else:
            raise ValueError("Unexpected production field attachment")
        files[name] = fact(path, maximum)
        if name.startswith("snapshot/"):
            snapshot_bytes += files[name]["bytes"]
        else:
            context_bytes += files[name]["bytes"]
    if (
        not {"dispatch.json", "remote.json", "context/session.json"} <= files.keys()
        or len(files) > 512
        or context_bytes > MAX_CONTEXT
        or snapshot_bytes > MAX_FIELD
    ):
        raise ValueError("Field context/checkpoint attachment bounds exceeded")
    return {"files": files, "source_capsule": fact(source_capsule, MAX_SOURCE)}


def dispatch(directory, source_capsule):
    root = Path(directory)
    actual = bindings(root, source_capsule)
    fd = os.open(root / "dispatch.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    if {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} != actual["files"][
        "dispatch.json"
    ]:
        raise ValueError("Dispatch changed during its bounded read")

    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise ValueError("Duplicate field dispatch key")
            result[key] = item
        return result

    value = json.loads(raw, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("Field dispatch must be an object")
    if (
        set(value)
        != {
            "contract",
            "handle_id",
            "request_id",
            "target_request_id",
            "plan_id",
            "source_commit",
            "source_capsule",
            "snapshot",
            "stop_after_chunks",
            "files",
            "id",
        }
        or value["contract"] != "production-field-dispatch-v1"
    ):
        raise ValueError("Unknown field dispatch contract")
    digest = hashlib.sha256(
        json.dumps(
            {k: v for k, v in value.items() if k != "id"},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()
    if (
        value["id"] != digest
        or value["source_capsule"] != actual["source_capsule"]
        or value["files"] != {k: v for k, v in actual["files"].items() if k != "dispatch.json"}
    ):
        raise ValueError("Field dispatch bytes differ from their sealed input")
    if any(
        not isinstance(value[k], str) or not re.fullmatch("[a-f0-9]{64}", value[k])
        for k in ("handle_id", "request_id", "target_request_id", "plan_id")
    ):
        raise ValueError("Field dispatch requires exact source/request identities")
    stop = value["stop_after_chunks"]
    if stop is not None and (type(stop) is not int or not 0 <= stop <= 128):
        raise ValueError("Field checkpoint boundary must be0..128 or omitted")
    if value["snapshot"] is not None and (
        not isinstance(value["snapshot"], dict)
        or value["snapshot"].get("kind") not in ("cache", "export")
    ):
        raise ValueError("Field checkpoint requires an explicit supported snapshot kind")
    if (
        not isinstance(value["source_commit"], str)
        or len(value["source_commit"]) != 40
        or any(c not in "0123456789abcdef" for c in value["source_commit"])
    ):
        raise ValueError("Field dispatch requires its exact committed implementation")
    return value
