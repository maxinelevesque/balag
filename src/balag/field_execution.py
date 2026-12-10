"""Guarded field-only worker over immutable canonical audio and typed checkpoints."""

import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys
import traceback

from . import jobs
from .authoring import _directory
from .errors import BalagError
from .field_validation import transaction, semantic_id
from .render_journal import _atomic_json
from .spatial_field_sequence import MAX_PLAN_BYTES, MAX_BYTES, plan
from . import spatial_field_sequence_cache as cache
from . import spatial_field_sequence_export as exports
from . import spatial_field_sequence_transport as transport


def _files(directory):
    result = {}
    for path in sorted(Path(directory).rglob("*")):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError("Canonical inventory contains linked or special work.")
        if info.st_size == 0 and path.name == "job.lock":
            result[path.relative_to(directory).as_posix()] = {
                "bytes": 0,
                "sha256": hashlib.sha256(b"").hexdigest(),
            }
        else:
            result[path.relative_to(directory).as_posix()] = jobs._hash_file(
                path, maximum=MAX_BYTES
            )
    return result


@transaction
def execute(directory, source_capsule, output, work):
    from .spatial_binaural import _guard

    _guard()  # Before paths, source import, native discovery or numerical imports.
    from .production_field_remote import _handle, _context, _empty_checkpoint_directory
    from .job_transport import import_job
    from .spatial_field_sequence_render import export
    from scripts.field_job_mount import dispatch

    inputs, output, work = _directory(directory), Path(output).absolute(), Path(work).absolute()
    _directory(output.parent)
    _directory(work.parent)
    source_path = Path(source_capsule).absolute()
    for target in (output, work):
        if (
            target.exists()
            or target.is_symlink()
            or target.is_relative_to(inputs)
            or inputs.is_relative_to(target)
            or source_path.is_relative_to(target)
        ):
            raise BalagError(
                "Field output/work require new directories outside the input attachments."
            )
    if output.is_relative_to(work) or work.is_relative_to(output):
        raise BalagError("Field output and work must be disjoint.")
    request_dispatch = dispatch(inputs, source_capsule)
    handle = _handle(inputs)
    request, selected = _context(inputs, handle)
    if any(
        request_dispatch[k] != value
        for k, value in (
            ("handle_id", handle["handle_id"]),
            ("request_id", request["request_id"]),
            ("plan_id", selected["id"]),
        )
    ):
        raise BalagError("Field dispatch belongs to another request/plan.")
    if selected["work"]["budget"]["maximum_derivative_bytes"] > MAX_BYTES - 16 * 1024**2:
        raise BalagError(
            "Public field return reserves16MiBfor metadata/failure retention; select a smaller range."
        )
    output.mkdir(parents=True, exist_ok=False)
    work.mkdir(parents=True, exist_ok=False)
    # A pre-render failure still has one payload beside attempt.json, so the
    # unchanged indexed wire contract can retain its failure report.
    (output / "dispatch.json").write_bytes(jobs._json(request_dispatch))
    state = {
        "contract": "production-field-worker-result-v1",
        "handle_id": handle["handle_id"],
        "request_id": request["request_id"],
        "dispatch_id": request_dispatch["id"],
        "source_commit": request_dispatch["source_commit"],
        "source_capsule": request_dispatch["source_capsule"],
        "job_id": request["job_id"],
        "source_id": request["source_id"],
        "render_receipt_id": request["render_receipt_id"],
        "plan_id": selected["id"],
        "outcome": "started",
        "source_unchanged": False,
        "snapshot": None,
        "field_state": "not_started",
        "newly_rendered_indices": [],
    }
    job, checkpoint, final = work / "job", work / "cache", work / "export"
    before = None

    def save():
        descriptor = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _atomic_json(descriptor, "attempt.json", jobs._seal(state, "id"), MAX_PLAN_BYTES)
        finally:
            os.close(descriptor)

    save()
    try:
        restored = import_job(
            source_capsule,
            job,
            expected_job_id=request["job_id"],
            expected_sha256=request_dispatch["source_capsule"]["sha256"],
        )
        source = jobs.status(job)
        if (
            source["invalid"]
            or restored["source_id"] != request["source_id"]
            or source["verified_stages"].get("render", {}).get("receipt_id")
            != request["render_receipt_id"]
        ):
            raise BalagError("Field work requires the exact verified canonical render.")
        before = _files(job)
        state.update(
            source_files_before=before,
            canonical_implementation_matches_current=source["implementation_matches"],
        )
        current = plan(job, selected["profile"], max_bytes=MAX_PLAN_BYTES)
        if semantic_id(current) != request["semantic_id"]:
            raise BalagError("Imported canonical source differs from requested field work.")
        prior = request_dispatch["snapshot"]
        if prior is not None:
            _empty_checkpoint_directory(inputs / "snapshot")
            destination = checkpoint if prior["kind"] == "cache" else final
            transport.restore(
                inputs / "snapshot",
                destination,
                expected_snapshot_id=prior["snapshot_id"],
                expected_sha256=prior["manifest"]["sha256"],
            )
            actual_plan = (
                cache.read_binding(checkpoint)[0]
                if prior["kind"] == "cache"
                else exports.read_export(final)[1]
            )
            if actual_plan != selected:
                raise BalagError("Restored field checkpoint differs from the exact requested plan.")
        if not final.exists():
            if request["implementation"] != exports.identity():
                raise BalagError("Unfinished field work requires its exact pinned field engine.")
            cache.initialize(checkpoint, selected)
            previous = cache.inspect_cache(checkpoint)
            state["reused_indices"] = [r["index"] for r in previous["completed_chunks"]]
        result = export(
            job,
            selected["profile"],
            checkpoint,
            final,
            stop_after_chunks=request_dispatch["stop_after_chunks"],
        )
        state["execution"] = result["execution"]
        if final.exists():
            record, actual = exports.read_export(final)
            state.update(
                field_state="complete",
                export_id=record["id"],
                preserved_implementation=record["implementation"]["id"],
            )
            indices = list(range(len(actual["work"]["chunks"])))
        else:
            inspected = cache.inspect_cache(checkpoint)
            state["field_state"] = inspected["state"]
            indices = [r["index"] for r in inspected["completed_chunks"]]
        state["newly_rendered_indices"] = [
            i for i in indices if i not in state.get("reused_indices", indices)
        ]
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
                state["source_files_after"] = _files(job)
                state["source_unchanged"] = state["source_files_after"] == before
            if final.exists():
                state["snapshot"] = transport.freeze(final, output / "snapshot", kind="export")
            elif checkpoint.exists():
                inspected = cache.inspect_cache(checkpoint)
                indices = [r["index"] for r in inspected["completed_chunks"]]
                state["field_state"] = inspected["state"]
                state["newly_rendered_indices"] = [
                    i for i in indices if i not in state.get("reused_indices", [])
                ]
                state["snapshot"] = transport.freeze(checkpoint, output / "snapshot", kind="cache")
                attempts = checkpoint / "attempts"
                if any(attempts.iterdir()):
                    # Only workspace-owned regular files; the core inspector refuses links.
                    cache.inspect_cache(checkpoint)
                    shutil.copytree(attempts, output / "incomplete")
        except Exception as error:
            state.update(
                outcome="failed",
                preservation_error=type(error).__name__ + ": " + str(error)[-1500:],
            )
        if not state["source_unchanged"]:
            state["outcome"] = "failed"
        state["loaded_balag_files"] = {
            name: str(Path(module.__file__).resolve())
            for name, module in sys.modules.items()
            if name.startswith("balag") and getattr(module, "__file__", None)
        }
        save()
    return state
