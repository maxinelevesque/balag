"""Source-bound durable audition records; stdlib only, no implicit execution.

Workers publish completed stages here. Status verifies the consumed source and
artifact bytes; it never treats a saved state file as proof of process liveness.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

from .authoring import _directory, _publish_new
from .bounded_io import read_json, read_regular
from .context import _source_snapshot
from .errors import BalagError
from .project import digest
from .render_journal import _atomic_json, _wave_header

CONTRACT = 'audition-job-v1'
STAGES = ('render', 'analysis', 'audition')
MAX_METADATA = 256 * 1024
MAX_FILE = 256 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024
_HASH = re.compile(r'[a-f0-9]{64}\Z')
_RENDER_FILES = ('project.py', 'notation.py', 'schemas.py', 'render.py', 'render8.py',
    'render_journal.py', 'mix.py', 'track_effects.py', 'automation8.py', 'effects_dynamic.py',
    'gain_automation.py', 'gain_streaming.py', 'bus_render.py', 'routing.py',
    'backends/__init__.py', 'backends/supercollider.py', 'analysis.py', 'views.py',
    'spectral.py', 'runtime.py', 'progress.py', 'assets.py', 'jobs.py',
    'job_worker.py', 'job_transport.py', 'job_assets.py', 'job_cache.py',
    'expression9.py', 'backends/expression9.py', 'operators10.py', 'backends/operators10.py',
    'instrument_assets.py', 'instrument_controls.py', 'resonance11.py', 'backends/resonance11.py', 'waveforms12.py', 'table_assets12.py', 'backends/waveforms12.py', 'granular13.py', 'backends/granular13.py',
    'musical_time.py', 'tempo_delay15.py', 'performance15.py', 'source15.py',
    'backends/performance15.py', 'backends/musical_time.py', 'production14.py', 'depth14.py', 'render14.py',
    'sample_map.py', 'sampler16.py', 'backends/sample16.py',
    'circuit17.py', 'circuit_native.py', 'native_registry.json', 'job_native.py',
    'circuit_runtime.py', 'backends/circuit17.py', 'circuit_native2.py', 'circuit18.py', 'backends/circuit18.py', 'circuit19.py', 'backends/circuit19.py',
    'circuit_variation.py','circuit20.py','backends/circuit20.py','source21.py','connected21.py','poly21.py')


_RENDER_FILES += ('source22.py','keybed22.py','tine22.py','tine_bank22.py','modal22.py','modal_source22.py','backends/physical22.py')
_RENDER_FILES += ('source23.py','studio_preamp23.py','studio_stream23.py','studio_tape23.py','studio_tape_stream23.py','studio_band23.py','studio_band_stream23.py','studio_ir23.py','ir_assets23.py','studio_ir_stream23.py')


def implementation_identity():
    root = Path(__file__).parent
    files = {name: hashlib.sha256(read_regular(root / name, 2 * 1024 * 1024)).hexdigest()
             for name in _RENDER_FILES}
    return {'contract': CONTRACT, 'files_sha256': files, 'identity': digest(files)}


def _json(value):
    raw = (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()
    if len(raw) > MAX_METADATA:
        raise BalagError('Job metadata exceeds its 256 KiB bound.')
    return raw


def _seal(value, field):
    return {**value, field: digest(value)}


def _unseal(value, field):
    if not isinstance(value, dict) or value.get(field) != digest({k: v for k, v in value.items() if k != field}):
        raise BalagError('Job metadata identity does not match its content.')
    return value


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}', value):
        raise BalagError('Artifact names must be simple bounded file names.')
    return value


def create_job(directory, output, *, bars=None, solo=None, stems=False, gain_backend='streaming', native_bundle=None,
               spatial_scene=None, hrtf_dataset=None):
    if hrtf_dataset is not None and spatial_scene is None:
        raise BalagError('An HRTF input requires an explicit spatial scene.')
    project, sources = _source_snapshot(directory)
    if bars is None:
        bounds = [1, project.config['bars']]
    elif isinstance(bars, str) and re.fullmatch(r'[1-9][0-9]*-[1-9][0-9]*', bars):
        bounds = list(map(int, bars.split('-')))
    else:
        raise BalagError('Job bars must use inclusive FIRST-LAST.')
    if not 1 <= bounds[0] <= bounds[1] <= project.config['bars']:
        raise BalagError('Job bars exceed the source geometry.')
    if solo is not None:
        if not isinstance(solo, str):
            raise BalagError('Job solo must be a track ID string.')
        solo = solo.removeprefix('track:')
        if solo not in {track['id'] for track in project.tracks}:
            raise BalagError('Job solo must name an existing track.')
    if type(stems) is not bool or gain_backend not in ('streaming', 'ffmpeg'):
        raise BalagError('Invalid stems or gain processor selection.')
    request = {'schema_version': 2, 'contract': CONTRACT,
        'source_id': project.identity,
        'source_files_sha256': {name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()},
        'implementation': implementation_identity(),
        'selection': {'bars': bounds, 'solo': solo, 'stems': stems, 'gain_backend': gain_backend},
        'geometry': {'sample_rate': project.config['sample_rate'], 'channels': 2,
                     'frames': project.frame_at_bar(bounds[1] + 1) - project.frame_at_bar(bounds[0])},
        'runtime_policy': 'Resolved worker backend/tool identities must bind every published stage.'}
    output = Path(output).absolute()
    parent = _directory(output.parent)
    output = parent / output.name
    stage = Path(tempfile.mkdtemp(prefix='.balag-job-', dir=parent))
    try:
        from .job_assets import snapshot
        request['asset_files_sha256'] = snapshot(project, stage)
        from .job_native import snapshot as native_snapshot
        dependency = native_snapshot(project, stage, native_bundle)
        if dependency is not None:
            request.update(schema_version=3, native_dependency=dependency)
        if spatial_scene is not None:
            from .job_spatial import snapshot as spatial_snapshot
            request.update(schema_version=4, native_dependency=dependency,
                           spatial=spatial_snapshot(project, request['selection'], spatial_scene, stage, hrtf_dataset))
        request = _seal(request, 'job_id')
        for name, raw in sources.items():
            path = stage / 'source' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        if spatial_scene is not None:
            from .job_spatial import return_budget
            return_budget(stage, request)
        (stage / 'request.json').write_bytes(_json(request))
        (stage / 'stages').mkdir()
        (stage / 'objects').mkdir()
        (stage / 'job.lock').touch(mode=0o600)
        _publish_new(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {'job_id': request['job_id'], 'directory': str(output), 'state': 'ready',
            'execution': 'not_started', 'next': 'balag job plan JOB_DIRECTORY --json'}


@contextmanager
def _locked(directory, *, write=False):
    root = _directory(directory)
    for child in ('source', 'stages', 'objects'):
        _directory(root / child)
    descriptor = os.open(root / 'job.lock', os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        import stat
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise BalagError('Invalid job lock file.')
        try:
            fcntl.flock(descriptor, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BalagError('Job is currently owned by another reader/writer; retry status later.') from None
        yield root
    finally:
        os.close(descriptor)


def _request(root):
    request = _unseal(read_json(root / 'request.json', MAX_METADATA), 'job_id')
    required = {'schema_version', 'contract', 'source_id', 'source_files_sha256', 'implementation',
                'selection', 'geometry', 'runtime_policy', 'job_id'}
    if request.get('schema_version') in (2, 3, 4):
        required.add('asset_files_sha256')
    if request.get('schema_version') in (3, 4):
        required.add('native_dependency')
    if request.get('schema_version') == 4:
        required.add('spatial')
    if set(request) != required or type(request['schema_version']) is not int or request['schema_version'] not in (1, 2, 3, 4) or request['contract'] != CONTRACT:
        raise BalagError('Unsupported job request contract.')
    project, sources = _source_snapshot(root / 'source')
    actual = {name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()}
    if actual != request['source_files_sha256'] or project.identity != request['source_id']:
        raise BalagError('Job source snapshot is corrupt or changed; create a new job for edits.')
    from .job_assets import verify
    verify(root, project, request.get('asset_files_sha256', {}))
    from .job_native import verify as verify_native
    verify_native(root, project, request.get('native_dependency'))
    selection = request['selection']
    if (not isinstance(selection, dict) or set(selection) != {'bars', 'solo', 'stems', 'gain_backend'}
            or type(selection['stems']) is not bool or selection['gain_backend'] not in ('streaming', 'ffmpeg')):
        raise BalagError('Invalid job selection contract.')
    bounds = selection['bars']
    if (not isinstance(bounds, list) or len(bounds) != 2 or any(type(v) is not int for v in bounds)
            or not 1 <= bounds[0] <= bounds[1] <= project.config['bars']
            or selection['solo'] is not None and selection['solo'] not in {t['id'] for t in project.tracks}):
        raise BalagError('Invalid job source selection.')
    geometry = {'sample_rate': project.config['sample_rate'], 'channels': 2,
                'frames': project.frame_at_bar(bounds[1] + 1) - project.frame_at_bar(bounds[0])}
    if request['geometry'] != geometry:
        raise BalagError('Job geometry does not match its exact source selection.')
    if 'spatial' in request:
        from .job_spatial import verify as verify_spatial, return_budget
        verify_spatial(root, project, selection, request['spatial'])
        return_budget(root, request)
    return request


def _hash_file(path, *, copy_to=None, maximum=MAX_FILE):
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    import stat
    with os.fdopen(descriptor, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not 0 < before.st_size <= maximum:
            raise BalagError('Job artifacts must be nonempty bounded regular files.')
        value, size = hashlib.sha256(), 0
        while block := stream.read(1024 * 1024):
            size += len(block)
            if size > maximum:
                raise BalagError('Job artifact exceeds its byte bound.')
            value.update(block)
            if copy_to is not None:
                copy_to.write(block)
        after = os.fstat(stream.fileno())
        named = os.stat(path, follow_symlinks=False)
        fields = ('st_dev', 'st_ino', 'st_nlink', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if size != before.st_size or any(getattr(before, key) != getattr(after, key)
                or getattr(before, key) != getattr(named, key) for key in fields):
            raise BalagError('Job artifact changed while reading.')
    return {'sha256': value.hexdigest(), 'bytes': size}


def _stage(root, name, request, previous):
    path = root / 'stages' / (name + '.json')
    if not path.exists() and not path.is_symlink():
        return None
    value = _unseal(read_json(path, MAX_METADATA), 'receipt_id')
    if (set(value) != {'schema_version', 'job_id', 'stage', 'parent_receipt_id', 'runtime',
                      'object', 'files', 'receipt_id'} or type(value['schema_version']) is not int or value['schema_version'] != 1
            or value['job_id'] != request['job_id'] or value['stage'] != name
            or value['parent_receipt_id'] != previous or not isinstance(value['runtime'], dict)
            or not value['runtime'] or not re.fullmatch(r'[a-f0-9]{32}', value['object'])
            or not isinstance(value['files'], dict) or not 1 <= len(value['files']) <= 128):
        raise BalagError('Job stage receipt is stale or invalid.')
    if {'render': 'mix.wav', 'analysis': 'analysis.json', 'audition': 'listening.mp3'}[name] not in value['files']:
        raise BalagError('Job stage is missing its required artifact.')
    folder = _directory(root / 'objects' / value['object'])
    if set(p.name for p in folder.iterdir()) != set(value['files']):
        raise BalagError('Job artifact inventory changed.')
    total = 0
    for filename, expected in value['files'].items():
        actual = _hash_file(folder / _name(filename))
        total += actual['bytes']
        if actual != expected or total > MAX_TOTAL:
            raise BalagError('Job artifact bytes do not match their receipt.')
    if name == 'render':
        _validate_wave(folder / 'mix.wav', request)
    if name == 'audition' and 'spatial' in request:
        from .job_spatial import verify_stage
        verify_stage(root, request, folder, value['files'])
    return value


def _validate_wave(path, request):
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        try:
            _wave_header(stream.fileno(), info.st_size, 'mix.wav',
                         request['geometry']['sample_rate'], request['geometry']['frames'])
        except ValueError as error:
            raise BalagError('Job WAV geometry is invalid: ' + str(error)) from error


def _inspect(root, request):
    stages, previous, invalid, runtime = {}, None, None, None
    for name in STAGES:
        try:
            receipt = _stage(root, name, request, previous)
            if receipt is not None and runtime is not None and receipt['runtime'] != runtime:
                raise BalagError('Job stage runtime differs from its parent.')
        except (BalagError, OSError, ValueError, KeyError, TypeError) as error:
            invalid = {'stage': name, 'reason': str(error)}
            break
        if receipt is None:
            break
        stages[name] = receipt
        runtime = receipt['runtime']
        previous = receipt['receipt_id']
    next_stage = next((name for name in STAGES if name not in stages), None)
    result = {'schema_version': 1, 'job_id': request['job_id'], 'source_id': request['source_id'],
            'state': 'invalid' if invalid else 'complete' if next_stage is None else 'partial' if stages else 'ready',
            'process_liveness': 'unknown', 'implementation_matches': request['implementation'] == implementation_identity(),
            'verified_stages': {name: {'receipt_id': value['receipt_id'], 'files': value['files'],
                                     'runtime': value['runtime']} for name, value in stages.items()},
            'next_stage': next_stage, 'invalid': invalid,
            'limitations': ['Receipts verify stored bytes, not process liveness or musical preference.',
                           'Runtime/tool equality must be checked by the executing worker before cache reuse.']}
    attempt = root / 'worker-result.json'
    result['last_attempt'] = None
    if attempt.exists() or attempt.is_symlink():
        try:
            value = read_json(attempt, MAX_METADATA)
            if (value.get('contract') != 'audition-worker-v1' or value.get('job_id') != request['job_id']
                    or value.get('outcome') not in ('complete', 'stopped_at_stage', 'stopped_at_checkpoint', 'stopped_at_spatial_checkpoint', 'failed')):
                raise BalagError('Unknown worker attempt binding.')
            result['last_attempt'] = {key: value[key] for key in
                ('session_id', 'provider_task_id', 'outcome', 'executed', 'reused', 'error_type') if key in value}
        except (BalagError, ValueError, OSError) as error:
            result['last_attempt'] = {'outcome': 'unverified_metadata', 'reason': str(error)}
    return result



def status(directory):
    with _locked(directory) as root:
        return _inspect(root, _request(root))


def execution_plan(directory):
    result = status(directory)
    if not result['implementation_matches']:
        raise BalagError('Job renderer implementation is stale; use its pinned implementation or create a new job.')
    result['action'] = 'inspect_or_rebuild_invalid_stage' if result['invalid'] else 'execute_next_stage' if result['next_stage'] else 'none'
    result['execution'] = 'plan_only'
    return result


def publish_stage(directory, name, artifacts, *, runtime):
    """Worker API: atomically publish bytes and select one immutable generation.

    A parent change makes later receipts stale. Existing object generations remain
    untouched; corruption never becomes a cache hit. No process is launched here.
    """
    if name not in STAGES or not isinstance(artifacts, dict) or not 1 <= len(artifacts) <= 128:
        raise BalagError('Choose a known stage and a bounded artifact mapping.')
    mandatory = {'render': 'mix.wav', 'analysis': 'analysis.json', 'audition': 'listening.mp3'}[name]
    if mandatory not in artifacts or not isinstance(runtime, dict) or not runtime:
        raise BalagError('Stage needs its required artifact and explicit worker runtime identities.')
    _json(runtime)
    with _locked(directory, write=True) as root:
        request = _request(root)
        if request['implementation'] != implementation_identity():
            raise BalagError('Worker renderer does not match the job implementation.')
        previous = None
        for parent in STAGES[:STAGES.index(name)]:
            receipt = _stage(root, parent, request, previous)
            if receipt is None:
                raise BalagError('Publish the required preceding job stage first.')
            if receipt['runtime'] != runtime:
                raise BalagError('Worker runtime differs from the preceding stage; rerender or use its pinned runtime.')
            previous = receipt['receipt_id']
        stage = Path(tempfile.mkdtemp(prefix='.job-publish-', dir=root / 'objects'))
        try:
            inventory, total = {}, 0
            for filename, source in artifacts.items():
                filename = _name(filename)
                with (stage / filename).open('xb') as target:
                    inventory[filename] = _hash_file(Path(source), copy_to=target)
                    target.flush()
                    os.fsync(target.fileno())
                total += inventory[filename]['bytes']
                if total > MAX_TOTAL:
                    raise BalagError('Job stage exceeds its 512 MiB bound.')
            if name == 'render':
                _validate_wave(stage / 'mix.wav', request)
            if name == 'audition' and 'spatial' in request:
                from .job_spatial import verify_stage
                verify_stage(root, request, stage, inventory)
            generation = uuid.uuid4().hex
            _publish_new(stage, root / 'objects' / generation)
            receipt = _seal({'schema_version': 1, 'job_id': request['job_id'], 'stage': name,
                'parent_receipt_id': previous, 'runtime': runtime, 'object': generation,
                'files': inventory}, 'receipt_id')
            descriptor = os.open(root / 'stages', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                _atomic_json(descriptor, name + '.json', receipt, MAX_METADATA)
            finally:
                os.close(descriptor)
            return {'job_id': request['job_id'], 'stage': name, 'receipt_id': receipt['receipt_id'], 'files': inventory}
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def artifacts(directory):
    with _locked(directory) as root:
        request = _request(root)
        result = _inspect(root, request)
        result['artifacts'] = []
        previous = None
        for name in result['verified_stages']:
            value = _stage(root, name, request, previous)
            previous = value['receipt_id']
            result['artifacts'].extend({'stage': name, 'name': filename,
                'path': 'objects/' + value['object'] + '/' + filename, **row}
                for filename, row in value['files'].items())
        return result
