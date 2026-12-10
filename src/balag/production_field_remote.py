"""Typed field derivatives using the existing production controller mechanisms."""

import os
from pathlib import Path
import shutil
import stat
import tempfile
import uuid

from . import jobs, production_fields as fields, production_session as session
from . import production_remote as controller
from . import production_field_adoption as adoption
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .field_validation import transaction
from .job_transport import _publish_new
from .music_schema import ID
from .schemas import DRAFT, _object
from .spatial_field_sequence import MAX_PLAN_BYTES, MAX_BYTES
from .spatial_field_sequence_export import identity

CONTRACT = "production-field-remote-v1"
MAX_CONTEXT = 8 * 1024**2
APP_DESCRIPTION = "balag-field-job"
BINDINGS = ("job_id", "source_id", "render_receipt_id", "plan_id", "semantic_id")


def schema():
    hashed = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    properties = {
        "contract": {"const": CONTRACT},
        "provider": {"const": "modal"},
        "kind": {"const": "sequence"},
        "job_path": {"type": "string", "minLength": 1, "maxLength": 4096},
        "session_path": {"type": "string", "minLength": 1, "maxLength": 4096},
        "field_id": ID,
        "request_id": hashed,
        **{k: hashed for k in BINDINGS},
        "implementation_id": hashed,
        "context_files": {"type": "object", "minProperties": 4, "maxProperties": 4},
        "created_at": {"type": "string", "minLength": 1, "maxLength": 64},
        "handle_id": hashed,
    }
    return {
        "$schema": DRAFT,
        "$id": "urn:balag:production-field-remote:1",
        **_object(properties, tuple(properties)),
    }


def _handle(root):
    from jsonschema import Draft202012Validator

    value = jobs._unseal(read_json(root / "remote.json", controller.MAX_BYTES), "handle_id")
    if next(Draft202012Validator(schema()).iter_errors(value), None):
        raise BalagError("Invalid or unrelated field remote handle.")
    return value


def _context(root, handle):
    """Read original session/definition facts without following its old source paths."""
    context = _directory(root / "context")
    value = session._read(context)
    request, selected = fields._read_field(context, handle["field_id"], value)
    prefix = "fields/" + handle["field_id"] + "/definition/"
    names = {"session.json", *(prefix + n for n in fields.DEFINITION)}
    parents = {p.as_posix() for n in names for p in Path(n).parents if p.as_posix() != "."}
    actual, total = {}, 0
    for path in context.rglob("*"):
        name = path.relative_to(context).as_posix()
        mode = path.lstat()
        if stat.S_ISDIR(mode.st_mode) and name in parents:
            continue
        if not stat.S_ISREG(mode.st_mode) or mode.st_nlink != 1 or name not in names:
            raise BalagError("Field remote context inventory contains unexpected or linked work.")
        actual[name] = jobs._hash_file(path, maximum=MAX_PLAN_BYTES)
        total += actual[name]["bytes"]
    if actual != handle["context_files"] or set(actual) != names or total > MAX_CONTEXT:
        raise BalagError("Field remote context bytes differ from its immutable handle.")
    if (
        any(handle[k] != request[k] for k in (*BINDINGS, "request_id"))
        or handle["implementation_id"] != request["implementation"]["id"]
    ):
        raise BalagError("Field handle differs from its original source/plan/engine request.")
    return request, selected


