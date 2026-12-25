"""Durable independent programme export, using existing production ownership tools."""

import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from . import production_remote as controller, jobs, master_programme as programme
from .production_processed_remote import _package
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .job_transport import _publish_new
from .spatial_master_stage import seal
from .spatial_review_policy import official_atmos_stem

CONTRACT = "master-programme-remote-v1"
UPLOAD_CONTRACT = "master-programme-remote-v2"
APP_DESCRIPTION = "balag-master-export"
MAX_METADATA = 1024**2


def _save(root, name, value):
    from .processed_session_wire import save

    save(root, name, value)


def _delivery_module(name):
    """Use the checkout recipes for captures and the matching wheel copies offline."""
    from importlib import import_module

    if (Path(__file__).resolve().parents[2] / "scripts" / (name + ".py")).is_file():
        module = import_module("scripts." + name)
    else:
        try:
            module = import_module("balag_delivery.scripts." + name)
        except ModuleNotFoundError as error:
            if error.name not in ("balag_delivery", "balag_delivery.scripts", "balag_delivery.scripts." + name):
                raise
            raise BalagError("Install a complete balag release or use the engine checkout.") from error
    return module


def plan_atmos(output, *, programme_id, bucket, manifest=None, graph=None, handle_id=None):
    """Prepare an official request from verified metadata without dispatch or reservation."""
    request = _delivery_module("programme_atmos_upload").request

    if (graph is None) == (manifest is None) or (graph is None) != (handle_id is None):
        raise BalagError("Choose --manifest alone or --graph with its --handle-id.")
    if manifest is not None:
        value = programme._validate(read_json(manifest, programme.MAX_METADATA), programme_id)
        intent_id = value["intent_id"]
    else:
        from . import production_graph_remote
        status = production_graph_remote.inspect(graph, expected_id=handle_id)
        if not status["complete"] or status["programme"]["programme_id"] != programme_id:
            raise BalagError("Require a completed graph with the expected programme ID.")
        value, intent_id = status["programme"], status["intent_id"]
    expected = {k: value[k] for k in ("source_id", "scene_id", "selection")}
    expected["intent_id"] = intent_id
    spec = request(programme_id, expected, bucket, official=True)
    with Path(output).open("x") as stream:
        json.dump(spec, stream, indent=2)
        stream.write("\n")
    return {"request_id": spec["id"], "programme_id": programme_id, "expected": expected,
            "file": official_atmos_stem(programme_id, expected) + ".mp4",
            "request_path": str(output), "scope": "Offline request only. No reservation or submission."}


def extract_atmos(directory, output, *, expected_id):
    """Publish only the authenticated MP4 in a fresh directory, entirely offline."""
    unpack = _delivery_module("qualification_transport").unpack

    root, handle = _read(directory, expected_id)
    status = inspect(root, expected_id=expected_id)
    if not status["complete"] or "official_media" not in status:
        raise BalagError("A completed official Atmos export is required.")
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(root):
        raise BalagError("Choose a new output directory outside the export handle.")
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        extracted = Path(folder) / "return"
        unpack(status["return_archive"], extracted, handle["source_commit"])
        result = _validate_result(extracted / "attempt.json", handle)
        media = status["official_media"]
        if result["official_media"] != media or result["official_atmos"]["job"] != status["official_job"]:
            raise BalagError("Returned media or job differs from the completed handle.")
        staged = Path(folder) / "delivery"
        staged.mkdir()
        shutil.move(extracted / media["file"], staged / media["file"])
        _publish_new(staged, output)
    return {"media_path": str(output / media["file"]), "official_media": media,
            "programme_id": handle["programme_id"]}


def ledger_path():
    checkout = controller.REPOSITORY
    if (checkout / ".git").is_file():
        import subprocess
        common = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=checkout, text=True).strip()
        checkout = Path(common).parent
    return checkout / ".balag-cache/aws-atmos-budget.json"


