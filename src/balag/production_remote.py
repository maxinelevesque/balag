"""Public durable controller over the existing serial Modal audition runner.

No DSP imports, new worker, background service, or cloud storage. Unknown remote
liveness is deliberately not permission to submit another copy of the work.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid

from . import jobs
from .authoring import _directory, _publish_new
from .bounded_io import read_json
from .errors import BalagError
from .render_journal import _atomic_json
from .schemas import DRAFT, _object

MAX_ATTEMPTS = 64
MAX_BYTES = 128 * 1024
REPOSITORY = Path(__file__).resolve().parents[2]
APP = re.compile(r'ap-[A-Za-z0-9]{22}\Z')


def schema():
    hashed = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
    return {'$schema': DRAFT, '$id': 'urn:balag:remote-audition:1', **_object({
        'contract': {'const': 'production-audition-v1'}, 'provider': {'const': 'modal'},
        'job_path': {'type': 'string', 'minLength': 1, 'maxLength': 4096},
        'job_id': hashed, 'source_id': hashed, 'implementation_identity': hashed,
        'created_at': {'type': 'string', 'minLength': 1, 'maxLength': 64}, 'handle_id': hashed},
        ('contract', 'provider', 'job_path', 'job_id', 'source_id',
         'implementation_identity', 'created_at', 'handle_id'))}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _save(root, name, value):
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _atomic_json(descriptor, name, value, MAX_BYTES)
    finally:
        os.close(descriptor)


def _pid(pid=None):
    """A host boot+PID+start token; a recycled PID is never a live controller."""
    pid = os.getpid() if pid is None else pid
    if type(pid) is not int or pid <= 0:
        return None
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        return {'pid': pid, 'start_ticks': fields[19],
                'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError, ValueError, IndexError):
        return None


def _alive(token):
    return isinstance(token, dict) and token == _pid(token.get('pid'))


def _handle(root):
    value = read_json(root / 'remote.json', MAX_BYTES)
    jobs._unseal(value, 'handle_id')
    from jsonschema import Draft202012Validator
    if next(Draft202012Validator(schema()).iter_errors(value), None):
        raise BalagError('Corrupt or unknown remote audition handle.')
    return value


def _request(root):
    value = _handle(root)
    path = Path(value['job_path'])
    locator = root / 'location.json'
    if locator.exists() or locator.is_symlink():
        local = jobs._unseal(read_json(locator, MAX_BYTES), 'location_id')
        if (set(local) != {'contract', 'handle_id', 'job_path', 'location_id'}
                or local['contract'] != 'production-remote-location-v1'
                or local['handle_id'] != value['handle_id'] or local['job_path'] != '../job'):
            raise BalagError('Invalid restored handle location binding.')
        path = Path(local['job_path'])
    if not path.is_absolute():
        path = root / path
    state = jobs.status(path)
    if {key: state[key] for key in ('job_id', 'source_id')} != {key: value[key] for key in ('job_id', 'source_id')}:
        raise BalagError('Remote handle points at another job/source; preserve it and supply the original job.')
    with jobs._locked(path) as job:
        request = jobs._request(job)
    if request['implementation']['identity'] != value['implementation_identity']:
        raise BalagError('Remote handle implementation differs from its immutable job.')
    return value, path.absolute(), state


def _attempts(root, handle):
    paths = sorted(root.glob('attempt-[0-9][0-9][0-9].json'))
    if len(paths) > MAX_ATTEMPTS:
        raise BalagError('Remote handle exceeds64attempts; preserve its evidence.')
    result = []
    for path in paths:
        value = jobs._unseal(read_json(path, MAX_BYTES), 'record_id')
        if (value.get('contract') != 'production-remote-attempt-v1'
                or value.get('handle_id') != handle['handle_id']
                or value.get('index') != len(result) + 1
                or path.name != f"attempt-{value['index']:03d}.json"):
            raise BalagError('Corrupt, reordered or unrelated remote attempt.')
        result.append(value)
    return result


def _log_chunk(root, attempt, *, tail=False):
    name = f"attempt-{attempt['index']:03d}.log"
    path = root / name
    if not path.exists():
        return b''
    # Logs can be growing. This bounded observational prefix is not a byte
    # receipt; provider identity/state is independently checked by the live API.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 32 * 1024 * 1024:
            raise BalagError('Remote log is not a bounded regular file.')
        if tail:
            stream.seek(max(0, info.st_size - 65536))
        return stream.read(65536)


def _app_from_log(root, attempt):
    raw = _log_chunk(root, attempt)
    found = set(re.findall(rb'https://modal\.com/apps/[^/\s]+/[^/\s]+/(ap-[A-Za-z0-9]{22})', raw[:65536]))
    if len(found) > 1:
        raise BalagError('Remote attempt log contains ambiguous provider app handles.')
    return next(iter(found)).decode() if found else None


def _progress_from_log(root, attempt):
    from .progress import validate_event
    latest = None
    for line in _log_chunk(root, attempt, tail=True).decode(errors='replace').splitlines():
        if 'BALAG_PROGRESS=' not in line:
            continue
        try:
            value, _ = json.JSONDecoder().raw_decode(line.split('BALAG_PROGRESS=', 1)[1].lstrip())
            latest = validate_event(value)
        except (ValueError, BalagError):
            continue
    return latest


def _modal():
    # The project environment supplies jsonschema for canonical source checks;
    # uvx alone intentionally does not include project dependencies.
    # The qualified native ABI was built with this client/builder combination.
    # An unconstrained upgrade can reject the legacy builder and silently choose
    # a different Debian base when someone updates it. Upgrade as a separate
    # qualified transport change; worker host/runtime equality stays mandatory.
    return ['uv', 'run', '--with', 'modal==1.6.4', 'modal']


def _observe(app, *, timeout=45, description='balag-audition-job'):
    if not isinstance(app, str) or not APP.fullmatch(app):
        raise BalagError('A live query requires one exact Modal app ID.')
    if description not in ('balag-audition-job', 'balag-canonical-package', 'balag-field-job', 'balag-surround-job', 'balag-processed-session', 'balag-master-export', 'balag-processed-graph', 'balag-spatial-field'):
        raise BalagError('Unknown provider app contract.')
    try:
        result = subprocess.run([*_modal(), 'app', 'info', app, '--json'], cwd=REPOSITORY,
            capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return {'app_id': app, 'state': 'unknown', 'observed_at': _now(), 'reason': 'provider_query_unavailable'}
    try:
        if result.returncode or len(result.stdout.encode()) > 1024 * 1024:
            raise ValueError
        value = json.loads(result.stdout)
        if value['app_id'] != app or value['description'] != description:
            raise ValueError
        state = value['lifecycle']['state']
        if state not in ('stopped', 'ephemeral', 'ephemeral (detached)', 'initializing...', 'stopping...'):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return {'app_id': app, 'state': 'unknown', 'observed_at': _now(), 'reason': 'provider_response_not_verified'}
    # Drop account/user metadata from the provider response.
    return {'app_id': app, 'state': state, 'observed_at': _now()}


def inspect(directory, *, live=False, max_bytes=12000):
    if read_json(_directory(directory) / 'remote.json', MAX_BYTES).get('contract') == 'production-surround-remote-v1':
        from .production_surround_remote import inspect as inspect_surround
        return inspect_surround(directory, live=live, max_bytes=max_bytes)
    if _field_handle(directory):
        from .production_field_remote import inspect as inspect_field
        return inspect_field(directory, live=live, max_bytes=max_bytes)
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise BalagError('Remote inspection max-bytes must be1024..131072.')
    root = _directory(directory)
    handle, job, state = _request(root)
    attempts = _attempts(root, handle)
    last = attempts[-1] if attempts else None
    process = 'not_started'
    observation = None
    if last:
        process = 'controller_running' if any(_alive(last.get(k)) for k in ('controller', 'child')) and not last.get('finished_at') else 'worker_unknown'
        app = _app_from_log(root, last)
        if live and app:
            observation = _observe(app)
            if observation['state'] == 'stopped':
                process = 'provider_stopped'
            elif observation['state'] != 'unknown':
                process = 'provider_running'
        elif not app:
            process = 'controller_running' if process == 'controller_running' else 'provider_handle_unknown'
    result = {'contract': 'production-remote-status-v1', 'handle_id': handle['handle_id'],
        'job_id': handle['job_id'], 'source_id': handle['source_id'], 'job': str(job),
        'job_state': state['state'], 'verified_stages': list(state['verified_stages']),
        'implementation_matches_current': state['implementation_matches'],
        'attempts': len(attempts), 'process_liveness': process,
        'latest_attempt': last, 'provider_observation': observation,
        'latest_observed_progress': _progress_from_log(root, last) if last else None,
        'resume_command': ['balag', 'production', 'resume', str(root), '--json'],
        'scope': 'Verified canonical stages and explicit controller/provider observation; unknown liveness forbids redispatch.'}
    spatial = _spatial(job)
    if spatial is not None:
        result['spatial'] = spatial
    if len(jobs._json(result)) > max_bytes:
        raise BalagError('Remote status exceeds max-bytes; request a larger budget.')
    return result


@contextmanager
def _control(root):
    # A single host controller at a time. This is not a distributed cloud lock.
    cache = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'balag'
    cache.mkdir(parents=True, exist_ok=True)
    locks = []
    try:
        for path in (cache / 'remote-controller.lock', root / 'control.lock'):
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            locks.append(fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise BalagError('Remote control lock must be a regular file.')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BalagError('Another remote controller is running; inspect its existing handle.') from None
        yield
    finally:
        for fd in reversed(locks):
            os.close(fd)


class _LogClock:
    """Sidecar ``<log>.clock`` lines of ``UTC byte-offset``, sampled every poll.

    The child writes the log directly, so its lines carry no time. Mapping a
    line's byte offset to the first sample at or past it dates it within one
    poll interval. Timing evidence only: failures here never affect the launch.
    """

    def __init__(self, log):
        self.log, self.path, self.size = log, log.with_name(log.stem + '.clock'), -1

    def tick(self):
        try:
            size = self.log.stat().st_size
            if size != self.size:
                with self.path.open('a') as stream:
                    stream.write(datetime.now(timezone.utc).isoformat(timespec='milliseconds') + ' ' + str(size) + '\n')
                self.size = size
        except Exception:
            pass


def _launch(command, log, callback, *, env=None, cwd=None):
    with log.open('xb') as stream:
        child = subprocess.Popen(command, cwd=REPOSITORY if cwd is None else cwd, stdout=stream, stderr=subprocess.STDOUT,
                                 start_new_session=True, env=env)
        clock = _LogClock(log)
        try:
            callback(_pid(child.pid))
            while True:
                clock.tick()
                try:
                    code = child.wait(timeout=2)
                    clock.tick()
                    return code
                except subprocess.TimeoutExpired:
                    callback(_pid(child.pid))
        except BaseException:
            if child.poll() is not None:
                raise
            os.killpg(child.pid, signal.SIGINT)
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
            raise


def _spatial(job):
    """Receiver identity/cache are distinct from canonical source status."""
    from . import job_spatial, spatial_job_cache
    with jobs._locked(job) as root:
        request = jobs._request(root)
        if 'spatial' not in request:
            return None
        spec = request['spatial']
        return {'scene_id': spec['scene_id'], 'implementation_id': spec['implementation']['id'],
                'implementation_matches_current': spec['implementation'] == job_spatial.implementation(),
                'cache': spatial_job_cache.inspect(root, request)}


def _execution_controls(job, state, stop_after_spatial_cache):
    spatial = _spatial(job)
    if stop_after_spatial_cache is not None and spatial is None:
        raise BalagError('A receiver checkpoint requires a spatial job.')
    if state['state'] != 'complete' and spatial is not None and not spatial['implementation_matches_current']:
        raise BalagError('Spatial receiver implementation is stale; use its pinned implementation or create a new job.')


def create(job, output, *, stop_after=None, stop_after_cache=None, stop_after_spatial_cache=None,
           wait_seconds=0, retain_raw=False):
    if type(retain_raw) is not bool:
        raise BalagError('retain_raw must be an explicit boolean.')
    _controls(stop_after, stop_after_cache, wait_seconds, stop_after_spatial_cache)
    job = _directory(job)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(job):
        raise BalagError('Remote handle requires a new directory outside its immutable job.')
    state = jobs.execution_plan(job)
    _execution_controls(job, state, stop_after_spatial_cache)
    with jobs._locked(job) as locked:
        request = jobs._request(locked)
    value = jobs._seal({'contract': 'production-audition-v1', 'provider': 'modal',
        'job_path': os.path.relpath(job, output), 'job_id': state['job_id'], 'source_id': state['source_id'],
        'implementation_identity': request['implementation']['identity'], 'created_at': _now()}, 'handle_id')
    stage = Path(tempfile.mkdtemp(prefix='.production-remote-', dir=output.parent))
    try:
        (stage / 'remote.json').write_bytes(jobs._json(value))
        _publish_new(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return resume(output, stop_after=stop_after, stop_after_cache=stop_after_cache,
                  stop_after_spatial_cache=stop_after_spatial_cache,
                  wait_seconds=wait_seconds, retain_raw=retain_raw)


def _controls(stop_after, stop_after_cache, wait_seconds=0, stop_after_spatial_cache=None):
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 60:
        raise BalagError('Remote wait-seconds must be0..60.')
    if stop_after is not None and stop_after not in jobs.STAGES:
        raise BalagError('Unknown remote stop-after stage.')
    if stop_after_cache is not None and (type(stop_after_cache) is not int or not 1 <= stop_after_cache <= 4096):
        raise BalagError('Remote stop-after-cache must be1..4096.')
    if stop_after_spatial_cache is not None and (type(stop_after_spatial_cache) is not int
                                               or not 1 <= stop_after_spatial_cache <= 20):
        raise BalagError('Remote stop-after-spatial-cache must be1..20.')
    if sum(v is not None for v in (stop_after, stop_after_cache, stop_after_spatial_cache)) > 1:
        raise BalagError('Choose one explicit stage, completed-node or receiver checkpoint boundary.')


def _committed():
    script = REPOSITORY / 'scripts/modal_audition_job.py'
    if not script.is_file() or not (REPOSITORY / '.git').exists():
        raise BalagError('Remote execution requires the committed balag repository checkout.')
    dirty = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=all', '--',
        'src/balag', 'scripts', 'uv.lock', 'pyproject.toml'], cwd=REPOSITORY,
        capture_output=True, text=True, check=True)
    if dirty.stdout:
        raise BalagError('Commit implementation changes before remote execution.')
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPOSITORY, text=True).strip()


def _field_handle(directory):
    return read_json(_directory(directory) / 'remote.json', MAX_BYTES).get('contract') == 'production-field-remote-v1'


def resume(directory, *, stop_after=None, stop_after_cache=None, stop_after_spatial_cache=None,
           wait_seconds=0, retain_raw=False, stop_after_field_chunks=None):
    if read_json(_directory(directory) / 'remote.json', MAX_BYTES).get('contract') == 'production-surround-remote-v1':
        if any(v is not None for v in (stop_after, stop_after_cache, stop_after_spatial_cache, stop_after_field_chunks)) or retain_raw:
            raise BalagError('Surround handles accept no canonical/field checkpoint or raw-source controls.')
        from .production_surround_dispatch import resume as resume_surround
        return resume_surround(directory, wait_seconds=wait_seconds)
    if _field_handle(directory):
        if any(v is not None for v in (stop_after, stop_after_cache, stop_after_spatial_cache)) or retain_raw:
            raise BalagError('Field handles accept only field checkpoint/wait controls.')
        from .production_field_remote import resume as resume_field
        return resume_field(directory, stop_after_chunks=stop_after_field_chunks, wait_seconds=wait_seconds)
    if stop_after_field_chunks is not None:
        raise BalagError('A field checkpoint boundary requires a typed field handle.')
    if type(retain_raw) is not bool:
        raise BalagError('retain_raw must be an explicit boolean.')
    _controls(stop_after, stop_after_cache, wait_seconds, stop_after_spatial_cache)
    root = _directory(directory)
    with _control(root):
        handle, job, state = _request(root)
        prior = _attempts(root, handle)
        if state['invalid']:
            raise BalagError('Remote job has corrupt or stale stages; preserve and inspect the existing handle.')
        _execution_controls(job, state, stop_after_spatial_cache)
        if state['state'] == 'complete':
            return inspect(root)
        prior_observation = None
        if prior:
            deadline = time.monotonic() + wait_seconds
            status = inspect(root)
            app = _app_from_log(root, prior[-1])
            observed = _observe(app, timeout=min(45, wait_seconds) if wait_seconds else 45) if app else None
            status['provider_observation'] = observed
            status['process_liveness'] = 'provider_stopped' if observed and observed['state'] == 'stopped' else 'worker_unknown'
            while (status['process_liveness'] != 'provider_stopped' and wait_seconds
                   and prior[-1].get('finished_at') and time.monotonic() < deadline):
                observed = status.get('provider_observation') or {}
                if observed.get('state') not in ('stopping...', 'ephemeral', 'ephemeral (detached)'):
                    break
                time.sleep(min(2, max(0, deadline - time.monotonic())))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                observed = _observe(observed['app_id'], timeout=min(45, remaining))
                print('BALAG_REMOTE_PROVIDER_STATE=' + json.dumps(observed), file=sys.stderr, flush=True)
                status['provider_observation'] = observed
                status['process_liveness'] = 'provider_stopped' if observed['state'] == 'stopped' else 'worker_unknown'
            if status['process_liveness'] != 'provider_stopped':
                raise BalagError('Previous remote liveness is running or unknown; inspect the same handle, do not redispatch.')
            prior_observation = status['provider_observation']
        jobs.execution_plan(job)  # Refuse corrupt or stale implementations before spawning.
        script = REPOSITORY / 'scripts/modal_audition_job.py'
        if len(prior) >= MAX_ATTEMPTS:
            raise BalagError('Remote handle already has64attempts.')
        commit = _committed()
        index = len(prior) + 1
        prefix = f'attempt-{index:03d}'
        output = root / (prefix + '-checkpoint.tar.gz')
        command = [*_modal(), 'run', str(script), '--job', str(job), '--output', str(output)]
        if stop_after:
            command += ['--stop-after', stop_after]
        # The generic runner exposes raw-node interruption through this explicit
        # numeric option, without executing both recovery rounds automatically.
        if stop_after_cache:
            command += ['--stop-after-cache', str(stop_after_cache)]
        if stop_after_spatial_cache is not None:
            command += ['--stop-after-spatial-cache', str(stop_after_spatial_cache)]
        if retain_raw:
            command += ['--retain-raw']
        attempt = {'contract': 'production-remote-attempt-v1', 'handle_id': handle['handle_id'],
            'id': uuid.uuid4().hex, 'index': index, 'source_commit': commit,
            'started_at': _now(), 'controller': _pid(), 'child': None, 'state': 'launching',
            'dispatched_receipts': {k: v['receipt_id'] for k, v in state['verified_stages'].items()},
            'stop_after': stop_after, 'stop_after_cache': stop_after_cache,
            'stop_after_spatial_cache': stop_after_spatial_cache,
            'retain_raw': retain_raw,
            'prior_provider_observation': prior_observation,
            'log': prefix + '.log', 'checkpoint': output.name}
        def save(child=None):
            if child is not None:
                attempt.update(child=child, state='running')
            app = _app_from_log(root, attempt)
            if app and 'app_id' not in attempt:
                attempt['app_id'] = app
                print('BALAG_REMOTE_PROVIDER=' + json.dumps({'app_id': app, 'handle_id': handle['handle_id'],
                    'attempt': index}), file=sys.stderr, flush=True)
            progress = _progress_from_log(root, attempt)
            if progress and progress != attempt.get('latest_observed_progress'):
                attempt['latest_observed_progress'] = progress
                print('BALAG_PROGRESS=' + json.dumps(progress), file=sys.stderr, flush=True)
            _save(root, prefix + '.json', jobs._seal(attempt, 'record_id'))
        save()
        try:
            code = _launch(command, root / (prefix + '.log'), save)
            attempt.update(returncode=code, state='returned' if code == 0 else 'uncertain')
            if code == 0:
                report = read_json(Path(str(output) + '.json'), MAX_BYTES)
                actual = jobs.status(job)
                if (report.get('job_id') != handle['job_id'] or report.get('source_commit') != commit
                        or report.get('state') != actual['state']
                        or report.get('checkpoint', {}).get('sha256') != jobs._hash_file(output)['sha256']):
                    raise BalagError('Remote return is not bound to its canonical job/checkpoint.')
                attempt.update(state='complete' if actual['state'] == 'complete' else 'stopped_at_boundary',
                               checkpoint_sha256=report['checkpoint']['sha256'],
                               worker_reports=report['worker_reports'])
        except BaseException:
            attempt['state'] = 'uncertain'
            raise
        finally:
            attempt['finished_at'] = _now()
            returned = Path(str(output) + '.returned-1.tar.gz')
            if returned.exists() or returned.is_symlink():
                try:
                    attempt['returned_checkpoint'] = {'file': returned.name,
                        **jobs._hash_file(returned, maximum=jobs.MAX_TOTAL),
                        'validation': 'transport-bytes-retained; restore validates the canonical capsule'}
                except (BalagError, OSError) as error:
                    attempt['returned_checkpoint_error'] = type(error).__name__
            save()
            _save(root, 'resume-index.json', {'contract': 'production-remote-resume-v1',
                'handle_id': handle['handle_id'], 'request': 'remote.json',
                'latest_attempt': prefix + '.json', 'inspect_command': ['balag', 'production', 'status', str(root), '--live', '--json'],
                'resume_command': ['balag', 'production', 'resume', str(root), '--json']})
        if code:
            raise BalagError('Remote controller failed; retained log/checkpoint and live handle require inspection.')
    return inspect(root)


def restore(directory, checkpoint, sha256, output):
    """Restore a saved handle+externally authenticated capsule into a new session.

    The original sealed handle/attempts remain exact; a separate local locator
    binds its relocated copy to the imported job. No provider call is made here.
    """
    from .job_transport import import_job
    if not isinstance(sha256, str) or not re.fullmatch('[a-f0-9]{64}', sha256):
        raise BalagError('Restore requires an explicit checkpoint SHA256.')
    original = _directory(directory)
    handle = _handle(original)
    attempts = _attempts(original, handle)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(original):
        raise BalagError('Restore needs a new session directory outside the saved handle.')
    stage = Path(tempfile.mkdtemp(prefix='.production-restore-', dir=output.parent))
    try:
        imported = import_job(checkpoint, stage / 'job', expected_job_id=handle['job_id'], expected_sha256=sha256)
        if imported['source_id'] != handle['source_id'] or imported['state'] == 'invalid':
            raise BalagError('Restored checkpoint is not the saved handle source.')
        local = stage / 'remote'
        local.mkdir()
        names = ['remote.json']
        for attempt in attempts:
            prefix = f"attempt-{attempt['index']:03d}"
            names.append(prefix + '.json')
            if (original / (prefix + '.log')).exists():
                names.append(prefix + '.log')
        total, inventory = 0, {}
        for name in names:
            with (local / name).open('xb') as target:
                actual = jobs._hash_file(original / name, copy_to=target, maximum=16 * 1024 * 1024)
            total += actual['bytes']
            if total > 16 * 1024 * 1024:
                raise BalagError('Restored controller history exceeds16MiB; retain originals and select a bounded handoff.')
            inventory[name] = actual
        locator = jobs._seal({'contract': 'production-remote-location-v1', 'handle_id': handle['handle_id'],
                             'job_path': '../job'}, 'location_id')
        (local / 'location.json').write_bytes(jobs._json(locator))
        # Keep the explicitly selected capsule as a portable boundary. Older
        # archives stay at the saved origin, rather than duplicating up to64caps.
        with (local / 'restored-input.tar.gz').open('xb') as target:
            capsule = jobs._hash_file(Path(checkpoint), copy_to=target, maximum=jobs.MAX_TOTAL)
        if capsule['sha256'] != sha256:
            raise BalagError('Checkpoint changed while restoring; no session published.')
        _request(local)  # Verifies the relocated source and implementation binding.
        receipt = jobs._seal({'contract': 'production-remote-restore-v1', 'handle_id': handle['handle_id'],
            'job_id': imported['job_id'], 'source_id': imported['source_id'], 'capsule': capsule,
            'copied_controller_files': inventory, 'location_id': locator['location_id'],
            'verified_stages': list(imported['verified_stages']),
            'scope': 'Byte-authenticated relocation; provider liveness remains unobserved. Historical archives stay at origin.'}, 'restore_id')
        (stage / 'restore.json').write_bytes(jobs._json(receipt))
        (stage / 'resume-index.json').write_bytes(jobs._json({'contract': 'production-remote-resume-v1',
            'handle_id': handle['handle_id'], 'request': 'remote/remote.json',
            'inspect_command': ['balag', 'production', 'status', str(output / 'remote'), '--live', '--json'],
            'resume_command': ['balag', 'production', 'resume', str(output / 'remote'), '--json']}))
        _publish_new(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {'contract': receipt['contract'], 'restore_id': receipt['restore_id'], 'directory': str(output),
        'handle_id': handle['handle_id'], 'job_id': imported['job_id'], 'verified_stages': receipt['verified_stages'],
        'process_liveness': 'unobserved', 'resume_command': ['balag', 'production', 'resume', str(output / 'remote'), '--json']}


def _prior_stop(root, handle, prior, wait_seconds, *, description, label):
    if not prior:
        return None
    last = prior[-1]
    if (
        last.get("state") == "not_dispatched"
        and last.get("finished_at")
        and "dispatch_started_at" not in last
        and last.get("child") is None
        and _app_from_log(root, last) is None
    ):
        return None  # Proven local preparation failure never crossed submission.
    if not last.get("finished_at") and any(
        _alive(last.get(k)) for k in ("controller", "child")
    ):
        raise BalagError("Previous " + label + " controller is live; inspect the same handle.")
    app = _app_from_log(root, last)
    deadline = time.monotonic() + wait_seconds
    while True:
        observed = _observe(app, description=description) if app else None
        if observed and observed["state"] == "stopped":
            return observed
        if not (
            last.get("finished_at")
            and observed
            and observed["state"] in ("stopping...", "ephemeral", "ephemeral (detached)")
            and time.monotonic() < deadline
        ):
            raise BalagError(
                "Previous " + label + " provider is live or unknown; inspect the same handle, do not redispatch."
            )
        time.sleep(min(2, max(0, deadline - time.monotonic())))
