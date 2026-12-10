"""Explicit heavy-worker execution of durable audition stages.

Importing this module is cheap. Execution requires an audio-worker opt-in and
uses the same serial/memory guards as the renderer. No listener calls occur.
"""
import fcntl
import copy
import importlib.metadata
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

from . import jobs
from .authoring import _directory
from .errors import BalagError
from .project import load
from .render_journal import _atomic_json
from .runtime import audio_job, executable, limit_threads, require_memory, run_audio
from .spatial_job_worker import PauseAfterSpatialCache


class _PauseAfterCache(Exception):
    """Controlled completed-node interruption; never an arbitrary DSP state."""


def runtime_identity():
    from .backends.supercollider import SuperCollider
    return {'backend': SuperCollider().identity(),
            'ffmpeg': subprocess.check_output([executable('ffmpeg'), '-version'], text=True, timeout=10).splitlines()[0],
            'libraries': {name: importlib.metadata.version(name) for name in
                ('numpy', 'scipy', 'soundfile', 'pyloudnorm', 'matplotlib')},
            'worker_contract': 'audition-worker-v1',
            'worker_code_sha256': jobs.digest(Path(__file__).read_text())}


def _receipt_files(root, request, stage):
    previous = None
    for name in jobs.STAGES:
        value = jobs._stage(root, name, request, previous)
        if value is None:
            raise BalagError('Required worker input stage is absent.')
        previous = value['receipt_id']
        if name == stage:
            return {key: root / 'objects' / value['object'] / key for key in value['files']}
    raise BalagError('Unknown worker stage.')