def create(directory, output, *, expected_programme_id, atmos_request=None):
    if not programme._hash(expected_programme_id):
        raise BalagError("An external programme content identity is required.")
    source = None if directory is None else _directory(directory)
    if source is not None:
        programme.read(source, expected_id=expected_programme_id)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if (
        output.exists()
        or output.is_symlink()
        or source is not None
        and (output.is_relative_to(source) or source.is_relative_to(output))
    ):
        raise BalagError("Export handle requires a new independent directory.")
    commit = controller._committed()
    extra = {}
    if atmos_request is not None:
        request = _delivery_module("programme_atmos_upload").request
        if (not isinstance(atmos_request, dict) or 'expected' not in atmos_request or 'bucket' not in atmos_request
                or atmos_request != request(expected_programme_id, atmos_request['expected'], atmos_request['bucket'],
                                            official=atmos_request.get('delivery') == 'official-atmos')
                or directory is not None):
            raise BalagError('Atmos input upload requires an exact request and an already saved remote programme.')
        budget = ledger_path()
        _budget(budget)
        extra = {'atmos_request':atmos_request, 'budget_path':os.path.relpath(budget, output)}
    with tempfile.TemporaryDirectory(prefix=".programme-remote-", dir=output.parent) as folder:
        staged = Path(folder) / "handle"
        staged.mkdir()
        engine = _package(staged, commit, None)
        value = seal(
            {
                "contract": UPLOAD_CONTRACT if extra else CONTRACT,
                "provider": "modal",
                "programme_id": expected_programme_id,
                "programme_path": None if source is None else os.path.relpath(source, output),
                "source_commit": commit,
                "engine": engine,
                **extra,
            }
        )
        _save(staged, "remote.json", value)
        (staged / "control.lock").touch(mode=0o600)
        _publish_new(staged, output)
    return inspect(output, expected_id=value["id"])


def _read(directory, expected_id):
    root = _directory(directory)
    value = read_json(root / "remote.json", MAX_METADATA)
    jobs._unseal(value, "id")
    if (
        set(value)
        != {
            "contract",
            "provider",
            "programme_id",
            "programme_path",
            "source_commit",
            "engine",
            "id",
        } | ({'atmos_request','budget_path'} if value.get('contract') == UPLOAD_CONTRACT else set())
        or value["contract"] not in (CONTRACT, UPLOAD_CONTRACT)
        or value["provider"] != "modal"
        or value["id"] != expected_id
        or not programme._hash(value["programme_id"])
        or not programme._hash(expected_id)
        or not re.fullmatch("[a-f0-9]{40}", value["source_commit"])
        or value["programme_path"] is not None
        and not isinstance(value["programme_path"], str)
    ):
        raise BalagError("Invalid independent master-export handle.")
    if value['contract'] == UPLOAD_CONTRACT:
        spec = jobs._unseal(value['atmos_request'], 'id')
        if (spec.get('contract') != 'saved-master-atmos-upload-v1'
                or spec.get('programme_id') != value['programme_id']
                or not isinstance(value['budget_path'], str) or not value['budget_path']
                or value['programme_path'] is not None):
            raise BalagError('Invalid saved-master Atmos upload binding.')
    return root, value


def _budget(path):
    """Require the existing account ledger; never create a fresh per-handle cap."""
    path = Path(path)
    _directory(path.parent)
    value = read_json(path, MAX_METADATA)
    if (not isinstance(value, dict) or value.get('ceiling_us_cents') != 1000 or not isinstance(value.get('reservations'), dict)
            or any(not isinstance(row, dict) or type(row.get('us_cents')) is not int
                   or not 50 <= row['us_cents'] <= 1000 for row in value['reservations'].values())
            or sum(row['us_cents'] for row in value['reservations'].values()) > 1000):
        raise BalagError('Invalid or exhausted shared AWS Atmos budget ledger.')
    return value


