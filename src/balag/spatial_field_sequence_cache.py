"""Pure source-bound field checkpoints, independently inspected before adoption."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field_export import write_json
from .spatial_field_sequence import (
    validate_plan,
    semantic_id,
    child_plan,
    MAX_BYTES,
    MAX_PLAN_BYTES,
)
from .spatial_field_stream import same_source_plan
from .spatial_field_stream_export import read_export
from .job_transport import _publish_new

CONTRACT = "spatial-field-sequence-cache-v1"


@contextmanager
def locked(directory):
    root = _directory(directory)
    try:
        fd = os.open(root / "cache.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise BalagError("Cannot open a regular field sequence lock.") from None
    try:
        state = os.fstat(fd)
        if not stat.S_ISREG(state.st_mode) or state.st_nlink != 1:
            raise BalagError("Field sequence lock must be a regular unlinked file.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BalagError("Another worker owns this field sequence cache.") from None
        yield root
    finally:
        os.close(fd)


def _marker(value, published=None):
    result = {
        "contract": CONTRACT,
        "plan_id": value["id"],
        "semantic_id": semantic_id(value),
        "published_export_id": published,
    }
    return {**result, "id": digest(result)}


def initialize(directory, value):
    validate_plan(value)
    directory = Path(os.path.abspath(directory))
    parent = _directory(directory.parent)
    if directory.exists() or directory.is_symlink():
        with locked(directory):
            stored, marker = read_binding(directory)
            if marker["semantic_id"] != semantic_id(value):
                raise BalagError(
                    "Field sequence cache binds different source/profile/work; use a new cache."
                )
            if stored is None:
                raise BalagError(
                    "Completed cache refers to a published export; restore that export or use a new cache."
                )
            _inspect(directory)
        return directory
    with tempfile.TemporaryDirectory(prefix=".sequence-cache-", dir=parent) as folder:
        stage = Path(folder) / "cache"
        stage.mkdir()
        (stage / "bundle").mkdir()
        (stage / "bundle/chunks").mkdir()
        (stage / "attempts").mkdir()
        (stage / "cache.lock").touch(mode=0o600)
        write_json(stage / "bundle/plan.json", value, maximum=MAX_PLAN_BYTES)
        write_json(stage / "cache.json", _marker(value))
        _publish_new(stage, directory)
    return directory


def read_binding(directory):
    root = _directory(directory)
    marker = read_json(root / "cache.json", 16384)
    if (
        set(marker) != {"contract", "plan_id", "semantic_id", "published_export_id", "id"}
        or marker["contract"] != CONTRACT
        or marker["id"] != digest({k: v for k, v in marker.items() if k != "id"})
        or any(
            not isinstance(marker[k], str) or not re.fullmatch("[a-f0-9]{64}", marker[k])
            for k in ("plan_id", "semantic_id")
        )
        or marker["published_export_id"] is not None
        and (
            not isinstance(marker["published_export_id"], str)
            or not re.fullmatch("[a-f0-9]{64}", marker["published_export_id"])
        )
    ):
        raise BalagError("Invalid field sequence cache binding.")
    names = {p.name for p in root.iterdir()}
    if not {"cache.json", "cache.lock", "attempts"} <= names or names - {
        "cache.json",
        "cache.lock",
        "attempts",
        "bundle",
    }:
        raise BalagError("Field sequence cache inventory differs.")
    _directory(root / "attempts")
    if "bundle" not in names:
        if marker["published_export_id"] is None:
            raise BalagError("Field sequence cache lost its unpublished bundle.")
        return None, marker
    bundle = _directory(root / "bundle")
    value = validate_plan(read_json(bundle / "plan.json", MAX_PLAN_BYTES))
    if marker["plan_id"] != value["id"] or marker["semantic_id"] != semantic_id(value):
        raise BalagError("Field sequence cache plan/semantic identity differs.")
    return value, marker


def _inspect(directory):
    root = _directory(directory)
    value, marker = read_binding(root)
    if value is None:
        return {
            "contract": CONTRACT,
            "state": "published_reference_only",
            "plan_id": marker["plan_id"],
            "published_export_id": marker["published_export_id"],
            "scope": "Reference only; published bytes must be restored and inspected separately.",
        }
    bundle = _directory(root / "bundle")
    chunks = _directory(bundle / "chunks")
    if {p.name for p in bundle.iterdir()} - {
        "plan.json",
        "chunks",
        "receipt.json",
        "stereo.mp3",
        "binaural.mp3",
        "ATTRIBUTION.txt",
    }:
        raise BalagError("Unexpected field sequence bundle work.")
    rows = value["work"]["chunks"]
    declared = {r["key"] for r in rows}
    if not {p.name for p in chunks.iterdir()} <= declared:
        raise BalagError("Unexpected or incomplete directory claimed as a field checkpoint.")
    complete = []
    pending = []
    total = 0
    for row in rows:
        path = chunks / row["key"]
        if not path.exists() and not path.is_symlink():
            pending.append(row["index"])
            continue
        record, actual = read_export(path)
        if not same_source_plan(actual, child_plan(value, row["index"])):
            raise BalagError("Completed field checkpoint binds different source/profile/work.")
        amount = (
            sum(f["bytes"] for f in record["files"].values())
            + jobs._hash_file(path / "receipt.json")["bytes"]
        )
        total += amount
        complete.append(
            {
                "index": row["index"],
                "key": row["key"],
                "output_frames": row["output_frames"],
                "export_id": record["id"],
                "plan_id": actual["id"],
                "implementation": record["implementation"],
                "bytes": amount,
            }
        )
    # Failed work remains scratch, never a completed checkpoint. Bound real disk use.
    attempts = []
    scratch_bytes = 0
    for path in (root / "attempts").rglob("*"):
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            raise BalagError(
                "Field sequence incomplete work must contain regular files/directories."
            )
        if path.is_file():
            if st.st_nlink != 1:
                raise BalagError("Linked incomplete field work refuses.")
            scratch_bytes += st.st_size
        if path.parent == root / "attempts":
            attempts.append(path.name)
    if total + scratch_bytes > MAX_BYTES:
        raise BalagError(
            "Field sequence cache exceeds its512MiBactual bound; preserve/archive incomplete work."
        )
    cache_bytes = 0
    for path in root.rglob("*"):
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            raise BalagError("Sequence workspace contains a nonregular path.")
        if stat.S_ISREG(st.st_mode):
            if st.st_nlink != 1:
                raise BalagError("Sequence workspace contains linked files.")
            cache_bytes += st.st_size
    if cache_bytes > MAX_BYTES:
        raise BalagError(
            "Field sequence workspace exceeds512MiB; preserve/archive incomplete work."
        )
    return {
        "contract": CONTRACT,
        "state": "chunks_complete" if not pending else "partial",
        "plan_id": value["id"],
        "semantic_id": marker["semantic_id"],
        "completed_chunks": complete,
        "pending_indices": pending,
        "chunk_bytes": total,
        "cache_bytes": cache_bytes,
        "retained_incomplete_attempts": attempts,
        "retained_incomplete_bytes": scratch_bytes,
        "scope": "Inspected closed chunk PCM/receipts; pending or failed work is not a completed sequence.",
    }


def adopt(directory, index, source):
    """Freeze a verified externally restored chunk without changing its receipt."""
    with locked(directory) as root:
        value, _ = read_binding(root)
        if value is None:
            raise BalagError("Cannot adopt into a published-reference cache.")
        expected = child_plan(value, index)
        record, actual = read_export(source)
        if not same_source_plan(actual, expected):
            raise BalagError("Restored checkpoint binds different source/profile/work.")
        target = root / "bundle/chunks" / value["work"]["chunks"][index]["key"]
        if target.exists() or target.is_symlink():
            old, old_plan = read_export(target)
            if old != record or old_plan != actual:
                raise BalagError(
                    "An existing checkpoint cannot be overwritten by a different receipt."
                )
            return _inspect(root)
        state = _inspect(root)
        amount = (
            sum(f["bytes"] for f in record["files"].values())
            + jobs._hash_file(Path(source) / "receipt.json")["bytes"]
        )
        if state["chunk_bytes"] + state["retained_incomplete_bytes"] + amount > MAX_BYTES:
            raise BalagError("Adopting this checkpoint exceeds the512MiBcache bound.")
        attempt = root / "attempts" / ("adopt-" + uuid.uuid4().hex[:12])
        attempt.mkdir()
        stage = attempt / "chunk"
        stage.mkdir()
        for name in set(record["files"]) | {"receipt.json"}:
            with (stage / name).open("xb") as output:
                jobs._hash_file(Path(source) / name, copy_to=output, maximum=128 * 1024**2)
        if read_export(stage) != (record, actual):
            raise BalagError("Checkpoint changed while freezing for adoption.")
        _publish_new(stage, target)
        attempt.rmdir()
        return _inspect(root)


def inspect_cache(directory):
    with locked(directory) as root:
        return _inspect(root)


def create(job, profile, output):
    """Pure public initialization from a verified canonical source job."""
    from .spatial_field_sequence import plan

    job = _directory(job)
    output = Path(os.path.abspath(output))
    if output.is_relative_to(job):
        raise BalagError("Field sequence work must be outside the immutable source job.")
    initialize(output, plan(job, profile, max_bytes=MAX_PLAN_BYTES))
    return inspect_cache(output)
