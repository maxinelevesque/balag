"""Immutable surround handle/context and passive status over existing session work.

The handle records provenance independently from a portable local location.
Dispatch is a separate controller operation; none of these functions starts work.
"""

import os
from pathlib import Path
import stat
import tempfile

from . import jobs, production_session as session, production_fields as fields
from . import production_surround as surround, production_remote as controller
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .field_validation import transaction
from .job_transport import _publish_new
from .music_schema import ID
from .schemas import DRAFT, _object
from .spatial_surround_export import identity

CONTRACT = "production-surround-remote-v1"
APP_DESCRIPTION = "balag-surround-job"
MAX_CONTEXT = 8 * 1024**2
BINDINGS = (
    "job_id",
    "source_id",
    "render_receipt_id",
    "source_export_id",
    "plan_id",
    "field_request_id",
    "request_id",
)
LOCATION = "production-surround-location-v1"
REFERENCE = "production-surround-reference-v1"


def schema():
    hashed = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    path = {"type": "string", "minLength": 1, "maxLength": 4096}
    props = {
        "contract": {"const": CONTRACT},
        "provider": {"const": "modal"},
        "kind": {"const": "surround"},
        "job_path": path,
        "session_path": path,
        "surround_id": ID,
        "field_id": ID,
        **{k: hashed for k in BINDINGS},
        "implementation_id": hashed,
        "context_files": {"type": "object", "minProperties": 7, "maxProperties": 7},
        "created_at": {"type": "string", "minLength": 1, "maxLength": 64},
        "handle_id": hashed,
    }
    return {
        "$schema": DRAFT,
        "$id": "urn:balag:production-surround-remote:1",
        **_object(props, tuple(props)),
    }


def _handle(root):
    from jsonschema import Draft202012Validator

    value = jobs._unseal(read_json(root / "remote.json", controller.MAX_BYTES), "handle_id")
    if next(Draft202012Validator(schema()).iter_errors(value), None):
        raise BalagError("Invalid or unrelated surround remote handle.")
    return value


def _context(root, handle):
    """Authenticate original definitions without following any historical paths."""
    context = _directory(root / "context")
    value = session._read(context)
    origin, selected = surround._read(context, handle["surround_id"], value)
    field, field_plan = fields._read_field(context, handle["field_id"], value)
    names = {"session.json"}
    for kind, name, members in (
        ("fields", handle["field_id"], fields.DEFINITION),
        ("surround", handle["surround_id"], surround.DEFINITION),
    ):
        names.update(kind + "/" + name + "/definition/" + n for n in members)
    parents = {p.as_posix() for n in names for p in Path(n).parents if p.as_posix() != "."}
    actual, total = {}, 0
    for path in context.rglob("*"):
        name = path.relative_to(context).as_posix()
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode) and name in parents:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or name not in names:
            raise BalagError("Surround context contains unexpected or linked work.")
        actual[name] = jobs._hash_file(path, maximum=MAX_CONTEXT)
        total += actual[name]["bytes"]
    if actual != handle["context_files"] or set(actual) != names or total > MAX_CONTEXT:
        raise BalagError("Surround context bytes differ from its immutable handle.")
    if (
        any(handle[k] != origin[k] for k in BINDINGS)
        or handle["field_id"] != origin["field_id"]
        or handle["surround_id"] != origin["id"]
        or handle["implementation_id"] != origin["implementation"]["id"]
        or field["request_id"] != origin["field_request_id"]
        or field["entry_id"] != origin["entry_id"]
        or any(field[k] != origin[k] for k in ("job_id", "source_id", "render_receipt_id"))
        or field_plan["id"] != selected["source"]["plan_id"]
    ):
        raise BalagError("Surround handle differs from its original field/source/plan request.")
    return origin, selected, field, field_plan