def _upload_grant(root, handle, engine):
    # Credentials live only in the named Modal secret (DESIGN, 2026-12-09); the local machine holds none.
    budget = root/handle['budget_path']
    value = _budget(budget)
    key = handle['atmos_request']['id']
    if key not in value['reservations']:
        # Load the frozen helper explicitly; its default per-repository paths
        # are not used. All handles share the original existing ledger above.
        import importlib.util
        spec = importlib.util.spec_from_file_location('balag_captured_atmos_budget', engine/'scripts/aws_atmos_pilot.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.reserve(budget, key, us_cents=200,
                       scope='One saved-master Atmos source upload and encode plus scratch/transfer: '+handle['programme_id'])
        value = _budget(budget)
    row = value['reservations'][key]
    if row['us_cents'] != 200 or row.get('state') in ('COMPLETE','ERROR'):
        raise BalagError('Atmos reservation is terminal or differs; recover its existing delivery.')
    return seal({'contract':'atmos-upload-grant-v1','request_id':key,'ceiling_us_cents':1000,
                 'reserved_us_cents':200,'programme_id':handle['programme_id']})


def _attempts(root, handle_id, *, contract="master-export-attempt-v1"):
    rows = []
    for path in sorted(root.glob("attempt-[0-9][0-9][0-9].json")):
        value = read_json(path, MAX_METADATA)
        jobs._unseal(value, "id")
        if (
            value.get("contract") != contract
            or value.get("handle_id") != handle_id
            or value["index"] != len(rows) + 1
        ):
            raise BalagError("Export attempt sequence changed.")
        rows.append(value)
    return rows


def _provider(root, attempt):
    path = root / f"attempt-{attempt['index']:03d}-provider.json"
    if path.exists():
        value = read_json(path, MAX_METADATA)
        jobs._unseal(value, "id")
        if value["handle_id"] != attempt["handle_id"] or value["attempt_index"] != attempt["index"]:
            raise BalagError("Export provider belongs to another request.")
        return value["app_id"]
    return None


def _closed_return(root, attempt, commit, validate):
    """Authenticate an already received compact archive before any redispatch."""
    path = root / f"attempt-{attempt['index']:03d}-return.tar.gz"
    if not path.exists() and not path.is_symlink():
        return None
    unpack = _delivery_module("qualification_transport").unpack

    fact = jobs._hash_file(path, maximum=128 * 1024**2)
    with tempfile.TemporaryDirectory(prefix=".production-return-", dir=root) as folder:
        unpack(path, Path(folder) / "result", commit)
        value = validate(Path(folder) / "result/attempt.json")
    return fact, value


def _validate_result(path, handle, *, verify_media=True):
    value = read_json(path, MAX_METADATA)
    upload = handle['contract'] == UPLOAD_CONTRACT
    if (value.get("contract") != ("master-programme-atmos-upload-result-v1" if upload else "master-programme-export-result-v1")
            or value.get("programme_id") != handle["programme_id"]
            or value.get("source_commit") != handle["source_commit"]
            or value.get("source_restore") != "not_started"
            or value.get("master_processing") != "not_started"):
        raise BalagError("Closed export result differs from the saved-master request.")
    if upload and value.get('upload', {}).get('request_id') != handle['atmos_request']['id']:
        raise BalagError('Closed Atmos source upload differs from its request.')
    if upload and handle['atmos_request'].get('delivery') == 'official-atmos':
        official = jobs._unseal(value.get('official_atmos',{}),'id')
        spec = handle['atmos_request']
        stem = official_atmos_stem(spec['programme_id'], spec['expected'])
        location = 's3://'+spec['bucket']+'/output/programme-'+spec['id']+'/'+stem+'.mp4'
        job = official.get('job',{})
        if (official.get('contract') != 'saved-master-official-atmos-v1'
                or official.get('request_id') != spec['id']
                or official.get('programme_id') != handle['programme_id']
                or official.get('status') != 'COMPLETE' or official.get('output_uri') != location
                or official.get('original_frames') != spec['expected']['selection']
                or official.get('source_content_sha256') != value['upload']['objects']['source']['file']['sha256']
                or not programme._hash(job.get('request_token'))
                or not isinstance(job.get('job_id'),str) or not job['job_id'] or len(job['job_id'])>80):
            raise BalagError('Closed official encoding differs from its captured request.')
        media = value.get('official_media',{})
        if (media.get('file') != location.rsplit('/',1)[1]
                or type(media.get('bytes')) is not int or not 0<media['bytes']<=64*1024**2
                or not programme._hash(media.get('sha256'))):
            raise BalagError('Closed official MP4 differs from its returned content witness.')
        if (verify_media and jobs._hash_file(Path(path).parent/media['file'],maximum=64*1024**2)
                != {k:media[k] for k in ('bytes','sha256')}):
            raise BalagError('Closed official MP4 differs from its returned content witness.')
    return value


