"""Bootstrap-safe surround metadata and independently mounted field bindings."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from scripts.field_job_mount import fact
from scripts.surround_export_mount import bindings as field_bindings

MAX_CONTEXT = 8 * 1024**2
MAX_DISPATCH = 128 * 1024


def directory(path):
    path = Path(os.path.abspath(path))
    parent = Path(path.anchor)
    for part in path.parts[1:]:
        parent /= part
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise ValueError("Surround mounts require real directory paths")
    return path


def _paths(root, maximum, allowed_directory):
    """Reject excess/unknown entries while scanning, before materializing a tree."""
    pending, count = [root], 0
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                count += 1
                if count > maximum:
                    raise ValueError("Surround attachment inventory exceeds its entry bound")
                path = Path(entry.path)
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    if not re.fullmatch(allowed_directory, path.relative_to(root).as_posix()):
                        raise ValueError("Unexpected surround attachment directory")
                    pending.append(path)
                elif stat.S_ISREG(mode):
                    yield path
                else:
                    raise ValueError("Surround attachments require regular unlinked files")


def bindings(metadata, field):
    root, field = directory(metadata), directory(field)
    rows, total = {}, 0
    for path in _paths(
        root, 16, r"context(/(fields|surround)(/[a-z][a-z0-9_-]{0,47}(/definition)?)?)?"
    ):
        name = path.relative_to(root).as_posix()
        if not re.fullmatch(
            r"dispatch\.json|remote\.json|context/session\.json|context/(fields|surround)/[a-z][a-z0-9_-]{0,47}/definition/(request|profile|plan)\.json",
            name,
        ):
            raise ValueError("Unexpected surround metadata attachment")
        rows[name] = fact(path, MAX_DISPATCH if name == "dispatch.json" else 4 * 1024**2)
        total += rows[name]["bytes"]
        if total > MAX_CONTEXT:
            raise ValueError("Surround metadata exceeds8MiB")
    parents = {p.as_posix() for n in rows for p in Path(n).parents if p.as_posix() != "."}
    if any(
        p.relative_to(root).as_posix() not in parents
        for p in root.rglob("*")
        if stat.S_ISDIR(p.lstat().st_mode)
    ):
        raise ValueError("Unexpected surround metadata directory")
    if (
        len(rows) != 9
        or not {"dispatch.json", "remote.json", "context/session.json"} <= rows.keys()
        or total > MAX_CONTEXT
    ):
        raise ValueError("Surround metadata inventory or bound differs")
    # The qualified field binder may sort its input; cap that traversal before
    # it allocates a list. Only two directories and134files are legal here.
    for _ in _paths(field, 136, r"content|chunks"):
        pass
    return {"files": rows, "field_files": field_bindings(field)}


def dispatch(metadata, field):
    root = directory(metadata)
    actual = bindings(root, field)
    fd = os.open(root / "dispatch.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        raw = source.read(MAX_DISPATCH + 1)
    if {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} != actual["files"][
        "dispatch.json"
    ]:
        raise ValueError("Surround dispatch changed during reading")

    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ValueError("Duplicate surround dispatch key")
            result[k] = v
        return result

    value = json.loads(raw, object_pairs_hook=pairs)
    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "contract",
            "handle_id",
            "request_id",
            "target_request_id",
            "plan_id",
            "source_commit",
            "snapshot",
            "files",
            "field_files",
            "id",
        }
        or value["contract"] != "production-surround-dispatch-v1"
    ):
        raise ValueError("Unknown surround dispatch contract")
    sealed = hashlib.sha256(
        json.dumps(
            {k: v for k, v in value.items() if k != "id"},
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()
    if (
        value["id"] != sealed
        or value["files"] != {k: v for k, v in actual["files"].items() if k != "dispatch.json"}
        or value["field_files"] != actual["field_files"]
    ):
        raise ValueError("Surround dispatch attachments differ from their sealed bytes")
    for name in ("handle_id", "request_id", "target_request_id", "plan_id", "source_commit"):
        if not isinstance(value[name], str) or not re.fullmatch(
            "[a-f0-9]{40}" if name == "source_commit" else "[a-f0-9]{64}", value[name]
        ):
            raise ValueError("Surround dispatch requires exact committed request identities")
    if not isinstance(value["snapshot"], dict) or value["snapshot"].get("kind") != "export":
        raise ValueError("Surround requires a completed field snapshot")
    return value