def _request(root):
    handle = _handle(root)
    origin, selected, origin_field, field_plan = _context(root, handle)
    session_path, job_path = handle["session_path"], handle["job_path"]
    location = None
    locator = root / "location.json"
    if locator.exists() or locator.is_symlink():
        location = jobs._unseal(read_json(locator, controller.MAX_BYTES), "id")
        if (
            set(location)
            != {
                "contract",
                "handle_id",
                "origin_request_id",
                "target_request_id",
                "target_field_request_id",
                "session_path",
                "job_path",
                "id",
            }
            or location["contract"] != LOCATION
            or location["handle_id"] != handle["handle_id"]
            or location["origin_request_id"] != origin["request_id"]
            or location["session_path"] != "../../.."
            or location["job_path"] != "../../../../job"
        ):
            raise BalagError("Invalid restored surround location binding.")
        session_path, job_path = location["session_path"], location["job_path"]
    studio, expected_job = _directory(root / session_path), _directory(root / job_path)
    value = session._read(studio)
    request, current = surround._read(studio, handle["surround_id"], value)
    if surround._header(request) not in surround._catalog(studio, value)["entries"]:
        raise BalagError("Surround handle target is not registered in its session.")
    field, current_field = fields._read_field(studio, handle["field_id"], value)
    if location is None:
        matches = request == origin and field == origin_field
    else:
        rewritten = {"session_anchor", "entry_id", "field_request_id", "request_id"}
        matches = (
            request["request_id"] == location["target_request_id"]
            and field["request_id"] == location["target_field_request_id"]
            and request["field_request_id"] == field["request_id"]
            and all(request[k] == v for k, v in origin.items() if k not in rewritten)
            and all(
                field[k] == v
                for k, v in origin_field.items()
                if k not in {"session_anchor", "entry_id", "request_id"}
            )
        )
    if not matches or current != selected or current_field != field_plan:
        raise BalagError("Surround handle target differs from its original source/request.")
    with jobs._locked(expected_job):
        job = surround._verify_binding(studio, request, selected)
        if job.resolve() != expected_job:
            raise BalagError("Surround handle points at another canonical source path.")
    return handle, studio, request, selected, expected_job


@transaction
def create(directory, output, *, id):
    studio = _directory(directory)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    with session._control(studio):
        value = session._read(studio)
        request, selected = surround._read(studio, id, value)
        if surround._header(request) not in surround._catalog(studio, value)["entries"]:
            raise BalagError("Surround definition is not registered.")
        job = _directory(
            session._path(studio, session._entry(value, request["entry_id"])["job_path"])
        )
        folder = studio / "surround" / id
        protected = [
            job,
            studio / "fields",
            *(folder / n for n in ("definition", "export", "intake")),
        ]
        if (
            output.exists()
            or output.is_symlink()
            or any(output.is_relative_to(p) or p.is_relative_to(output) for p in protected)
        ):
            raise BalagError("Surround handle needs a new directory outside protected work.")
        with (
            jobs._locked(job),
            tempfile.TemporaryDirectory(prefix=".surround-remote-", dir=output.parent) as tmp,
        ):
            if surround._verify_binding(studio, request, selected).resolve() != job:
                raise BalagError("Surround canonical source changed during handle creation.")
            stage = Path(tmp) / "remote"
            context = stage / "context"
            context.mkdir(parents=True)
            sources = {"session.json": studio / "session.json"}
            for kind, name, members in (
                ("fields", request["field_id"], fields.DEFINITION),
                ("surround", id, surround.DEFINITION),
            ):
                for member in members:
                    relative = kind + "/" + name + "/definition/" + member
                    sources[relative] = studio / relative
            files = {}
            for name, source in sources.items():
                target = context / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    files[name] = jobs._hash_file(source, copy_to=stream, maximum=MAX_CONTEXT)
            handle = jobs._seal(
                {
                    "contract": CONTRACT,
                    "provider": "modal",
                    "kind": "surround",
                    "job_path": os.path.relpath(job, output),
                    "session_path": os.path.relpath(studio, output),
                    "surround_id": id,
                    "field_id": request["field_id"],
                    **{k: request[k] for k in BINDINGS},
                    "implementation_id": request["implementation"]["id"],
                    "context_files": files,
                    "created_at": controller._now(),
                },
                "handle_id",
            )
            (stage / "remote.json").write_bytes(jobs._json(handle))
            _context(stage, handle)
            _publish_new(stage, output)
    return inspect(output, max_bytes=controller.MAX_BYTES)