def execute(directory, *, stop_after=None, stop_after_cache=None, stop_after_spatial_cache=None):
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise BalagError('job work is worker-only; use the remote audition runner. No local DSP was started.')
    if stop_after is not None and stop_after not in jobs.STAGES:
        raise BalagError('Unknown stop-after stage.')
    if stop_after_cache is not None and (type(stop_after_cache) is not int or not 1 <= stop_after_cache <= 4096):
        raise BalagError('stop-after-cache must be an integer in 1..4096.')
    if stop_after_spatial_cache is not None and (type(stop_after_spatial_cache) is not int or not 1 <= stop_after_spatial_cache <= 20):
        raise BalagError('stop-after-spatial-cache must be an integer in1..20.')
    root = _directory(directory)
    lock = os.open(root / 'execution.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    result = None
    try:
        import stat
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            raise BalagError('Invalid worker execution lock.')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BalagError('Another worker owns this job directory.') from None
        state = jobs.execution_plan(root)
        with jobs._locked(root) as locked:
            request = jobs._request(locked)
        if stop_after_spatial_cache is not None and 'spatial' not in request:
            raise BalagError('A receiver checkpoint requires a spatial job.')
        result = {'contract': 'audition-worker-v1', 'job_id': request['job_id'],
            'session_id': uuid.uuid4().hex, 'provider_task_id': os.environ.get('MODAL_TASK_ID', 'local-worker'),
            'reused': list(state['verified_stages']), 'executed': [], 'runtime': None}
        limit_threads()
        require_memory()
        from .circuit_runtime import job_binding
        with audio_job(), job_binding(root, request):
            runtime = runtime_identity()
            result['runtime'] = runtime
            for name, value in state['verified_stages'].items():
                if value['runtime'] != runtime:
                    raise BalagError('Resolved worker runtime differs from retained audio; use its pinned worker or a new job.')
            project = load(root / 'source')
            selected_project = copy.deepcopy(project)
            if request['selection']['solo']:
                selected_project.tracks = [track for track in project.tracks if track['id'] == request['selection']['solo']]
            for name in jobs.STAGES:
                if name in state['verified_stages']:
                    if stop_after == name:
                        break
                    continue
                with tempfile.TemporaryDirectory(prefix='.worker-stage-', dir=root) as temporary:
                    output = Path(temporary)
                    if name == 'render':
                        from .render import render
                        from .gain_streaming import StreamingGainProcessor
                        from .job_cache import journal
                        from .progress import observe
                        from .render_journal import _NAME
                        checkpoint = journal(root, request, runtime, os.environ.get('BALAG_SOURCE_COMMIT', '0' * 40))
                        result['raw_cache_before'] = checkpoint.snapshot()['cache']
                        def record(event, cache_path=None):
                            permitted = cache_path is not None and _NAME.fullmatch(Path(cache_path).name)
                            checkpoint.record(event, cache_path if permitted else None)
                            if permitted and event['state'] == 'complete' and stop_after_cache is not None and checkpoint.snapshot()['cache']['entries'] >= stop_after_cache:
                                raise _PauseAfterCache()
                        selection = request['selection']
                        options = {'gain_processor': StreamingGainProcessor()} if selection['gain_backend'] == 'streaming' else {}
                        with observe(record):
                            rendered = render(project, stems=selection['stems'], solo=selection['solo'],
                                bars='-'.join(map(str, selection['bars'])), output=output / 'mix.wav',
                                cache_directory=root / 'render-cache', **options)
                        result['raw_cache_after'] = checkpoint.snapshot()['cache']
                        files = {'mix.wav': Path(rendered['mix'])}
                        for category, prefix in (('stems', 'stem-'), ('bus_stems', 'bus-')):
                            files.update({prefix + key + '.wav': Path(value) for key, value in rendered.get(category, {}).items()})
                        if rendered.get('waveform_asset_archive'):
                            files['waveform-assets.tar.gz']=Path(rendered['waveform_asset_archive']['path'])
                        files.update({name:Path(path) for name,path in rendered.get('dynamics_artifacts',{}).items()})
                        receipt = {key: value for key, value in rendered.items() if key not in
                            ('mix', 'manifest', 'stems', 'bus_stems', 'processed_buses', 'dry_mix', 'pre_master_mix', 'dynamics_artifacts')}
                        if 'waveform_asset_archive' in receipt:
                            receipt['waveform_asset_archive']={**receipt['waveform_asset_archive'],
                                'path':'waveform-assets.tar.gz'}
                        (output / 'render.json').write_bytes(jobs._json({'contract': 'audition-render-v1',
                            'source_id': request['source_id'], 'renderer': receipt, 'exported_files': sorted(files),
                            'scope': 'Portable render receipt; unexported intermediate paths are omitted.'}))
                        files['render.json'] = output / 'render.json'
                    elif name == 'analysis':
                        from .analysis import analyze_file
                        inputs = _receipt_files(root, request, 'render')
                        metrics = analyze_file(inputs['mix.wav'], project=selected_project, bars=request['selection']['bars'])
                        metrics.pop('path', None)
                        (output / 'analysis.json').write_bytes(jobs._json({'job_id': request['job_id'],
                            'metrics': metrics, 'scope': 'Canonical mix numbers; no listener preference.'}))
                        files = {'analysis.json': output / 'analysis.json'}
                    else:
                        from .views import view
                        inputs = _receipt_files(root, request, 'render')
                        run_audio([executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1',
                            '-i', str(inputs['mix.wav']), '-c:a', 'libmp3lame', '-b:a', '192k',
                            '-map_metadata', '-1', str(output / 'listening.mp3')], timeout=300)
                        frame = {'mix': str(inputs['mix.wav']), 'bars': request['selection']['bars'],
                                 'stems': {}, 'project_hash': selected_project.identity}
                        for kind in (('spectrogram', 'piano-roll', 'vectorscope') if project.config['schema_version']>=14 else ('spectrogram', 'piano-roll')):
                            view(kind, frame['mix'], output / (kind + '.png'), project=selected_project, manifest=frame)
                        files = {path.name: path for path in output.iterdir()}
                        if 'spatial' in request:
                            from .spatial_job_worker import augment
                            result['spatial'] = augment(root, request, output, files, runtime,
                                stop_after_spatial_cache=stop_after_spatial_cache)
                    jobs.publish_stage(root, name, files, runtime=runtime)
                    result['executed'].append(name)
                if stop_after == name:
                    break
            result['state'] = jobs.status(root)['state']
            result['outcome'] = 'complete' if result['state'] == 'complete' else 'stopped_at_stage'
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                _atomic_json(descriptor, 'worker-result.json', result, jobs.MAX_METADATA)
            finally:
                os.close(descriptor)
            return result
    except PauseAfterSpatialCache:
        from .spatial_job_cache import inspect as inspect_cache
        result.update(state=jobs.status(root)['state'], outcome='stopped_at_spatial_checkpoint',
                      spatial=inspect_cache(root, request))
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _atomic_json(descriptor, 'worker-result.json', result, jobs.MAX_METADATA)
        finally:
            os.close(descriptor)
        return result
    except _PauseAfterCache:
        result.update(state=jobs.status(root)['state'], outcome='stopped_at_checkpoint',
                      raw_cache_after=checkpoint.snapshot()['cache'])
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _atomic_json(descriptor, 'worker-result.json', result, jobs.MAX_METADATA)
        finally:
            os.close(descriptor)
        return result
    except Exception as error:
        if result is not None:
            result.update(outcome='failed', error_type=type(error).__name__)
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                _atomic_json(descriptor, 'worker-result.json', result, jobs.MAX_METADATA)
            finally:
                os.close(descriptor)
        raise
    finally:
        os.close(lock)
