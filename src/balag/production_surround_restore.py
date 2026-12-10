"""Offline surround recovery from independently authenticated, closed attachments."""

import os
from pathlib import Path
import re
import shutil
import tempfile

from . import jobs, production_session as session, production_fields as fields
from . import production_surround as surround, production_surround_remote as remote
from . import production_field_adoption as adoption
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .field_validation import transaction
from .job_transport import import_job, _publish_new
from .spatial_field_sequence import MAX_BYTES, MAX_PLAN_BYTES
from .spatial_field_sequence_transport import inspect_snapshot
from .spatial_surround_transport import import_capsule


def _copy(source, target, maximum):
    _directory(Path(source).parent)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as stream:
        return jobs._hash_file(source, copy_to=stream, maximum=maximum)


def _definition(studio, kind, name, origin, selected, **rewritten):
    value = session._read(studio)
    request = jobs._seal(
        {
            **{k: v for k, v in origin.items() if k != "request_id"},
            "session_anchor": fields._anchor(value),
            "entry_id": value["active"],
            **rewritten,
        },
        "request_id",
    )
    target = studio / kind / name / "definition"
    target.mkdir(parents=True)
    for file, content in (
        ("request.json", request),
        ("plan.json", selected),
        ("profile.json", selected["profile"]),
    ):
        (target / file).write_bytes(jobs._json(content))
    module = fields if kind == "fields" else surround
    catalog = jobs._seal(
        {
            "contract": module.CONTRACT,
            "session_anchor": fields._anchor(value),
            "entries": [module._header(request)],
        },
        "catalog_id",
    )
    remote.controller._save(studio, kind + ".json", catalog)
    return request


