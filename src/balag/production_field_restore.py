"""Portable derivative restoration with independent source and field identities."""

import os
from pathlib import Path
import re
import tempfile

from . import jobs, production_fields as fields, production_session as session
from . import production_field_remote as remote, production_field_adoption as adoption
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .field_validation import transaction
from .job_transport import import_job, _publish_new
from .spatial_field_sequence import MAX_BYTES, MAX_PLAN_BYTES
from .spatial_field_sequence_transport import inspect_snapshot


def _copy(source, target, maximum):
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        return jobs._hash_file(source, maximum=maximum, copy_to=stream)


@transaction
def restore(directory, source_capsule, source_sha256, snapshot, snapshot_id, sha256, output):
    for hashed in (source_sha256, snapshot_id, sha256):
        if not isinstance(hashed, str) or not re.fullmatch("[a-f0-9]{64}", hashed):
            raise BalagError(
                "Field restore requires explicit source, snapshot and manifest identities."
            )
    original = _directory(directory)
    handle = remote._handle(original)
    origin, selected = remote._context(original, handle)
    history = remote.controller._attempts(original, handle)
    packet = _directory(snapshot)
    info = inspect_snapshot(packet, expected_snapshot_id=snapshot_id, expected_sha256=sha256)
    if info["plan_id"] != origin["plan_id"]:
        raise BalagError("Restore snapshot differs from the saved field request.")
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    source_capsule = Path(os.path.abspath(source_capsule))
    if (
        output.exists()
        or output.is_symlink()
        or any(output.is_relative_to(p) or p.is_relative_to(output) for p in (original, packet))
        or source_capsule.is_relative_to(output)
    ):
        raise BalagError(
            "Restore needs a new directory outside its original handle and attachments."
        )
    needed = 3 * MAX_BYTES + 32 * 1024**2
    import shutil

    if shutil.disk_usage(output.parent).free < needed:
        raise BalagError(
            "Insufficient disk for independent source, snapshot and field restoration."
        )
    stage = Path(tempfile.mkdtemp(prefix=".field-restore-", dir=output.parent))
    try:
        imported = import_job(
            source_capsule,
            stage / "job",
            expected_job_id=handle["job_id"],
            expected_sha256=source_sha256,
        )
        state = jobs.status(stage / "job")
        if (
            state["invalid"]
            or imported["source_id"] != handle["source_id"]
            or state["verified_stages"].get("render", {}).get("receipt_id")
            != handle["render_receipt_id"]
        ):
            raise BalagError("Restored source differs from the exact canonical render requested.")
        studio = stage / "session"
        session.create(stage / "job", studio, id="recovered-field", title="Recovered field source")
        value = session._read(studio)
        request = jobs._seal(
            {
                **{k: v for k, v in origin.items() if k != "request_id"},
                "session_anchor": fields._anchor(value),
                "entry_id": value["active"],
            },
            "request_id",
        )
        field = studio / "fields" / handle["field_id"]
        definition = field / "definition"
        definition.mkdir(parents=True)
        (definition / "request.json").write_bytes(jobs._json(request))
        (definition / "plan.json").write_bytes(jobs._json(selected))
        (definition / "profile.json").write_bytes(jobs._json(selected["profile"]))
        catalog = jobs._seal(
            {
                "contract": fields.CONTRACT,
                "session_anchor": fields._anchor(value),
                "entries": [fields._header(request)],
            },
            "catalog_id",
        )
        remote.controller._save(studio, "fields.json", catalog)
        local = field / "remote"
        local.mkdir()
        names = ["remote.json", *("context/" + n for n in handle["context_files"])]
        for attempt in history:
            prefix = f"attempt-{attempt['index']:03d}"
            names.append(prefix + ".json")
            log = original / (prefix + ".log")
            if log.exists() or log.is_symlink():
                names.append(log.name)
        inventory, total = {}, 0
        for name in names:
            inventory[name] = _copy(original / name, local / name, 16 * 1024**2)
            total += inventory[name]["bytes"]
            if total > 16 * 1024**2:
                raise BalagError(
                    "Restored controller context/history exceeds16MiB; preserve the original evidence."
                )
        if remote._handle(local) != handle or remote._context(local, handle) != (origin, selected):
            raise BalagError("Saved field context changed while restoring.")
        source = local / "source"
        fact = _copy(source_capsule, source / "source.tar.gz", MAX_BYTES)
        if fact["sha256"] != source_sha256:
            raise BalagError("Source capsule changed while restoring.")
        binding = jobs._seal(
            {
                "contract": "production-field-source-v1",
                "handle_id": handle["handle_id"],
                **{k: handle[k] for k in ("job_id", "source_id", "render_receipt_id")},
                "archive": fact,
            },
            "id",
        )
        (source / "binding.json").write_bytes(jobs._json(binding))
        retained = local / "restored-snapshot"
        retained.mkdir()
        manifest = read_json(packet / "manifest.json", MAX_PLAN_BYTES)
        for name in ("manifest.json", *manifest["files"]):
            _copy(packet / name, retained / name, 128 * 1024**2)
        remote._empty_checkpoint_directory(retained)
        if (
            inspect_snapshot(retained, expected_snapshot_id=snapshot_id, expected_sha256=sha256)
            != info
        ):
            raise BalagError("Field snapshot changed while restoring.")
        location = jobs._seal(
            {
                "contract": "production-field-location-v1",
                "handle_id": handle["handle_id"],
                "origin_request_id": origin["request_id"],
                "target_request_id": request["request_id"],
                "session_path": "../../..",
                "job_path": "../../../../job",
            },
            "id",
        )
        (local / "location.json").write_bytes(jobs._json(location))
        adoption.adopt(
            studio, retained, id=handle["field_id"], snapshot_id=snapshot_id, sha256=sha256
        )
        remote._request(local)
        pointer = jobs._seal(
            {
                "contract": "production-field-reference-v1",
                "request_id": request["request_id"],
                "handle_id": handle["handle_id"],
                "path": "remote",
            },
            "id",
        )
        remote.controller._save(field, "remote-reference.json", pointer)
        receipt = jobs._seal(
            {
                "contract": "production-field-restore-v1",
                "handle_id": handle["handle_id"],
                "origin_request_id": origin["request_id"],
                "target_request_id": request["request_id"],
                "source_capsule": fact,
                "snapshot": info,
                "copied_controller_files": inventory,
                "location_id": location["id"],
                "scope": "Selected canonical source and field only; original session history retained as provenance, other variants/returns remain at origin. Provider liveness is unobserved.",
            },
            "id",
        )
        (stage / "restore.json").write_bytes(jobs._json(receipt))
        _publish_new(stage, output)
    except Exception as error:
        # Never delete an interrupted restore or any caller-supplied attachment.
        raise BalagError(
            "Field restore failed ("
            + type(error).__name__
            + ": "
            + str(error)[-1000:]
            + "); staged work retained at "
            + str(stage)
        ) from error
    target = output / "session/fields" / handle["field_id"] / "remote"
    return {
        "contract": receipt["contract"],
        "restore_id": receipt["id"],
        "directory": str(output),
        "session": str(output / "session"),
        "remote": str(target),
        "handle_id": handle["handle_id"],
        "process_liveness": "unobserved",
        "materialization": remote.inspect(target)["materialization"],
        "resume_command": ["balag", "production", "resume", str(target), "--json"],
    }
