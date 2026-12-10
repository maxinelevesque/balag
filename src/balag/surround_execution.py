"""Guarded consumer-only worker over a saved, closed field; no synthesis path."""

import os
import hashlib
from pathlib import Path
import shutil
import stat
import sys
import traceback

from . import jobs
from .authoring import _directory
from .errors import BalagError
from .field_validation import transaction
from .render_journal import _atomic_json
from .spatial_field_sequence import MAX_BYTES, MAX_PLAN_BYTES


def _files(directory, *, allow_empty=False):
    rows = {}
    for path in sorted(Path(directory).rglob("*")):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError("Surround workspace contains linked or special work.")
        rows[path.relative_to(directory).as_posix()] = (
            {"bytes": 0, "sha256": hashlib.sha256(b"").hexdigest()}
            if allow_empty and info.st_size == 0
            else jobs._hash_file(path, maximum=MAX_BYTES)
        )
    if len(rows) > 4096 or sum(r["bytes"] for r in rows.values()) > MAX_BYTES:
        raise BalagError("Surround workspace inventory exceeds512MiB.")
    return rows


@transaction
def execute(directory, field_snapshot, output, work):
    from .spatial_binaural import _guard

    _guard()  # Before path access, numerical imports or source restoration.
    from .production_surround_remote import _handle, _context
    from .spatial_field_sequence_transport import restore, inspect_snapshot
    from .spatial_field_sequence_export import read_export as read_field
    from .spatial_surround import _from_sequence
    from .spatial_surround_export import identity, read_export
    from .spatial_surround_render import render
    from .spatial_surround_transport import export_capsule
    from scripts.surround_job_mount import dispatch

    inputs, packet = _directory(directory), _directory(field_snapshot)
    output, work = Path(os.path.abspath(output)), Path(os.path.abspath(work))
    for target in (output, work):
        _directory(target.parent)
        if (
            target.exists()
            or target.is_symlink()
            or any(target.is_relative_to(p) or p.is_relative_to(target) for p in (inputs, packet))
        ):
            raise BalagError("Surround output/work need new directories outside attachments.")
    if output.is_relative_to(work) or work.is_relative_to(output):
        raise BalagError("Surround output and work must be disjoint.")
    dispatched = dispatch(inputs, packet)
    handle = _handle(inputs)
    request, selected, field_request, field_plan = _context(inputs, handle)
    if any(
        dispatched[k] != v
        for k, v in (
            ("handle_id", handle["handle_id"]),
            ("request_id", request["request_id"]),
            ("plan_id", selected["id"]),
        )
    ):
        raise BalagError("Surround dispatch belongs to a different request/plan.")
    if 2 * selected["budget"]["maximum_derivative_bytes"] + 32 * 1024**2 > MAX_BYTES:
        raise BalagError("Surround return needs separate bounded failure/metadata capacity.")
    output.mkdir()
    work.mkdir()
    (output / "dispatch.json").write_bytes(jobs._json(dispatched))
    state = {
        "contract": "production-surround-worker-result-v1",
        "handle_id": handle["handle_id"],
        "request_id": request["request_id"],
        "dispatch_id": dispatched["id"],
        "source_commit": dispatched["source_commit"],
        "plan_id": selected["id"],
        **{k: request[k] for k in ("job_id", "source_id", "render_receipt_id", "source_export_id")},
        "snapshot": dispatched["snapshot"],
        "outcome": "started",
        "source_verified": False,
        "source_unchanged": False,
        "consumer": None,
    }
    source, final = work / "field", work / "consumer"
    before = None

    def save():
        fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _atomic_json(fd, "attempt.json", jobs._seal(state, "id"), MAX_PLAN_BYTES)
        finally:
            os.close(fd)

    save()
    try:
        prior = dispatched["snapshot"]
        observed = inspect_snapshot(
            packet,
            expected_snapshot_id=prior["snapshot_id"],
            expected_sha256=prior["manifest"]["sha256"],
        )
        if observed != prior or observed["export_id"] != request["source_export_id"]:
            raise BalagError("Surround field snapshot differs from the requested source.")
        restore(
            packet,
            source,
            expected_snapshot_id=prior["snapshot_id"],
            expected_sha256=prior["manifest"]["sha256"],
        )
        record, actual = read_field(source)
        if (
            actual != field_plan
            or record["implementation"] != field_request["implementation"]
            or record["id"] != request["source_export_id"]
            or request["implementation"] != identity()
            or _from_sequence(record, actual, selected["profile"]) != selected
        ):
            raise BalagError("Surround work requires its exact source, planner and exporter.")
        before = _files(source)
        state.update(source_verified=True, source_files_before=before)
        save()
        result = render(source, selected["profile"], final)
        consumer, actual = read_export(final)
        if actual != selected or consumer["implementation"] != request["implementation"]:
            raise BalagError("Surround worker produced a different consumer request.")
        state["execution"] = result["execution"]
        state["consumer"] = export_capsule(final, output / "consumer.tar.gz")
        state["outcome"] = "complete"
    except Exception as error:
        state.update(
            outcome="failed",
            error_type=type(error).__name__,
            error=str(error)[-2000:],
            traceback=traceback.format_exc()[-6000:],
        )
    finally:
        try:
            if before is not None:
                state["source_files_after"] = _files(source)
                state["source_unchanged"] = state["source_files_after"] == before
            # Keep real failed process output. There is only one render attempt
            # in a worker; retries reuse the field but start a fresh consumer.
            incomplete = sorted(work.glob(".surround-incomplete-*"))
            if len(incomplete) > 1:
                raise BalagError("Unexpected multiple surround render attempts.")
            if incomplete:
                rows = _files(incomplete[0], allow_empty=True)
                if (
                    sum(r["bytes"] for r in rows.values())
                    > selected["budget"]["maximum_derivative_bytes"]
                ):
                    raise BalagError(
                        "Failed surround media exceeds its declared derivative budget."
                    )
                shutil.copytree(incomplete[0], output / "incomplete")
                state["incomplete_files"] = rows
            if final.exists() and state["consumer"] is None:
                _files(final, allow_empty=True)
                shutil.copytree(final, output / "unpublished")
        except Exception as error:
            state.update(
                outcome="failed",
                preservation_error=type(error).__name__ + ": " + str(error)[-1500:],
            )
        if not state["source_unchanged"]:
            state["outcome"] = "failed"
        state["loaded_balag_files"] = {
            n: str(Path(m.__file__).resolve())
            for n, m in sys.modules.items()
            if (n == "balag" or n.startswith("balag.")) and getattr(m, "__file__", None)
        }
        save()
    return state