@transaction
def restore(
    directory,
    source_capsule,
    source_sha256,
    snapshot,
    snapshot_id,
    sha256,
    output,
    *,
    surround_capsule=None,
    export_id=None,
    surround_sha256=None,
):
    consumer = (surround_capsule, export_id, surround_sha256)
    if any(v is not None for v in consumer) and not all(v is not None for v in consumer):
        raise BalagError("Supply the surround capsule, export ID and SHA256 together.")
    for hashed in (
        source_sha256,
        snapshot_id,
        sha256,
        *(consumer[1:] if consumer[0] is not None else ()),
    ):
        if not isinstance(hashed, str) or not re.fullmatch("[a-f0-9]{64}", hashed):
            raise BalagError("Surround restore requires explicit attachment SHA256 identities.")
    original = _directory(directory)
    handle = remote._handle(original)
    origin, selected, origin_field, field_plan = remote._context(original, handle)
    history = remote.controller._attempts(original, handle)
    packet = _directory(snapshot)
    info = inspect_snapshot(packet, expected_snapshot_id=snapshot_id, expected_sha256=sha256)
    if (
        info["kind"] != "export"
        or info["export_id"] != origin["source_export_id"]
        or info["plan_id"] != field_plan["id"]
    ):
        raise BalagError("Restore requires the exact completed field export bound by the handle.")
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    source_capsule = Path(os.path.abspath(source_capsule))
    attachments = [source_capsule]
    if surround_capsule is not None:
        surround_capsule = Path(os.path.abspath(surround_capsule))
        attachments.append(surround_capsule)
    if (
        output.exists()
        or output.is_symlink()
        or any(output.is_relative_to(p) or p.is_relative_to(output) for p in (original, packet))
        or any(p.is_relative_to(output) for p in attachments)
    ):
        raise BalagError("Restore needs a new directory outside its handle and attachments.")
    # Reserve the largest sequential staging phase, using authenticated snapshot
    # geometry and bounded actual capsule sizes. Source/import and consumer
    # expansion still retain their separate512MiB ceilings.
    source_size = jobs._hash_file(source_capsule, maximum=MAX_BYTES)["bytes"]
    field_bound = field_plan["work"]["budget"]["maximum_derivative_bytes"]
    field_peak = info["bytes"] + 2 * field_bound
    consumer_peak = 0
    if surround_capsule is not None:
        consumer_size = jobs._hash_file(surround_capsule, maximum=MAX_BYTES)["bytes"]
        consumer_peak = info["bytes"] + field_bound + 2 * consumer_size + 2 * MAX_BYTES
    reserve = MAX_BYTES + source_size + max(field_peak, consumer_peak)
    if shutil.disk_usage(output.parent).free < reserve + 32 * 1024**2:
        raise BalagError("Insufficient disk for independent source, field and consumer recovery.")
    stage = Path(tempfile.mkdtemp(prefix=".surround-restore-", dir=output.parent))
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
        session.create(
            stage / "job", studio, id="recovered-surround", title="Recovered surround source"
        )
        field = _definition(studio, "fields", handle["field_id"], origin_field, field_plan)
        request = _definition(
            studio,
            "surround",
            handle["surround_id"],
            origin,
            selected,
            field_request_id=field["request_id"],
        )
        folder = studio / "surround" / handle["surround_id"]
        local = folder / "remote"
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
                raise BalagError("Saved controller context/history exceeds16MiB; retain originals.")
        if remote._handle(local) != handle or remote._context(local, handle) != (
            origin,
            selected,
            origin_field,
            field_plan,
        ):
            raise BalagError("Saved surround context changed during restoration.")
        source = local / "source"
        fact = _copy(source_capsule, source / "source.tar.gz", MAX_BYTES)
        if fact["sha256"] != source_sha256:
            raise BalagError("Canonical source attachment changed during copying.")
        binding = jobs._seal(
            {
                "contract": "production-surround-source-v1",
                "handle_id": handle["handle_id"],
                **{k: handle[k] for k in ("job_id", "source_id", "render_receipt_id")},
                "archive": fact,
            },
            "id",
        )
        (source / "binding.json").write_bytes(jobs._json(binding))
        retained = local / "field-source/snapshot"
        retained.mkdir(parents=True)
        # Preserve empty declared directories for typed zero-length fixtures too.
        for part in ("content", "chunks"):
            (retained / part).mkdir()
        manifest = read_json(packet / "manifest.json", MAX_PLAN_BYTES)
        for name in ("manifest.json", *manifest["files"]):
            _copy(packet / name, retained / name, 128 * 1024**2)
        if (
            inspect_snapshot(retained, expected_snapshot_id=snapshot_id, expected_sha256=sha256)
            != info
        ):
            raise BalagError("Completed field snapshot changed during copying.")
        field_binding = jobs._seal(
            {
                "contract": "production-surround-field-source-v1",
                "handle_id": handle["handle_id"],
                "source_export_id": handle["source_export_id"],
                "snapshot": info,
            },
            "id",
        )
        (retained.parent / "binding.json").write_bytes(jobs._json(field_binding))
        adoption.adopt(
            studio, retained, id=handle["field_id"], snapshot_id=snapshot_id, sha256=sha256
        )
        location = jobs._seal(
            {
                "contract": remote.LOCATION,
                "handle_id": handle["handle_id"],
                "origin_request_id": origin["request_id"],
                "target_request_id": request["request_id"],
                "target_field_request_id": field["request_id"],
                "session_path": "../../..",
                "job_path": "../../../../job",
            },
            "id",
        )
        (local / "location.json").write_bytes(jobs._json(location))
        remote._request(local)
        remote._reference(folder, request, handle)
        restored_consumer = None
        if surround_capsule is not None:
            # Keep the independent incoming capsule and its decoded closed set;
            # adoption freezes a distinct intake before publishing.
            intake = stage / "consumer"
            intake.mkdir()
            consumer_fact = _copy(surround_capsule, intake / "surround.tar.gz", MAX_BYTES)
            imported_consumer = import_capsule(
                intake / "surround.tar.gz",
                intake / "export",
                expected_export_id=export_id,
                expected_sha256=surround_sha256,
            )
            surround.adopt(studio, intake / "export", id=handle["surround_id"], export_id=export_id)
            restored_consumer = {
                "archive": consumer_fact,
                "export_id": export_id,
                "import": imported_consumer,
            }
        receipt = jobs._seal(
            {
                "contract": "production-surround-restore-v1",
                "handle_id": handle["handle_id"],
                "origin_request_id": origin["request_id"],
                "target_request_id": request["request_id"],
                "target_field_request_id": field["request_id"],
                "source_capsule": fact,
                "snapshot": info,
                "consumer": restored_consumer,
                "copied_controller_files": inventory,
                "location_id": location["id"],
                "scope": "Selected canonical source, complete field and optional complete consumer only. Original context/history remain provenance; provider liveness is unobserved. No dispatch, synthesis or encoding.",
            },
            "id",
        )
        (stage / "restore.json").write_bytes(jobs._json(receipt))
        _publish_new(stage, output)
    except Exception as error:
        raise BalagError(
            "Surround restore failed ("
            + type(error).__name__
            + ": "
            + str(error)[-1000:]
            + "); staged work retained at "
            + str(stage)
        ) from error
    target = output / "session/surround" / handle["surround_id"] / "remote"
    return {
        "contract": receipt["contract"],
        "restore_id": receipt["id"],
        "directory": str(output),
        "session": str(output / "session"),
        "remote": str(target),
        "handle_id": handle["handle_id"],
        "process_liveness": "unobserved",
        "materialization": remote.inspect(target)["materialization"],
        "inspect_command": ["balag", "production", "status", str(target), "--json"],
    }