def _settle(root, handle, value):
    """Record a completed official job on the shared ledger; the reservation stays.

    Marks the row terminal (COMPLETE plus the exact job id), as the pilot did, so
    the same request can never be granted for another submission.
    """
    if handle['contract'] != UPLOAD_CONTRACT or 'official_atmos' not in value:
        return
    official = value['official_atmos']
    key, job = handle['atmos_request']['id'], official['job']['job_id']
    if official.get('status') != 'COMPLETE' or official.get('request_id') != key:
        raise BalagError('Only an authenticated completed official job settles its reservation.')
    import fcntl
    budget = root/handle['budget_path']
    if not budget.exists():
        return  # Closed returns recover without the ledger; settle when it is present.
    with budget.with_suffix('.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ledger = _budget(budget)
        row = ledger['reservations'].get(key)
        if row is None or row['us_cents'] != 200:
            raise BalagError('Completed official job has no matching reservation.')
        if row.get('state') == 'COMPLETE':
            if row.get('job_id') != job:
                raise BalagError('Reservation already settled by a different job.')
            return
        if row.get('state') != 'submission-started-or-unknown':
            raise BalagError('Reservation state differs; inspect the ledger before settling.')
        row.update(state='COMPLETE', job_id=job)
        partial = budget.with_suffix(budget.suffix + '.tmp')  # Same atomic format as the pilot.
        with partial.open('w') as stream:
            json.dump(ledger, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(partial, budget)


def _recover_return(root, handle, attempt):
    closed = _closed_return(root, attempt, handle["source_commit"],
                            lambda path: _validate_result(path, handle))
    if closed:
        _save(root, f"attempt-{attempt['index']:03d}-result.json", closed[1])
    return closed


def inspect(directory, *, expected_id, live=False):
    root, handle = _read(directory, expected_id)
    attempts = _attempts(root, handle["id"])
    last = attempts[-1] if attempts else None
    app = _provider(root, last) if last else None
    result = {
        "contract": "master-export-status-v1",
        "handle_id": handle["id"],
        "programme_id": handle["programme_id"],
        "source_commit": handle["source_commit"],
        "attempts": len(attempts),
        "last_attempt": last,
        "app_id": app,
        "provider_observation": controller._observe(app, description=APP_DESCRIPTION)
        if live and app
        else None,
        "complete": False,
        "scope": "Recorded typed export progress; no new synthesis/master or listening claim.",
    }
    if last and last["state"] == "complete":
        returned = root / f"attempt-{last['index']:03d}-return.tar.gz"
        result["complete"] = jobs._hash_file(returned, maximum=128 * 1024**2) == last["return_file"]
        if not result["complete"]:
            raise BalagError("Completed export archive changed.")
        # The canonical compact media lives inside the authenticated return
        # archive, not beside this cached JSON. Admission checks the extracted
        # bytes; inspection binds the unchanged archive and original JSON digest.
        value = _validate_result(root / f"attempt-{last['index']:03d}-result.json", handle,
                                 verify_media=False)
        if "result_digest" in last and jobs.digest(value) != last["result_digest"]:
            raise BalagError("Completed export result metadata changed.")
        if "result_digest" not in last and handle['contract'] == UPLOAD_CONTRACT:
            closed = _closed_return(root,last,handle['source_commit'],
                                    lambda path:_validate_result(path,handle))
            if closed is None or closed[1] != value:
                raise BalagError('Cached export result differs from the authenticated return.')
        result['return_archive'] = str(returned)
        if 'official_atmos' in value:
            result['official_job'] = value['official_atmos']['job']
            result['official_media'] = value['official_media']
    return result


def run(directory, *, expected_id):
    root = _directory(directory)
    with controller._control(root):
        root, handle = _read(root, expected_id)
        previous = _attempts(root, handle["id"])
        if previous:
            last = previous[-1]
            if not last.get("finished_at") and any(
                controller._alive(last.get(k)) for k in ("controller", "child")
            ):
                raise BalagError("Existing export controller is live; follow its handle.")
            if last["state"] == "complete":
                return _settled(root, handle, inspect(root, expected_id=expected_id))
            recovered = _recover_return(root, handle, last)
            if recovered:
                body = {k: v for k, v in last.items() if k != "id"}
                body.update(state="complete", return_file=recovered[0],
                            result_digest=jobs.digest(recovered[1]), finished_at=controller._now())
                _save(root, f"attempt-{last['index']:03d}.json", seal(body))
                return _settled(root, handle, inspect(root, expected_id=expected_id))
            app = _provider(root, last)
            if last.get("dispatch_started_at") or app is not None:
                if (
                    not app
                    or controller._observe(app, description=APP_DESCRIPTION)["state"] != "stopped"
                ):
                    raise BalagError(
                        "Previous export provider is live or unknown; do not redispatch."
                    )
        if len(previous) >= 16:
            raise BalagError("Export retains at most16attempts.")
        index = len(previous) + 1
        attempt = {
            "contract": "master-export-attempt-v1",
            "handle_id": expected_id,
            "index": index,
            "state": "preparing",
            "controller": controller._pid(),
            "child": None,
            "started_at": controller._now(),
        }

        def save(child=None):
            if child is not None:
                attempt["child"] = child
            _save(root, f"attempt-{index:03d}.json", seal(attempt))

        save()
        try:
            if jobs._hash_file(root / "engine.tar.gz", maximum=32 * 1024**2) != handle["engine"]:
                raise BalagError("Export engine archive changed.")
            from scripts.expanded_transport import extract_source

            engine = root / "engine"
            engine.mkdir(exist_ok=True)
            _directory(engine)
            extract_source(
                (root / "engine.tar.gz").read_bytes(),
                engine,
                expected_commit=handle["source_commit"],
            )
            env = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join((str(engine), str(engine / "src"))),
                "UV_PROJECT_ENVIRONMENT": str(engine / ".venv"),
            }
            if handle['contract'] == UPLOAD_CONTRACT:
                _save(root, f'attempt-{index:03d}-grant.json', _upload_grant(root, handle, engine))
                env['BALAG_MASTER_ATMOS_UPLOAD'] = '1'
            else:
                env.pop('BALAG_MASTER_ATMOS_UPLOAD', None)
            if handle["programme_path"] is not None:
                source = _directory(root / handle["programme_path"])
                programme.read(source, expected_id=handle["programme_id"])
                env["BALAG_MASTER_PROGRAMME_INPUT"] = str(source)
            else:
                env.pop("BALAG_MASTER_PROGRAMME_INPUT", None)
            command = [
                *controller._modal(),
                "run",
                str(engine / "scripts/modal_master_programme.py"),
                "--handle",
                str(root),
                "--handle-id",
                expected_id,
                "--attempt-index",
                str(index),
            ]
            attempt["state"] = "running"
            attempt["dispatch_started_at"] = controller._now()
            save()
            code = controller._launch(
                command, root / f"attempt-{index:03d}.log", save, env=env, cwd=engine
            )
            attempt["returncode"] = code
            recovered = _recover_return(root, handle, attempt)
            if recovered is None:
                raise BalagError("Master export failed; retain exact handle/provider before retry.")
            attempt.update(state="complete", return_file=recovered[0],
                           result_digest=jobs.digest(recovered[1]))
        except BaseException:
            attempt["state"] = (
                "uncertain" if attempt.get("dispatch_started_at") else "not_dispatched"
            )
            raise
        finally:
            attempt["finished_at"] = controller._now()
            save()
    return _settled(root, handle, inspect(root, expected_id=expected_id))


def _settled(root, handle, status):
    if status['complete'] and status['last_attempt']:
        _settle(root, handle, _validate_result(
            root / f"attempt-{status['last_attempt']['index']:03d}-result.json", handle, verify_media=False))
    return status
