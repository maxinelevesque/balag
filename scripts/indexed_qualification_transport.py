"""Indexed bounded return parts; no oversized outer gzip or widened old capsule."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from scripts import qualification_transport as qualified
from scripts import expanded_transport as transport

MAX_BYTES = 512 * 1024**2
MAX_COMPONENT_BYTES = transport.MAX_ARCHIVE_BYTES
MAX_INDEX_BYTES = 4 * 1024**2
CHUNK_BYTES = transport.CHUNK_BYTES
CONTRACT = "indexed-qualification-return-v1"


def ordered_files(value):
    return [
        "attempt.json",
        qualified.INDEX,
        *sorted(n for n in value["files"] if n not in ("attempt.json", qualified.INDEX)),
    ]


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def fact(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())
        assert stat.S_ISREG(before.st_mode) and before.st_nlink == 1
        assert 0 < before.st_size <= MAX_COMPONENT_BYTES
        row = {"bytes": before.st_size, "sha256": hashlib.file_digest(source, "sha256").hexdigest()}
        after = os.fstat(source.fileno())
        assert all(
            getattr(before, k) == getattr(after, k)
            for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        )
    return row


def receipt(value, commit):
    transport.validate_commit(commit)
    assert set(value) == {"contract", "commit", "files", "bytes", "expanded_bytes", "collection_id"}
    assert value["contract"] == CONTRACT and value["commit"] == commit
    assert value["collection_id"] == digest(
        {k: v for k, v in value.items() if k != "collection_id"}
    )
    assert isinstance(value["files"], dict) and 3 <= len(value["files"]) <= 20
    assert {"attempt.json", qualified.INDEX} <= value["files"].keys()
    total = 0
    for name, row in value["files"].items():
        assert name in ("attempt.json", qualified.INDEX) or re.fullmatch(
            r"part-[0-9]{3}\.tar\.gz", name
        )
        assert set(row) == {"bytes", "sha256"} and type(row["bytes"]) is int
        assert (
            0 < row["bytes"] <= (MAX_INDEX_BYTES if name.endswith(".json") else MAX_COMPONENT_BYTES)
        )
        assert re.fullmatch("[a-f0-9]{64}", row["sha256"])
        total += row["bytes"]
    assert total == value["bytes"] <= MAX_BYTES
    assert (
        type(value["expanded_bytes"]) is int and 0 < value["expanded_bytes"] <= qualified.MAX_BYTES
    )
    assert len(json.dumps(value).encode()) <= MAX_INDEX_BYTES
    return value


def inspect(directory, *, expected_commit, expected_collection_id):
    directory = Path(directory)
    assert directory.is_dir() and not directory.is_symlink()
    manifest = directory / "collection.json"
    assert manifest.stat().st_size <= MAX_INDEX_BYTES
    fact(manifest)
    value = receipt(json.loads(manifest.read_text()), expected_commit)
    assert value["collection_id"] == expected_collection_id
    assert {p.name for p in directory.iterdir()} == {"collection.json", *value["files"]}
    assert all(fact(directory / n) == f for n, f in value["files"].items())
    index = json.loads((directory / qualified.INDEX).read_text())
    assert index["contract"] == "qualification-parts-v1" and index["commit"] == expected_commit
    assert index["total_bytes"] == value["expanded_bytes"]
    assert set(value["files"]) == {"attempt.json", qualified.INDEX, *index["parts"]}
    for name, part in index["parts"].items():
        transport._receipt(part["receipt"], expected_commit)
        assert {k: part["receipt"][k] for k in ("bytes", "sha256")} == value["files"][name]
        assert transport.inspect_pack(directory / name) == part["receipt"]["files"]
    return value


def pack(output, directory, commit):
    directory = Path(directory)
    qualified.pack(output, directory, commit, _directory=True)
    files = {p.name: fact(p) for p in sorted(directory.iterdir())}
    index = json.loads((directory / qualified.INDEX).read_text())
    value = {
        "contract": CONTRACT,
        "commit": commit,
        "files": files,
        "bytes": sum(f["bytes"] for f in files.values()),
        "expanded_bytes": index["total_bytes"],
    }
    value["collection_id"] = digest(value)
    receipt(value, commit)
    with (directory / "collection.json").open("x") as target:
        target.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")
        target.flush()
        os.fsync(target.fileno())
    return inspect(directory, expected_commit=commit, expected_collection_id=value["collection_id"])


def unpack(directory, output, *, expected_commit, expected_collection_id):
    value = inspect(
        directory, expected_commit=expected_commit, expected_collection_id=expected_collection_id
    )
    result = qualified.unpack(directory, output, expected_commit, _container=True)
    assert (
        inspect(
            directory,
            expected_commit=expected_commit,
            expected_collection_id=expected_collection_id,
        )
        == value
    )
    return result


def stream(directory, value):
    directory = Path(directory)
    receipt(value, value["commit"])
    assert (
        inspect(
            directory,
            expected_commit=value["commit"],
            expected_collection_id=value["collection_id"],
        )
        == value
    )
    yield {"collection": value}
    for name in ordered_files(value):
        expected = value["files"][name]
        yield {"file": name}
        hashed, count = hashlib.sha256(), 0
        with (directory / name).open("rb") as source:
            while block := source.read(CHUNK_BYTES):
                count += len(block)
                hashed.update(block)
                yield block
        assert {"bytes": count, "sha256": hashed.hexdigest()} == expected
    yield {"complete": value["collection_id"]}


def receive(items, output, expected_commit):
    """Keep an incomplete incoming directory on failure; never accept missing parts."""
    output = Path(output)
    assert output.parent.is_dir() and not (output.exists() or output.is_symlink())
    stage = Path(tempfile.mkdtemp(prefix=".indexed-receiving-", dir=output.parent))
    iterator, sink, value = iter(items), None, None
    try:
        first = next(iterator)
        assert isinstance(first, dict) and set(first) == {"collection"}
        value = receipt(first["collection"], expected_commit)
        (stage / "collection.json").write_text(
            json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n"
        )
        names = iter(ordered_files(value))
        pending = next(names, None)
        current, count, hashed, done = None, 0, None, False
        for item in iterator:
            assert not done
            if isinstance(item, bytes):
                assert sink is not None and 0 < len(item) <= CHUNK_BYTES
                assert len(item) == min(CHUNK_BYTES, value["files"][current]["bytes"] - count)
                count += len(item)
                assert count <= value["files"][current]["bytes"]
                sink.write(item)
                hashed.update(item)
            else:
                if sink:
                    sink.flush()
                    os.fsync(sink.fileno())
                    sink.close()
                    sink = None
                    assert {"bytes": count, "sha256": hashed.hexdigest()} == value["files"][current]
                if set(item) == {"file"}:
                    assert item["file"] == pending and pending is not None
                    current, count, hashed = pending, 0, hashlib.sha256()
                    pending = next(names, None)
                    sink = (stage / current).open("xb")
                else:
                    assert (
                        set(item) == {"complete"}
                        and item["complete"] == value["collection_id"]
                        and pending is None
                    )
                    done = True
        assert done and sink is None
        inspect(
            stage, expected_commit=expected_commit, expected_collection_id=value["collection_id"]
        )
        transport.publish_directory(stage, output)
        return value
    finally:
        if sink:
            sink.close()
        close = getattr(iterator, "close", None)
        if callable(close):
            close()
        # Retain incomplete received parts and their externally-bound manifest.
        if stage.exists():
            print("INDEXED_QUALIFICATION_INCOMPLETE_RETAINED=" + stage.name, flush=True)