def _reference(root, request, handle):
    expected = jobs._seal(
        {
            "contract": REFERENCE,
            "request_id": request["request_id"],
            "handle_id": handle["handle_id"],
            "path": "remote",
        },
        "id",
    )
    path = root / "remote-reference.json"
    if path.exists() or path.is_symlink():
        if read_json(path, controller.MAX_BYTES) != expected:
            raise BalagError("Surround handle reference differs; restore the recorded handle.")
    else:
        controller._save(root, path.name, expected)


@transaction
def attach(directory, *, id):
    """Idempotently register one session-owned handle; never dispatch or recreate loss."""
    studio = _directory(directory)
    # create() takes the same session lock, so it runs outside the attach section.
    value = session._read(studio)
    request, _ = surround._read(studio, id, value)
    folder = _directory(studio / "surround" / id)
    output = folder / "remote"
    pointer = folder / "remote-reference.json"
    if not (output.exists() or output.is_symlink()):
        if pointer.exists() or pointer.is_symlink():
            raise BalagError("Recorded surround handle is missing; restore it before reuse.")
        create(studio, output, id=id)
    with session._control(studio), controller._control(output):
        handle, target, current, _, _ = _request(output)
        if target != studio or current != request:
            raise BalagError("Surround handle differs from its selected session request.")
        _reference(folder, request, handle)
    return inspect(output, max_bytes=controller.MAX_BYTES)


@transaction
def inspect(directory, *, live=False, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= controller.MAX_BYTES:
        raise BalagError("Surround status max-bytes must be1024..131072.")
    root = _directory(directory)
    handle, studio, request, selected, job = _request(root)
    material = surround._materialization(studio, handle["surround_id"], request, selected)
    attempts = controller._attempts(root, handle)
    last = attempts[-1] if attempts else None
    process, observation = "not_started", None
    if last:
        process = (
            "controller_running"
            if not last.get("finished_at")
            and any(controller._alive(last.get(k)) for k in ("controller", "child"))
            else "worker_unknown"
        )
        if last.get("state") == "not_dispatched" and last.get("finished_at"):
            process = "not_dispatched"
        app = controller._app_from_log(root, last)
        if live and app:
            observation = controller._observe(app, description=APP_DESCRIPTION)
            if observation["state"] == "stopped":
                process = "provider_stopped"
            elif observation["state"] != "unknown":
                process = "provider_running"
    result = {
        "contract": "production-surround-remote-status-v1",
        "handle_id": handle["handle_id"],
        "request_id": handle["request_id"],
        "target_request_id": request["request_id"],
        "field_id": handle["field_id"],
        "surround_id": handle["surround_id"],
        "job_id": handle["job_id"],
        "source_id": handle["source_id"],
        "job": str(job),
        "session": str(studio),
        "plan_id": selected["id"],
        "surround_implementation_matches_current": request["implementation"] == identity(),
        "materialization": material,
        "attempts": len(attempts),
        "latest_attempt": last,
        "process_liveness": process,
        "provider_observation": observation,
        "latest_observed_progress": controller._progress_from_log(root, last) if last else None,
        "scope": "Authenticated source/field/consumer context and saved attempt observations. No dispatch, DSP, codec or device acceptance.",
    }
    if len(jobs._json(result)) > max_bytes:
        raise BalagError("Surround status exceeds max-bytes; request a larger explicit budget.")
    return result
