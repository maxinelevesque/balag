"""Pinned production graph handles; bulk audio stays on the owned provider.

The input snapshot is immutable and independently bound by the final handle.
Retries recover remote closed components before starting more work. Local
status reads metadata; it does not imply verification of remote PCM or hearing.
"""

import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from . import jobs, production_remote as controller, processed_session_transfer as transfer
from . import spatial_processed_session as session, processed_render_graph as graph
from . import production_programme_remote as exports
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .job_transport import _publish_new
from .processed_session_wire import save
from .production_processed_remote import _package
from .spatial_master_stage import seal

CONTRACT = "production-graph-remote-v1"
COMPILED = "production-graph-remote-v2"
ATTEMPT = "production-graph-attempt-v1"
RESULT = "production-graph-result-v1"
APP_DESCRIPTION = "balag-processed-graph"
MAX_META = 1024**2


def _input_budget(root, state, source_jobs):
    """Conservative snapshot/scratch admission using actual supplied bytes."""
    packets = sum(v["capsule"]["bytes"] for v in state["packets"].values())
    supplied = 0
    for directory in source_jobs:
        folder = _directory(directory)
        for count, path in enumerate(folder.rglob("*"), 1):
            if count > 8192 or path.is_symlink():
                raise BalagError("Source input inventory is linked or exceeds8192entries.")
            if path.is_file():
                supplied += path.stat().st_size
    needed = packets * 2 + supplied * 3 + 1024**3
    if shutil.disk_usage(root).free < needed:
        raise BalagError("Graph snapshot needs input/scratch bytes plus the1GiBdisk reserve.")


def create(directory, output, *, expected_session_id, source_jobs=(), compiled=False, workers=None):
    from .render_plan import MAX_WORKERS

    if workers is not None and (not compiled or type(workers) is not int or not 1 <= workers <= MAX_WORKERS):
        raise BalagError("--workers requires compiled mode and an integer from1to8.")
    root, config, intent, state = session._read(directory, expected_session_id)
    if intent["master_profile"]["schema_version"] != 2:
        raise BalagError("The production graph publishes immersive saved masters; use a schema2master profile or the existing serial session path.")
    graph.describe(root, expected_session_id=expected_session_id)
    source_jobs = tuple(source_jobs)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(root) or root.is_relative_to(output):
        raise BalagError("Graph handle requires a new directory outside its session.")
    commit = controller._committed()
    if type(compiled) is not bool:
        raise BalagError("Choose an explicit compiled production mode.")
    if not compiled:
        _input_budget(output.parent, state, source_jobs)
    # The preliminary request ID avoids a handle/dispatch identity cycle. The
    # final handle commits the exact snapshot, including source packet bytes.
    request = seal({"session_id": config["id"], "intent_id": intent["id"],
                    "seed_progress_id": state["id"], "source_commit": commit})
    with tempfile.TemporaryDirectory(prefix=".graph-handle-", dir=output.parent) as folder:
        staged = Path(folder) / "handle"
        staged.mkdir()
        engine = _package(staged, commit, None)
        transport = transfer
        if compiled:
            from . import render_compile_input as transport
        dispatch = transport.prepare(root, staged / "input", expected_session_id=expected_session_id,
                                    handle_id=request["id"], source_commit=commit,
                                    source_jobs=source_jobs)
        if dispatch["seed_progress_id"] != request["seed_progress_id"]:
            raise BalagError("Session advanced during capture; create a fresh graph handle.")
        value = seal({"contract": COMPILED if compiled else CONTRACT, "provider": "modal", "request": request,
                      "dispatch_id": dispatch["id"], "engine": engine,
                      **({"workers": MAX_WORKERS if workers is None else workers} if compiled else {})})
        save(staged, "remote.json", value)
        (staged / "control.lock").touch(mode=0o600)
        _publish_new(staged, output)
    return inspect(output, expected_id=value["id"])


def _read(directory, expected_id, *, verify_input=False):
    root = _directory(directory)
    value = read_json(root / "remote.json", MAX_META)
    jobs._unseal(value, "id")
    extra = {"workers"} if value.get("contract") == COMPILED and "workers" in value else set()
    if (set(value) != {"contract", "provider", "request", "dispatch_id", "engine", "id"} | extra
            or value["contract"] not in (CONTRACT, COMPILED) or value["provider"] != "modal"
            or value["id"] != expected_id or not session._hash(expected_id)
            or not session._hash(value["dispatch_id"])):
        raise BalagError("Foreign production graph handle.")
    if extra and (type(value["workers"]) is not int or not 1 <= value["workers"] <= 8):
        raise BalagError("Compiled graph worker allocation exceeds1to8.")
    request = value["request"]
    jobs._unseal(request, "id")
    if (set(request) != {"session_id", "intent_id", "seed_progress_id", "source_commit", "id"}
            or any(not session._hash(request[k]) for k in ("session_id", "intent_id", "seed_progress_id"))
            or not isinstance(request["source_commit"], str)
            or re.fullmatch("[a-f0-9]{40}", request["source_commit"]) is None):
        raise BalagError("Invalid frozen graph request.")
    transport = transfer
    if value["contract"] == COMPILED:
        from . import render_compile_input as transport
    dispatch = (transport.inspect(root / "input", expected_dispatch_id=value["dispatch_id"])
                if verify_input else read_json(root / "input/dispatch.json", MAX_META))
    jobs._unseal(dispatch, "id")
    if (dispatch["id"] != value["dispatch_id"] or dispatch["handle_id"] != request["id"]
            or any(dispatch[k] != request[k] for k in request if k != "id")):
        raise BalagError("Graph dispatch differs from its immutable request.")
    return root, value