def _request(root):
    handle = _handle(root)
    origin, selected = _context(root, handle)
    session_path, job_path = handle["session_path"], handle["job_path"]
    locator = root / "location.json"
    location = None
    if locator.exists() or locator.is_symlink():
        location = jobs._unseal(read_json(locator, controller.MAX_BYTES), "id")
        if (
            set(location)
            != {
                "contract",
                "handle_id",
                "origin_request_id",
                "target_request_id",
                "session_path",
                "job_path",
                "id",
            }
            or location["contract"] != "production-field-location-v1"
            or location["handle_id"] != handle["handle_id"]
            or location["origin_request_id"] != origin["request_id"]
            or location["session_path"] != "../../.."
            or location["job_path"] != "../../../../job"
        ):
            raise BalagError("Invalid restored field location binding.")
        session_path, job_path = location["session_path"], location["job_path"]
    studio = _directory(root / session_path)
    request, current, job = adoption._binding(studio, handle["field_id"])
    expected_job = _directory(root / job_path)
    request_matches = (
        request == origin
        if location is None
        else (
            request["request_id"] == location["target_request_id"]
            and all(
                request[k] == origin[k] for k in (*BINDINGS, "profile_id", "implementation", "id")
            )
        )
    )
    if job.resolve() != expected_job.resolve() or not request_matches or current != selected:
        raise BalagError("Field remote handle target differs; restore its original source/request.")
    return handle, studio, request, selected, job


