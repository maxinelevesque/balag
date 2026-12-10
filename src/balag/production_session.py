"""Small source-bound pointers over jobs/variants/remote handles; no duplicate engine."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat

from . import jobs
from .authoring import _directory, _publish_new
from .bounded_io import read_json
from .errors import BalagError
from .project import identifier
from .render_journal import _atomic_json
from .schemas import DRAFT, ID, _object

MAX_BYTES = 128 * 1024
MAX_ENTRIES = 32
CONTRACT = 'production-session-v1'


def schema():
    hashed = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
    path = {'type': 'string', 'minLength': 1, 'maxLength': 4096}
    entry = _object({'id': ID, 'job_path': path, 'job_id': hashed, 'source_id': hashed,
                     'remote_path': path,
                     'remote_expected': {'type': 'boolean'},
                     'parent': {'oneOf': [ID, {'type': 'null'}]},
                     'variant_path': {'oneOf': [path, {'type': 'null'}]}},
                    ('id', 'job_path', 'remote_path', 'remote_expected', 'job_id',
                     'source_id', 'parent', 'variant_path'))
    return {'$schema': DRAFT, '$id': 'urn:balag:production-session:1', **_object({
        'contract': {'const': CONTRACT}, 'id': ID,
        'title': {'type': 'string', 'minLength': 1, 'maxLength': 256}, 'active': ID,
        'entries': {'type': 'array', 'minItems': 1, 'maxItems': MAX_ENTRIES, 'items': entry},
        'session_receipt_id': hashed},
        ('contract', 'id', 'title', 'active', 'entries', 'session_receipt_id'))}


def _read(root):
    from jsonschema import Draft202012Validator
    value = jobs._unseal(read_json(root / 'session.json', MAX_BYTES), 'session_receipt_id')
    if next(Draft202012Validator(schema()).iter_errors(value), None):
        raise BalagError('Corrupt or unknown production session.')
    seen = set()
    for row in value['entries']:
        if (row['id'] in seen or (row['parent'] is not None and row['parent'] not in seen)
                or (row['parent'] is None) != (row['variant_path'] is None)):
            raise BalagError('Session entries have duplicate IDs or invalid lineage.')
        seen.add(row['id'])
    if value['active'] not in seen:
        raise BalagError('Session active entry is unavailable.')
    return value


def _path(root, name):
    path = Path(name)
    return path if path.is_absolute() else root / path


def _entry(value, name=None):
    selected = value['active'] if name is None else name
    for row in value['entries']:
        if row['id'] == selected:
            return row
    raise BalagError('Unknown session entry: ' + str(selected))


def _job(root, row):
    path = _path(root, row['job_path'])
    state = jobs.status(path)
    if any(row[key] != state[key] for key in ('job_id', 'source_id')):
        raise BalagError('Session points at a different job/source; preserve the original reference.')
    return path, state


def _save(root, value):
    value = {key: item for key, item in value.items() if key != 'session_receipt_id'}
    value = jobs._seal(value, 'session_receipt_id')
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _atomic_json(descriptor, 'session.json', value, MAX_BYTES)
    finally:
        os.close(descriptor)


@contextmanager
def _control(root):
    fd = os.open(root / 'control.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError('Session lock must be an unlinked regular file.')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BalagError('Another session operation is running; inspect its saved handles.') from None
        yield
    finally:
        os.close(fd)


def create(job, output, *, id, title=None, remote=None):
    identifier(id, 'session id')
    title = id if title is None else title
    if not isinstance(title, str) or not 1 <= len(title) <= 256:
        raise BalagError('Session title must be 1..256 characters.')
    job = _directory(job)
    state = jobs.status(job)
    if state['invalid']:
        raise BalagError('Inspect corrupt/stale canonical job stages before starting a session.')
    if remote is not None:
        from . import production_remote
        remote = _directory(remote)
        bound = production_remote.inspect(remote)
        if (bound.get('contract') != 'production-remote-status-v1'
                or any(bound[key] != state[key] for key in ('job_id', 'source_id'))
                or Path(bound['job']).resolve() != job.resolve()):
            raise BalagError('Supplied remote handle belongs to another job/source.')
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(job):
        raise BalagError('Choose a new session directory outside the immutable job.')
    import tempfile
    import shutil
    stage = Path(tempfile.mkdtemp(prefix='.balag-session-', dir=output.parent))
    try:
        value = {'contract': CONTRACT, 'id': id, 'title': title, 'active': 'original',
                 'entries': [{'id': 'original', 'job_path': os.path.relpath(job, output),
                              'remote_path': os.path.relpath(remote, output) if remote else 'remote/original',
                              'remote_expected': remote is not None,
                              'job_id': state['job_id'], 'source_id': state['source_id'],
                              'parent': None, 'variant_path': None}]}
        _save(stage, value)
        _read(stage)
        _publish_new(stage, output)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return inspect(output)


def inspect(directory, *, live=False, max_bytes=12000):
    from . import production, production_remote
    root = _directory(directory)
    value = _read(root)
    row = _entry(value)
    job, state = _job(root, row)
    spatial = production_remote._spatial(job)
    known = {item['id'] for item in value['entries'] if item['variant_path'] is not None}
    variants = root / 'variants'
    unregistered = []
    if variants.exists() or variants.is_symlink():
        _directory(variants)
        for path in variants.iterdir():
            if len(unregistered) >= MAX_ENTRIES:
                raise BalagError('Too many unregistered variants; inspect the retained directory.')
            if path.name not in known:
                unregistered.append(path.name)
        unregistered.sort()
    variant = None
    if row['variant_path'] is not None:
        parent = _entry(value, row['parent'])
        parent_job, _ = _job(root, parent)
        variant = production.inspect(_path(root, row['variant_path']), parent=parent_job,
                                     max_bytes=MAX_BYTES)
        if variant['candidate'] != {key: row[key] for key in ('job_id', 'source_id')}:
            raise BalagError('Session variant differs from its candidate binding.')
    remote = _path(root, row['remote_path'])
    remote_state = None
    if remote.exists() or remote.is_symlink():
        remote_state = production_remote.inspect(remote, live=live, max_bytes=MAX_BYTES)
        if (remote_state.get('contract') != 'production-remote-status-v1'
                or any(remote_state[key] != row[key] for key in ('job_id', 'source_id'))
                or Path(remote_state['job']).resolve() != job.resolve()):
            raise BalagError('Session remote handle belongs to another job/source.')
    if state['invalid']:
        action = 'inspect_invalid_stages'
    elif unregistered:
        action = 'inspect_and_adopt_retained_variant'
    elif state['state'] == 'complete':
        action = 'audition_or_revise'
    elif not state['implementation_matches']:
        action = 'use_pinned_implementation_or_new_job'
    elif spatial is not None and not spatial['implementation_matches_current']:
        action = 'use_pinned_spatial_implementation_or_new_job'
    elif row['remote_expected'] and remote_state is None:
        action = 'restore_missing_remote_handle'
    elif variant and variant['parent_evidence_status'] != 'current':
        action = 'inspect_stale_parent_binding'
    else:
        action = 'resume_existing_handle' if remote_state else 'submit_existing_job'
    result = {'contract': 'production-session-status-v1', 'id': value['id'],
              'title': value['title'], 'session_receipt_id': value['session_receipt_id'],
              'active': row['id'], 'entries': [{key: item[key] for key in
                   ('id', 'parent', 'job_id', 'source_id')} for item in value['entries']],
              'job': str(job), 'job_state': state['state'], 'invalid_stages': state['invalid'],
              'implementation_matches_current': state['implementation_matches'],
              'verified_stage_receipts': {name: receipt['receipt_id'] for name, receipt
                                           in state['verified_stages'].items()},
              'revision': variant, 'remote': remote_state, 'next_action': action,
              'remote_expected': row['remote_expected'],
              'unregistered_variants': unregistered,
              'resume_command': ['balag', 'production', 'session-resume', str(root), '--json'],
              'artifacts_command': ['balag', 'job', 'artifacts', str(job), '--json'],
              'scope': 'Active/parent pointers verified against authoritative jobs/variants/handles; '
                       'other historical IDs are recorded, not freshly inspected. No DSP. '
                       'Inspecting does not submit work. Unknown provider liveness forbids duplicate dispatch.'}
    if spatial is not None:
        result['spatial'] = spatial
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise BalagError('Session max-bytes must be 1024..131072.')
    if len(jobs._json(result)) > max_bytes:
        raise BalagError('Session context exceeds max-bytes; request a larger budget.')
    return result


def resume(directory, *, stop_after=None, stop_after_cache=None, stop_after_spatial_cache=None, wait_seconds=0):
    from . import production_remote
    production_remote._controls(stop_after, stop_after_cache, wait_seconds, stop_after_spatial_cache)
    root = _directory(directory)
    with _control(root):
        value = _read(root)
        row = _entry(value)
        job, state = _job(root, row)
        if inspect(root, max_bytes=MAX_BYTES)['unregistered_variants']:
            raise BalagError('Unregistered variant retained; inspect/adopt it before more execution.')
        if state['invalid']:
            raise BalagError('Session job is corrupt/stale; inspect it before execution.')
        production_remote._execution_controls(job, state, stop_after_spatial_cache)
        if row['variant_path'] is not None:
            summary = inspect(root, max_bytes=MAX_BYTES)
            if summary['revision']['parent_evidence_status'] != 'current':
                raise BalagError('Session revision parent is stale or unavailable.')
        if state['state'] == 'complete':
            return {'execution': 'not_started_complete_job', 'session': inspect(root)}
        if not state['implementation_matches']:
            raise BalagError('Session job is corrupt/stale; inspect it before execution.')
        target = _path(root, row['remote_path'])
        options = {'stop_after': stop_after, 'stop_after_cache': stop_after_cache,
                   'stop_after_spatial_cache': stop_after_spatial_cache,
                   'wait_seconds': wait_seconds, 'retain_raw': True}
        if target.exists() or target.is_symlink():
            status = production_remote.inspect(target, max_bytes=MAX_BYTES)
            if (status.get('contract') != 'production-remote-status-v1'
                    or any(status[key] != row[key] for key in ('job_id', 'source_id'))
                    or Path(status['job']).resolve() != job.resolve()):
                raise BalagError('Session remote handle belongs to another job/source.')
            row['remote_expected'] = True
            _save(root, value)
            result = production_remote.resume(target, **options)
        else:
            if row['remote_expected']:
                raise BalagError('Recorded remote handle is missing; restore it instead of redispatching.')
            # Persist intent BEFORE crossing the existing controller's submission
            # boundary. Losing a handle is never evidence that no worker started.
            row['remote_expected'] = True
            _save(root, value)
            target.parent.mkdir(exist_ok=True)
            result = production_remote.create(job, target, **options)
    return {'execution': 'existing_remote_controller', 'remote_result': result,
            'session': inspect(root, max_bytes=MAX_BYTES)}


def revise(directory, candidate, declaration, *, feedback_paths=(), native_bundle=None,
           spatial_scene=None, drop_spatial=False, hrtf_dataset=None):
    from . import production
    root = _directory(directory)
    name = declaration.get('id') if isinstance(declaration, dict) else None
    identifier(name, 'revision id')
    with _control(root):
        value = _read(root)
        if len(value['entries']) >= MAX_ENTRIES or any(row['id'] == name for row in value['entries']):
            raise BalagError('Session entry already exists or session is full; retain its evidence.')
        parent = _entry(value)
        parent_job, _ = _job(root, parent)
        variants = root / 'variants'
        variants.mkdir(exist_ok=True)
        target = variants / name
        if target.exists() or target.is_symlink():
            raise BalagError('Unregistered variant already exists: inspect and retain it; do not overwrite.')
        production.revise(parent_job, candidate, declaration, target,
                          feedback_paths=feedback_paths, native_bundle=native_bundle,
                          spatial_scene=spatial_scene, drop_spatial=drop_spatial, hrtf_dataset=hrtf_dataset)
        state = jobs.status(target / 'job')
        value['entries'].append({'id': name, 'parent': parent['id'],
                                 'remote_path': 'remote/' + name,
                                 'remote_expected': False,
                                 'variant_path': str(target.relative_to(root)),
                                 'job_path': str((target / 'job').relative_to(root)),
                                 'job_id': state['job_id'], 'source_id': state['source_id']})
        value['active'] = name
        _save(root, value)
    return inspect(root)


def comparison_plan(directory, spec, *, before=None, after=None, max_bytes=12000):
    from . import audition_package
    root = _directory(directory)
    value = _read(root)
    right = _entry(value, after)
    left = _entry(value, before if before is not None else right['parent'])
    if left['id'] == right['id']:
        raise BalagError('Choose two distinct session entries for comparison.')
    old, _ = _job(root, left)
    new, _ = _job(root, right)
    return audition_package.plan(old, new, spec, max_bytes=max_bytes)


def adopt(directory, name, *, parent):
    """Recover an atomically published variant after a session-index update failed."""
    from . import production
    identifier(name, 'variant id')
    root = _directory(directory)
    with _control(root):
        value = _read(root)
        if len(value['entries']) >= MAX_ENTRIES or any(row['id'] == name for row in value['entries']):
            raise BalagError('Session entry already exists or session is full.')
        parent_row = _entry(value, parent)
        parent_job, _ = _job(root, parent_row)
        target = root / 'variants' / name
        summary = production.inspect(target, parent=parent_job)
        if summary['id'] != name or summary['parent_evidence_status'] != 'current':
            raise BalagError('Retained variant does not match its ID/current parent.')
        value['entries'].append({'id': name, 'parent': parent,
                                 'variant_path': 'variants/' + name,
                                 'job_path': 'variants/' + name + '/job',
                                 'remote_path': 'remote/' + name,
                                 'remote_expected': False,
                                 **summary['candidate']})
        value['active'] = name
        _save(root, value)
    return inspect(root)


def select(directory, name):
    from . import production
    root = _directory(directory)
    with _control(root):
        value = _read(root)
        row = _entry(value, name)
        _job(root, row)
        if row['variant_path'] is not None:
            parent_job, _ = _job(root, _entry(value, row['parent']))
            bound = production.inspect(_path(root, row['variant_path']), parent=parent_job)
            if bound['candidate'] != {key: row[key] for key in ('job_id', 'source_id')}:
                raise BalagError('Session variant differs from its candidate binding.')
        value['active'] = name
        _save(root, value)
    return inspect(root)