def read_result(path, handle):
    value = read_json(path, MAX_META)
    jobs._unseal(value, "id")
    if (value.get("contract") != RESULT or value.get("handle_id") != handle["id"]
            or value.get("dispatch_id") != handle["dispatch_id"]
            or any(value.get(k) != handle["request"][k] for k in ("session_id", "intent_id", "source_commit"))
            or value.get("complete") is not True
            or value.get("render_mode", "legacy") != ("compiled" if handle["contract"] == COMPILED else "legacy")
            or ("workers" in handle and value.get("workers") != handle["workers"])
            or not session._hash(value.get("programme", {}).get("programme_id"))):
        raise BalagError("Closed graph result differs from its request.")
    return value


def _result_from_archive(root, handle, attempt):
    """Recover an already received archive before considering another dispatch."""
    index = attempt["index"]
    def validate(path):
        value = read_result(path, handle)
        if value.get('controller_commit') != attempt.get('controller_commit'):
            raise BalagError('Graph result differs from its recorded controller repair.')
        return value
    closed = exports._closed_return(root, attempt, handle["request"]["source_commit"],
                                    validate)
    if closed:
        save(root, f"attempt-{index:03d}-result.json", closed[1])
    return closed


def _progress(root, last):
    if not last:
        return None
    latest = None
    for line in controller._log_chunk(root, last, tail=True).decode(errors="replace").splitlines():
        if "COMPILED_PROGRESS=" in line:
            try:
                row, _ = json.JSONDecoder().raw_decode(line.split("COMPILED_PROGRESS=", 1)[1])
                latest = {"plan_id": row["plan_id"], "outcome": row["outcome"],
                          "completed_calls": len(row["completed"]), "active": row["active"],
                          "dispatching": row["dispatching"]}
            except (KeyError, TypeError, ValueError):
                continue
        if "GRAPH_PROGRESS=" in line:
            try:
                row, _ = json.JSONDecoder().raw_decode(line.split("GRAPH_PROGRESS=", 1)[1])
                latest = {"sequence": row["sequence"], "outcome": row["outcome"],
                          "completed_stages": len(row["completed"]),
                          "active": row["active"], "dispatching": row["dispatching"]}
            except (KeyError, TypeError, ValueError):
                continue
    return latest


def inspect(directory, *, expected_id, live=False):
    root, handle = _read(directory, expected_id)
    attempts = exports._attempts(root, expected_id, contract=ATTEMPT)
    last = attempts[-1] if attempts else None
    app = exports._provider(root, last) if last else None
    result = None
    if last and last["state"] == "complete":
        path = root / f"attempt-{last['index']:03d}-return.tar.gz"
        if jobs._hash_file(path, maximum=128 * 1024**2) != last["return_file"]:
            raise BalagError("Closed graph return bytes changed.")
        result = read_result(root / f"attempt-{last['index']:03d}-result.json", handle)
        if result["id"] != last["result_id"] or result.get('controller_commit') != last.get('controller_commit'):
            raise BalagError("Closed graph result metadata changed.")
    return {"contract": "production-graph-status-v1", "handle_id": expected_id,
            **{k: handle["request"][k] for k in ("session_id", "intent_id", "source_commit")},
            "dispatch_id": handle["dispatch_id"], "attempts": len(attempts), "last_attempt": last,
            "app_id": app, "provider_observation": controller._observe(app, description=APP_DESCRIPTION)
            if live and app else None, "latest_progress": _progress(root, last),
            "latest_worker_event": controller._progress_from_log(root, last) if last else None,
            "complete": result is not None, "programme": result["programme"] if result else None,
            **({"render_mode": "compiled", "workers": handle.get("workers", 3)} if handle["contract"] == COMPILED else {}),
            "resume_command": ["balag", "production", "graph-run", str(root), "--handle-id", expected_id,
                *(['--controller-commit', last['controller_commit']] if last and last.get('controller_commit') else []), "--json"],
            "scope": "Local closed-return verification and recorded remote progress. Bulk audio stays remote; no local PCM verification or listening claim."}


