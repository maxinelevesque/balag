"""Surround controller using existing locks, attempt history and exact-app liveness."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import uuid

from . import jobs, production_surround as surround
from . import production_remote as controller, production_surround_remote as remote
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .field_validation import transaction
from .job_transport import _publish_new
from .spatial_field_sequence import MAX_BYTES, MAX_PLAN_BYTES


def _source(root, handle, job):
    """Keep canonical audio once for portable recovery; it is not a worker input."""
    from .job_transport import export_job

    target = root / "source"
    if not (target.exists() or target.is_symlink()):
        with tempfile.TemporaryDirectory(prefix=".surround-source-", dir=root) as folder:
            stage = Path(folder) / "source"
            stage.mkdir()
            fact = export_job(job, stage / "source.tar.gz", retain_raw=False)
            value = jobs._seal(
                {
                    "contract": "production-surround-source-v1",
                    "handle_id": handle["handle_id"],
                    **{k: handle[k] for k in ("job_id", "source_id", "render_receipt_id")},
                    "archive": {k: fact[k] for k in ("bytes", "sha256")},
                },
                "id",
            )
            (stage / "binding.json").write_bytes(jobs._json(value))
            _publish_new(stage, target)
    _directory(target)
    expected = jobs._seal(
        {
            "contract": "production-surround-source-v1",
            "handle_id": handle["handle_id"],
            **{k: handle[k] for k in ("job_id", "source_id", "render_receipt_id")},
            "archive": jobs._hash_file(target / "source.tar.gz", maximum=MAX_BYTES),
        },
        "id",
    )
    if read_json(target / "binding.json", controller.MAX_BYTES) != expected or {
        p.name for p in target.iterdir()
    } != {"source.tar.gz", "binding.json"}:
        raise BalagError("Retained surround source capsule differs from its handle.")
    return target / "source.tar.gz", expected["archive"]


def _field_source(root, handle, studio):
    from .spatial_field_sequence_transport import freeze, inspect_snapshot

    parent = root / "field-source"
    if not (parent.exists() or parent.is_symlink()):
        with tempfile.TemporaryDirectory(prefix=".surround-field-", dir=root) as tmp:
            stage = Path(tmp) / "field-source"
            stage.mkdir()
            info = freeze(studio / "fields" / handle["field_id"] / "export", stage / "snapshot")
            binding = jobs._seal(
                {
                    "contract": "production-surround-field-source-v1",
                    "handle_id": handle["handle_id"],
                    "source_export_id": handle["source_export_id"],
                    "snapshot": info,
                },
                "id",
            )
            (stage / "binding.json").write_bytes(jobs._json(binding))
            _publish_new(stage, parent)
    _directory(parent)
    binding = jobs._unseal(read_json(parent / "binding.json", controller.MAX_BYTES), "id")
    info = binding.get("snapshot", {})
    if (
        set(binding) != {"contract", "handle_id", "source_export_id", "snapshot", "id"}
        or binding["contract"] != "production-surround-field-source-v1"
        or binding["handle_id"] != handle["handle_id"]
        or binding["source_export_id"] != handle["source_export_id"]
        or {p.name for p in parent.iterdir()} != {"binding.json", "snapshot"}
    ):
        raise BalagError("Retained field source differs from the surround handle.")
    observed = inspect_snapshot(
        parent / "snapshot",
        expected_snapshot_id=info.get("snapshot_id"),
        expected_sha256=info.get("manifest", {}).get("sha256"),
    )
    if (
        observed != info
        or info["kind"] != "export"
        or info["export_id"] != handle["source_export_id"]
    ):
        raise BalagError("Retained surround snapshot differs from its complete field source.")
    return parent / "snapshot", info


def _prepare(root, prefix, handle, studio, request, selected, job, commit):
    from scripts.surround_job_mount import dispatch as verify
    from scripts.surround_export_mount import bindings

    if 2 * selected["budget"]["maximum_derivative_bytes"] + 32 * 1024**2 > MAX_BYTES:
        raise BalagError("Surround return needs bounded failure and metadata capacity.")
    _source(root, handle, job)
    packet, info = _field_source(root, handle, studio)
    target = root / (prefix + "-input")
    target.mkdir()
    shutil.copyfile(root / "remote.json", target / "remote.json")
    shutil.copytree(root / "context", target / "context")
    files = {
        p.relative_to(target).as_posix(): jobs._hash_file(p, maximum=remote.MAX_CONTEXT)
        for p in sorted(target.rglob("*"))
        if p.is_file()
    }
    value = jobs._seal(
        {
            "contract": "production-surround-dispatch-v1",
            "handle_id": handle["handle_id"],
            "request_id": handle["request_id"],
            "target_request_id": request["request_id"],
            "plan_id": selected["id"],
            "source_commit": commit,
            "snapshot": info,
            "files": files,
            "field_files": bindings(packet),
        },
        "id",
    )
    (target / "dispatch.json").write_bytes(jobs._json(value))
    if verify(target, packet) != value:
        raise BalagError("Prepared surround inputs changed before dispatch.")
    return target, packet, value


def _adopt_return(root, prefix, studio, handle, dispatched):
    from scripts import indexed_qualification_transport as indexed
    from .spatial_surround_transport import import_capsule

    _, target, request, selected, _ = remote._request(root)
    if target != studio or request["request_id"] != dispatched["target_request_id"]:
        raise BalagError("Surround target request changed; raw return retained.")
    returned = root / (prefix + "-return")
    receipt = read_json(returned / "collection.json", MAX_PLAN_BYTES)
    indexed.inspect(
        returned,
        expected_commit=dispatched["source_commit"],
        expected_collection_id=receipt["collection_id"],
    )
    expanded = root / (prefix + "-expanded")
    if expanded.exists() or expanded.is_symlink():
        expanded = root / (prefix + "-expanded-recovery-" + uuid.uuid4().hex[:12])
    indexed.unpack(
        returned,
        expanded,
        expected_commit=dispatched["source_commit"],
        expected_collection_id=receipt["collection_id"],
    )
    state = jobs._unseal(read_json(expanded / "attempt.json", MAX_PLAN_BYTES), "id")
    if read_json(expanded / "dispatch.json", controller.MAX_BYTES) != dispatched:
        raise BalagError("Returned surround dispatch bytes differ; raw return retained.")
    if (
        state.get("contract") != "production-surround-worker-result-v1"
        or any(
            state.get(k) != dispatched[k]
            for k in ("handle_id", "request_id", "plan_id", "source_commit", "snapshot")
        )
        or state.get("dispatch_id") != dispatched["id"]
        or any(
            state.get(k) != handle[k]
            for k in ("job_id", "source_id", "render_receipt_id", "source_export_id")
        )
        or state.get("outcome") not in ("complete", "failed")
    ):
        raise BalagError("Returned surround result differs from its dispatch; raw bytes retained.")
    verified = state.get("source_verified")
    if verified is True:
        before = state.get("source_files_before")
        if (
            not isinstance(before, dict)
            or not before
            or state.get("source_unchanged") is not True
            or state.get("source_files_after") != before
        ):
            raise BalagError("Surround worker changed or failed to preserve its field source.")
        # Compare worker source facts to the actual registered source, rather
        # than accepting an internally consistent worker assertion alone.
        from .surround_execution import _files

        if before != _files(studio / "fields" / handle["field_id"] / "export"):
            raise BalagError("Surround worker field inventory differs from the registered source.")
    elif (
        verified is not False
        or state["outcome"] != "failed"
        or state.get("consumer") is not None
        or state.get("source_unchanged") is not False
        or state.get("source_files_before") is not None
        or state.get("source_files_after") is not None
    ):
        raise BalagError("Unverified field source cannot claim a successful surround result.")
    consumer = state.get("consumer")
    if state.get("incomplete_files") is not None:
        from .surround_execution import _files

        if _files(expanded / "incomplete", allow_empty=True) != state["incomplete_files"]:
            raise BalagError("Returned incomplete media differs from worker byte facts.")
    adopted = None
    if consumer is not None:
        if not verified or state.get("source_unchanged") is not True:
            raise BalagError("Consumer return requires an authenticated unchanged field source.")
        cap = expanded / "consumer.tar.gz"
        if jobs._hash_file(cap, maximum=MAX_BYTES) != {k: consumer[k] for k in ("bytes", "sha256")}:
            raise BalagError("Surround returned capsule differs from worker byte facts.")
        imported = expanded / "consumer"
        import_capsule(
            cap,
            imported,
            expected_export_id=consumer["export_id"],
            expected_sha256=consumer["sha256"],
        )
        adopted = surround.adopt(
            studio, imported, id=handle["surround_id"], export_id=consumer["export_id"]
        )
    if state["outcome"] == "complete" and adopted is None:
        raise BalagError("Successful surround worker returned no authenticated consumer.")
    return {
        "outcome": state["outcome"],
        "worker_result_id": state["id"],
        "collection_id": receipt["collection_id"],
        "consumer": consumer,
        "source_verified": verified,
        "adoption": adopted,
        "error_type": state.get("error_type"),
        "expanded": expanded.name,
    }


def _recover_return(root, studio, handle, prior):
    """Adopt a transport return received before a controller interruption, without dispatch."""
    if not prior:
        return False
    latest = prior[-1]
    prefix = f"attempt-{latest['index']:03d}"
    returned = root / (prefix + "-return")
    if not (returned.exists() or returned.is_symlink()):
        return False
    if latest.get("return", {}).get("outcome") == "failed":
        return False  # Already authenticated; its exact app must stop before retry.
    dispatched = jobs._unseal(
        read_json(root / (prefix + "-input/dispatch.json"), controller.MAX_BYTES), "id"
    )
    if (
        dispatched.get("id") != latest.get("dispatch_id")
        or dispatched.get("source_commit") != latest.get("source_commit")
        or dispatched.get("handle_id") != handle["handle_id"]
    ):
        raise BalagError("Retained surround dispatch differs from its saved attempt.")
    result = _adopt_return(root, prefix, studio, handle, dispatched)
    latest = {k: v for k, v in latest.items() if k != "record_id"}
    latest.update(
        return_recovered_at=controller._now(),
        finished_at=controller._now(),
        state="complete" if result["adoption"] is not None else "worker_failed",
    )
    latest["return"] = result
    controller._save(root, prefix + ".json", jobs._seal(latest, "record_id"))
    return result["adoption"] is not None


@transaction
def resume(directory, *, wait_seconds=0):
    controller._controls(None, None, wait_seconds)
    root = _directory(directory)
    with controller._control(root):
        handle, studio, request, selected, job = remote._request(root)
        if (
            surround._materialization(studio, handle["surround_id"], request, selected)["state"]
            == "complete"
        ):
            return remote.inspect(root)  # Before provider, freeze, dispatch or codec.
        prior = controller._attempts(root, handle)
        if _recover_return(root, studio, handle, prior):
            return remote.inspect(root)
        from .spatial_surround_export import identity
        from .spatial_surround import identity as planner_identity

        if (
            request["implementation"] != identity()
            or selected["implementation"] != planner_identity()
        ):
            raise BalagError("Unfinished surround work requires its exact pinned planner/exporter.")
        prior = controller._attempts(root, handle)
        observed = controller._prior_stop(
            root, handle, prior, wait_seconds, description=remote.APP_DESCRIPTION, label="surround"
        )
        if len(prior) >= controller.MAX_ATTEMPTS:
            raise BalagError("Surround handle already has64attempts.")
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
            "prior_provider_observation": observed,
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
                        + json.dumps(
                            {"app_id": app, "handle_id": handle["handle_id"], "attempt": index}
                        ),
                        flush=True,
                    )
                attempt["app_id"] = app
            progress = controller._progress_from_log(root, attempt)
            if progress and progress != attempt.get("latest_observed_progress"):
                attempt["latest_observed_progress"] = progress
                print("BALAG_PROGRESS=" + json.dumps(progress), flush=True)
            controller._save(root, prefix + ".json", jobs._seal(attempt, "record_id"))

        save()
        try:
            inputs, packet, dispatched = _prepare(
                root, prefix, handle, studio, request, selected, job, commit
            )
            attempt.update(state="launching", dispatch_id=dispatched["id"], input=inputs.name)
            save()
            command = [
                *controller._modal(),
                "run",
                str(controller.REPOSITORY / "scripts/modal_surround_job.py"),
                "--input-directory",
                str(inputs),
                "--field-snapshot",
                str(packet),
                "--output",
                str(root / (prefix + "-return")),
            ]
            env = dict(
                os.environ,
                BALAG_SURROUND_INPUT_DIRECTORY=str(inputs),
                BALAG_SURROUND_FIELD_DIRECTORY=str(packet),
                MODAL_IMAGE_BUILDER_VERSION="2024.10",
            )
            attempt["dispatch_started_at"] = controller._now()
            save()
            code = controller._launch(command, root / (prefix + ".log"), save, env=env)
            attempt["returncode"] = code
            if code:
                raise BalagError(
                    "Surround transport failed; retain raw parts/log and inspect its exact provider."
                )
            result = _adopt_return(root, prefix, studio, handle, dispatched)
            attempt["return"] = result
            attempt["state"] = "complete" if result["adoption"] is not None else "worker_failed"
            if result["outcome"] != "complete":
                raise BalagError(
                    "Surround worker failed; authenticated return and incomplete bytes retained."
                )
        except BaseException:
            attempt["state"] = "uncertain" if "dispatch_started_at" in attempt else "not_dispatched"
            raise
        finally:
            attempt["finished_at"] = controller._now()
            save()
    return remote.inspect(root)


@transaction
def run_session(directory, *, id, wait_seconds=0):
    remote.attach(directory, id=id)
    return resume(
        Path(directory).absolute() / "surround" / id / "remote", wait_seconds=wait_seconds
    )