@transaction
def create(directory, output, *, id):
    """Author one durable derivative handle without dispatch or canonical execution."""
    studio = _directory(directory)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    with session._control(studio):
        request, selected, job = adoption._binding(studio, id)
        field = studio / "fields" / id
        protected = [job, *(field / n for n in ("definition", "cache", "export", "intake"))]
        if (
            output.exists()
            or output.is_symlink()
            or any(output.is_relative_to(p) or p.is_relative_to(output) for p in protected)
        ):
            raise BalagError(
                "Field handle needs a new directory outside protected source/field work."
            )
        with (
            jobs._locked(job),
            tempfile.TemporaryDirectory(prefix=".field-remote-", dir=output.parent) as folder,
        ):
            stage = Path(folder) / "remote"
            context = stage / "context"
            context.mkdir(parents=True)
            sources = {"session.json": studio / "session.json"}
            sources.update(
                {
                    "fields/" + id + "/definition/" + n: field / "definition" / n
                    for n in fields.DEFINITION
                }
            )
            files = {}
            for name, source in sources.items():
                target = context / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    files[name] = jobs._hash_file(source, copy_to=stream, maximum=MAX_PLAN_BYTES)
            if sum(v["bytes"] for v in files.values()) > MAX_CONTEXT:
                raise BalagError("Field remote context exceeds8MiB.")
            handle = jobs._seal(
                {
                    "contract": CONTRACT,
                    "provider": "modal",
                    "kind": "sequence",
                    "job_path": os.path.relpath(job, output),
                    "session_path": os.path.relpath(studio, output),
                    "field_id": id,
                    "request_id": request["request_id"],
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
    return inspect(output)


@transaction
def inspect(directory, *, live=False, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= controller.MAX_BYTES:
        raise BalagError("Field remote inspection max-bytes must be1024..131072.")
    root = _directory(directory)
    handle, studio, request, selected, job = _request(root)
    state = jobs.status(job)
    material = adoption.inspect(studio / "fields" / handle["field_id"], request)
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
        "contract": "production-field-remote-status-v1",
        "handle_id": handle["handle_id"],
        "request_id": handle["request_id"],
        "target_request_id": request["request_id"],
        "field_id": handle["field_id"],
        "job_id": handle["job_id"],
        "source_id": handle["source_id"],
        "job": str(job),
        "session": str(studio),
        "canonical_state": state["state"],
        "canonical_implementation_matches_current": state["implementation_matches"],
        "field_implementation_matches_current": request["implementation"] == identity(),
        "plan_id": selected["id"],
        "materialization": material,
        "attempts": len(attempts),
        "latest_attempt": last,
        "process_liveness": process,
        "provider_observation": observation,
        "latest_observed_progress": controller._progress_from_log(root, last) if last else None,
        "scope": "Verified derivative source/request/context and explicit liveness; canonical source stages remain independent. No Atmos/device acceptance.",
    }
    if len(jobs._json(result)) > max_bytes:
        raise BalagError("Field remote status exceeds max-bytes; request a larger explicit budget.")
    return result


def _source(root, handle, job):
    """Freeze canonical audio once, independently of derivative return limits."""
    from .job_transport import export_job

    target = root / "source"
    if not (target.exists() or target.is_symlink()):
        with tempfile.TemporaryDirectory(prefix=".field-source-", dir=root) as folder:
            stage = Path(folder) / "source"
            stage.mkdir()
            packed = export_job(job, stage / "source.tar.gz", retain_raw=False)
            value = jobs._seal(
                {
                    "contract": "production-field-source-v1",
                    "handle_id": handle["handle_id"],
                    **{k: handle[k] for k in ("job_id", "source_id", "render_receipt_id")},
                    "archive": {k: packed[k] for k in ("bytes", "sha256")},
                },
                "id",
            )
            (stage / "binding.json").write_bytes(jobs._json(value))
            _publish_new(stage, target)
    _directory(target)
    value = jobs._unseal(read_json(target / "binding.json", controller.MAX_BYTES), "id")
    expected = {
        "contract": "production-field-source-v1",
        "handle_id": handle["handle_id"],
        **{k: handle[k] for k in ("job_id", "source_id", "render_receipt_id")},
        "archive": jobs._hash_file(target / "source.tar.gz", maximum=MAX_BYTES),
    }
    if value != jobs._seal(expected, "id") or {p.name for p in target.iterdir()} != {
        "source.tar.gz",
        "binding.json",
    }:
        raise BalagError("Retained source capsule differs from its original field handle.")
    return target / "source.tar.gz", value["archive"]


def _prepare(root, prefix, handle, studio, request, selected, job, commit, stop):
    from . import spatial_field_sequence_transport as transport

    if selected["work"]["budget"]["maximum_derivative_bytes"] > MAX_BYTES - 16 * 1024**2:
        raise BalagError(
            "Public field returns reserve16MiBfor metadata/failure bytes; select a smaller range."
        )
    source, fact = _source(root, handle, job)
    target = root / (prefix + "-input")
    # A failed preparation remains inspectable and cannot be overwritten.
    target.mkdir()
    shutil.copyfile(root / "remote.json", target / "remote.json")
    shutil.copytree(root / "context", target / "context")
    field = studio / "fields" / handle["field_id"]
    snapshot = None
    if (field / "export").exists():
        snapshot = transport.freeze(field / "export", target / "snapshot", kind="export")
    elif (field / "cache").exists():
        snapshot = transport.freeze(field / "cache", target / "snapshot", kind="cache")
    files = {
        p.relative_to(target).as_posix(): jobs._hash_file(p, maximum=MAX_BYTES)
        for p in sorted(target.rglob("*"))
        if p.is_file()
    }
    dispatch = jobs._seal(
        {
            "contract": "production-field-dispatch-v1",
            "handle_id": handle["handle_id"],
            "request_id": handle["request_id"],
            "target_request_id": request["request_id"],
            "plan_id": selected["id"],
            "source_commit": commit,
            "source_capsule": fact,
            "snapshot": snapshot,
            "stop_after_chunks": stop,
            "files": files,
        },
        "id",
    )
    (target / "dispatch.json").write_bytes(jobs._json(dispatch))
    from scripts.field_job_mount import dispatch as verify_dispatch

    if verify_dispatch(target, source) != dispatch:
        raise BalagError("Prepared field attachments changed before dispatch.")
    return target, source, dispatch


def _prior_stop(root, handle, prior, wait_seconds):
    return controller._prior_stop(root, handle, prior, wait_seconds,
                                  description=APP_DESCRIPTION, label="field")


def _adopt_return(root, prefix, studio, handle, dispatch):
    """Verify retained indexed bytes before publishing any derivative checkpoint."""
    from scripts import indexed_qualification_transport as indexed
    from . import spatial_field_sequence_transport as transport

    if (
        adoption._binding(studio, handle["field_id"])[0]["request_id"]
        != dispatch["target_request_id"]
    ):
        raise BalagError("Target field request changed since dispatch; retain the original return.")

    returned = root / (prefix + "-return")
    receipt = read_json(returned / "collection.json", MAX_PLAN_BYTES)
    indexed.inspect(
        returned,
        expected_commit=dispatch["source_commit"],
        expected_collection_id=receipt["collection_id"],
    )
    expanded = root / (prefix + "-expanded")
    indexed.unpack(
        returned,
        expanded,
        expected_commit=dispatch["source_commit"],
        expected_collection_id=receipt["collection_id"],
    )
    state = jobs._unseal(read_json(expanded / "attempt.json", MAX_PLAN_BYTES), "id")
    if (
        state.get("contract") != "production-field-worker-result-v1"
        or any(
            state.get(k) != dispatch[k]
            for k in ("handle_id", "request_id", "source_commit", "plan_id")
        )
        or state.get("dispatch_id") != dispatch["id"]
        or state.get("source_capsule") != dispatch["source_capsule"]
        or any(state.get(k) != handle[k] for k in ("job_id", "source_id", "render_receipt_id"))
        or state.get("source_unchanged") is not True
        or not isinstance(state.get("source_files_before"), dict)
        or not state["source_files_before"]
        or state.get("source_files_after") != state["source_files_before"]
        or state.get("outcome") not in ("complete", "failed")
    ):
        raise BalagError(
            "Returned field result differs from its dispatch or changed canonical audio; raw return retained."
        )
    info = state.get("snapshot")
    adopted = None
    if info is not None:
        _empty_checkpoint_directory(expanded / "snapshot")
        actual = transport.inspect_snapshot(
            expanded / "snapshot",
            expected_snapshot_id=info["snapshot_id"],
            expected_sha256=info["manifest"]["sha256"],
        )
        if actual != info:
            raise BalagError("Returned field snapshot differs from its worker report.")
        adopted = adoption.adopt(
            studio,
            expanded / "snapshot",
            id=handle["field_id"],
            snapshot_id=info["snapshot_id"],
            sha256=info["manifest"]["sha256"],
        )
    if state["outcome"] == "complete" and adopted is None:
        raise BalagError("Successful field worker returned no authenticated checkpoint.")
    return {
        "outcome": state["outcome"],
        "worker_result_id": state["id"],
        "collection_id": receipt["collection_id"],
        "snapshot": info,
        "newly_rendered_indices": state.get("newly_rendered_indices", []),
        "reused_indices": state.get("reused_indices", []),
        "adoption": adopted,
        "error_type": state.get("error_type"),
    }


def _empty_checkpoint_directory(directory):
    """File-only wire envelopes omit the single legal empty checkpoint directory."""
    path = Path(directory) / "chunks"
    manifest = read_json(Path(directory) / "manifest.json", MAX_PLAN_BYTES)
    if (
        not (path.exists() or path.is_symlink())
        and manifest.get("kind") == "cache"
        and manifest.get("chunks") == []
    ):
        path.mkdir()


@transaction
def resume(directory, *, stop_after_chunks=None, wait_seconds=0):
    controller._controls(None, None, wait_seconds)
    if stop_after_chunks is not None and (
        type(stop_after_chunks) is not int or not 0 <= stop_after_chunks <= 128
    ):
        raise BalagError("Field checkpoint boundary must be0..128 or omitted.")
    root = _directory(directory)
    with controller._control(root):
        handle, studio, request, selected, job = _request(root)
        field = studio / "fields" / handle["field_id"]
        if adoption.inspect(field, request)["state"] == "complete":
            return inspect(root)  # Before provider lookup, source freeze, DSP or codec.
        if request["implementation"] != identity():
            raise BalagError("Unfinished field work requires its exact pinned engine.")
        prior = controller._attempts(root, handle)
        observation = _prior_stop(root, handle, prior, wait_seconds)
        if len(prior) >= controller.MAX_ATTEMPTS:
            raise BalagError("Field handle already has64attempts.")
        commit = controller._committed()
        index = len(prior) + 1
        prefix = f"attempt-{index:03d}"
        attempt = {
            "contract": "production-remote-attempt-v1",
            "handle_id": handle["handle_id"],
            "id": uuid.uuid4().hex,
            "index": index,
            "source_commit": commit,
            "started_at": controller._now(),
            "controller": controller._pid(),
            "child": None,
            "state": "preparing",
            "stop_after_field_chunks": stop_after_chunks,
            "prior_provider_observation": observation,
            "log": prefix + ".log",
        }

        def save(child=None):
            if child is not None:
                attempt.update(child=child, state="running")
            app = controller._app_from_log(root, attempt)
            if app:
                if app != attempt.get("app_id"):
                    print(
                        "BALAG_REMOTE_PROVIDER="
                        + __import__("json").dumps(
                            {"app_id": app, "handle_id": handle["handle_id"], "attempt": index}
                        ),
                        flush=True,
                    )
                attempt["app_id"] = app
            progress = controller._progress_from_log(root, attempt)
            if progress and progress != attempt.get("latest_observed_progress"):
                attempt["latest_observed_progress"] = progress
                print("BALAG_PROGRESS=" + __import__("json").dumps(progress), flush=True)
            controller._save(root, prefix + ".json", jobs._seal(attempt, "record_id"))

        save()
        try:
            inputs, source, dispatch = _prepare(
                root, prefix, handle, studio, request, selected, job, commit, stop_after_chunks
            )
            attempt.update(state="launching", dispatch_id=dispatch["id"], input=inputs.name)
            save()
            command = [
                *controller._modal(),
                "run",
                str(controller.REPOSITORY / "scripts/modal_field_job.py"),
                "--input-directory",
                str(inputs),
                "--source-capsule",
                str(source),
                "--output",
                str(root / (prefix + "-return")),
            ]
            env = dict(
                os.environ,
                BALAG_FIELD_INPUT_DIRECTORY=str(inputs),
                BALAG_FIELD_SOURCE_DIRECTORY=str(source.parent),
                MODAL_IMAGE_BUILDER_VERSION="2024.10",
            )
            attempt["dispatch_started_at"] = controller._now()
            save()  # Durable intent before the process can contact the provider.
            code = controller._launch(command, root / (prefix + ".log"), save, env=env)
            attempt["returncode"] = code
            if code:
                raise BalagError(
                    "Field transport failed; retain raw incoming parts/log and inspect the exact provider."
                )
            result = _adopt_return(root, prefix, studio, handle, dispatch)
            attempt["return"] = result
            attempt["state"] = (
                "complete"
                if adoption.inspect(field, request)["state"] == "complete"
                else "stopped_at_boundary"
            )
            if result["outcome"] != "complete":
                raise BalagError(
                    "Field worker failed; authenticated completed prefix and failed bytes retained."
                )
        except BaseException:
            attempt["state"] = "uncertain" if "dispatch_started_at" in attempt else "not_dispatched"
            raise
        finally:
            attempt["finished_at"] = controller._now()
            save()
    return inspect(root)


@transaction
def run_session(directory, *, id, stop_after_chunks=None, wait_seconds=0):
    """Record the durable derivative pointer before any remote dispatch."""
    studio = _directory(directory)
    request, _, _ = adoption._binding(studio, id)
    field = studio / "fields" / id
    target = field / "remote"
    pointer = field / "remote-reference.json"
    if not (target.exists() or target.is_symlink()):
        if pointer.exists() or pointer.is_symlink():
            raise BalagError(
                "Recorded field handle is missing; restore it rather than redispatching."
            )
        create(studio, target, id=id)
    with session._control(studio):
        handle, actual, current, _, _ = _request(target)
        if actual.resolve() != studio.resolve() or current != request:
            raise BalagError("Field session pointer differs from its original request.")
        expected = jobs._seal(
            {
                "contract": "production-field-reference-v1",
                "request_id": request["request_id"],
                "handle_id": handle["handle_id"],
                "path": "remote",
            },
            "id",
        )
        if pointer.exists() or pointer.is_symlink():
            if read_json(pointer, controller.MAX_BYTES) != expected:
                raise BalagError("Field remote reference changed; preserve its original handle.")
        else:
            controller._save(field, pointer.name, expected)
    return resume(target, stop_after_chunks=stop_after_chunks, wait_seconds=wait_seconds)