def _repair_controller(root, commit):
    """Capture an explicit controller separately from the immutable music engine."""
    if type(commit) is not str or re.fullmatch('[a-f0-9]{40}', commit) is None:
        raise BalagError('Controller repair requires an exact committed source hash.')
    target = root / ('controller-' + commit)
    if not target.exists() and not target.is_symlink():
        with tempfile.TemporaryDirectory(prefix='.controller-capture-', dir=root) as folder:
            staged = Path(folder)/'controller'
            staged.mkdir()
            fact = _package(staged, commit, None)
            save(staged, 'controller.json', seal({'contract':'production-graph-controller-v1',
                'source_commit':commit, 'engine':fact}))
            _publish_new(staged, target)
    target = _directory(target)
    value = jobs._unseal(read_json(target/'controller.json', 4096), 'id')
    if (set(value) != {'contract','source_commit','engine','id'}
            or value['contract'] != 'production-graph-controller-v1' or value['source_commit'] != commit
            or jobs._hash_file(target/'engine.tar.gz', maximum=32*1024**2) != value['engine']):
        raise BalagError('Captured graph controller bytes changed.')
    return target, value['engine']


def run(directory, *, expected_id, controller_commit=None):
    root = _directory(directory)
    with controller._control(root):
        root, handle = _read(root, expected_id)
        if controller_commit is not None and (handle['contract'] != COMPILED
                or type(controller_commit) is not str or re.fullmatch('[a-f0-9]{40}', controller_commit) is None):
            raise BalagError('Controller repair requires a compiled handle and exact committed source hash.')
        previous = exports._attempts(root, expected_id, contract=ATTEMPT)
        if previous:
            last = previous[-1]
            if not last.get("finished_at") and any(controller._alive(last.get(k)) for k in ("controller", "child")):
                raise BalagError("Existing graph controller is live; follow its handle.")
            if last["state"] == "complete":
                return inspect(root, expected_id=expected_id)
            recovered = _result_from_archive(root, handle, last)
            if recovered:
                body = {k: v for k, v in last.items() if k != "id"}
                body.update(state="complete", return_file=recovered[0], result_id=recovered[1]["id"],
                            finished_at=controller._now())
                save(root, f"attempt-{last['index']:03d}.json", seal(body))
                return inspect(root, expected_id=expected_id)
            app = exports._provider(root, last)
            if last.get("dispatch_started_at") or app is not None:
                if not app or controller._observe(app, description=APP_DESCRIPTION)["state"] != "stopped":
                    raise BalagError("Previous graph provider is live or unknown; do not redispatch.")
            if controller_commit is None:
                controller_commit = last.get('controller_commit')
        if len(previous) >= 16:
            raise BalagError("Graph handles retain at most16attempts.")
        index = len(previous) + 1
        attempt = {"contract": ATTEMPT, "handle_id": expected_id, "index": index,
                   "state": "preparing", "controller": controller._pid(), "child": None,
                   "started_at": controller._now()}

        def persist(child=None):
            if child is not None:
                attempt["child"] = child
            save(root, f"attempt-{index:03d}.json", seal(attempt))

        persist()
        try:
            _read(root, expected_id, verify_input=True)
            if jobs._hash_file(root / "engine.tar.gz", maximum=32 * 1024**2) != handle["engine"]:
                raise BalagError("Graph engine archive changed.")
            from scripts.expanded_transport import extract_source

            driver_root, driver_commit = root, handle['request']['source_commit']
            if controller_commit is not None:
                driver_root, fact = _repair_controller(root, controller_commit)
                attempt.update(controller_commit=controller_commit, controller_engine=fact)
                driver_commit = controller_commit
            engine = driver_root / "engine"
            engine.mkdir(exist_ok=True)
            _directory(engine)
            # Rehydrate the small authenticated engine even after an interrupted
            # extraction. Keep its dependency environment; never trust existence
            # of a partly extracted directory as proof of a complete capture.
            extract_source((driver_root / "engine.tar.gz").read_bytes(), engine,
                           expected_commit=driver_commit)
            env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(engine), str(engine / "src"))),
                   "UV_PROJECT_ENVIRONMENT": str(engine / ".venv"), "BALAG_GRAPH_INPUT": str(root / "input")}
            command = [*controller._modal(), "run", str(engine / "scripts/modal_processed_graph_job.py") + "::main",
                       "--handle", str(root), "--handle-id", expected_id, "--attempt-index", str(index)]
            if controller_commit is not None:
                command += ['--controller-commit', controller_commit]
            attempt.update(state="running", dispatch_started_at=controller._now())
            persist()
            code = controller._launch(command, root / f"attempt-{index:03d}.log", persist, env=env, cwd=engine)
            attempt["returncode"] = code
            recovered = _result_from_archive(root, handle, attempt)
            if recovered is None:
                raise BalagError("Graph transport did not return a closed result; retain exact handle/provider before retry.")
            attempt.update(state="complete", return_file=recovered[0], result_id=recovered[1]["id"])
        except BaseException:
            attempt["state"] = "uncertain" if attempt.get("dispatch_started_at") else "not_dispatched"
            raise
        finally:
            attempt["finished_at"] = controller._now()
            persist()
    return inspect(root, expected_id=expected_id)
