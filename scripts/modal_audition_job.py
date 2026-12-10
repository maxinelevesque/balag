"""Targeted audition worker and cross-container checkpoint recovery; no new storage."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

import modal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))
from scripts.expanded_transport import (committed_source, extract_source, inspect_pack,  # noqa: E402
                                       pack_output, receive_pack, stream_pack, validate_commit)  # noqa: E402
from scripts.modal_music_pack import image, _run_stage  # noqa: E402
from scripts.modal_circuit_probe import worker as circuit_image  # noqa: E402

app = modal.App('balag-audition-job')
worker_image = image.add_local_python_source('scripts.expanded_transport', 'scripts.modal_music_pack',
    'scripts.modal_circuit_probe')
native_worker_image = circuit_image.add_local_python_source('scripts.modal_music_pack', 'scripts.synthesis_limits',
    'scripts.modal_circuit_probe')


def _execute(archive, commit, checkpoint, sha256, job_id, stop_after, stop_after_cache=0, retain_raw=False, source21_preview=False, source22_preview=False, source23_preview=False, stop_after_spatial_cache=0):
    validate_commit(commit)
    if type(source21_preview) is not bool or type(source22_preview) is not bool or type(source23_preview) is not bool:
        raise ValueError("Preview control must be boolean")
    if not isinstance(checkpoint, bytes) or len(checkpoint) > 512 * 1024 * 1024:
        raise ValueError('Checkpoint input exceeds its transport bound')
    if hashlib.sha256(checkpoint).hexdigest() != sha256:
        raise ValueError('Input checkpoint SHA does not match dispatch')
    with tempfile.TemporaryDirectory(prefix='balag-audition-worker-') as directory:
        root = Path(directory)
        extract_source(archive, root, expected_commit=commit)
        path = root / 'incoming.tar.gz'
        path.write_bytes(checkpoint)
        del checkpoint
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR') if key in os.environ}
        env.update({'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MPLBACKEND': 'Agg',
                    'MKL_NUM_THREADS': '1', 'NUMEXPR_NUM_THREADS': '1', 'UV_CONCURRENT_DOWNLOADS': '1',
                    'UV_CONCURRENT_BUILDS': '1', 'BALAG_AUDIO_WORKER': '1',
                    'BALAG_SOURCE_COMMIT': commit,
                    'MODAL_TASK_ID': os.environ.get('MODAL_TASK_ID', 'missing')})
        if source21_preview:
            env['BALAG_SOURCE21_PREVIEW']='1'
        if source22_preview:
            env['BALAG_SOURCE22_PREVIEW']='1'
        if source23_preview:
            env['BALAG_SOURCE23_PREVIEW']='1'
        _run_stage(['uv', 'sync', '--locked'], root, env, 'dependency-sync', 240)
        command = ['nice', '-n', '10', 'uv', 'run', 'python', '-m', 'balag.cli']
        _run_stage([*command, 'job', 'import', 'incoming.tar.gz', '--output', 'job',
                    '--job-id', job_id, '--sha256', sha256, '--json'], root, env, 'job-import', 120)
        try:
            # The ordinary CLI keeps JSON-only stdout. This worker opts into
            # validated path-free checkpoint events for its existing controller.
            progress_cli = ('import json\nfrom balag.cli import main\nfrom balag.progress import observe\n'
                            'with observe(lambda event, path: print("BALAG_PROGRESS="+json.dumps(event),flush=True)):\n'
                            '    raise SystemExit(main())\n')
            _run_stage(['nice', '-n', '10', 'uv', 'run', 'python', '-u', '-c', progress_cli, 'job', 'work', 'job', '--json',
                        *(['--stop-after', stop_after] if stop_after else []),
                        *(['--stop-after-cache', str(stop_after_cache)] if stop_after_cache else []),
                        *(['--stop-after-spatial-cache', str(stop_after_spatial_cache)] if stop_after_spatial_cache else [])],
                       root, env, 'job-work', 1200)
        except Exception as error:
            # Preserve completed receipts after an ordinary worker-stage failure.
            # Input/source/implementation verification errors are never turned into success.
            print(json.dumps({'worker_stage_failed': type(error).__name__}), flush=True)
        output = root / 'transfer'
        output.mkdir()
        _run_stage([*command, 'job', 'export', 'job', '--output', 'transfer/checkpoint.tar.gz', *(['--retain-raw'] if retain_raw else []), '--json'],
                   root, env, 'job-export', 120)
        receipt = pack_output(output, root / 'return.tar.gz', commit)
        yield from stream_pack(root / 'return.tar.gz', receipt)


@app.function(image=worker_image, memory=3072, cpu=2, timeout=1800, max_containers=1)
def render_boundary(archive: bytes, commit: str, checkpoint: bytes, sha256: str, job_id: str, stop_after: str, stop_after_cache: int = 0, retain_raw: bool = False, source21_preview: bool = False, source22_preview: bool = False, source23_preview: bool = False, stop_after_spatial_cache: int = 0):
    stream = _execute(archive, commit, checkpoint, sha256, job_id, stop_after, stop_after_cache, retain_raw, source21_preview, source22_preview, source23_preview, stop_after_spatial_cache)
    checkpoint = None
    yield from stream


@app.function(image=worker_image, memory=3072, cpu=2, timeout=1800, max_containers=1)
def resume_boundary(archive: bytes, commit: str, checkpoint: bytes, sha256: str, job_id: str, retain_raw: bool = False, source21_preview: bool = False, source22_preview: bool = False, source23_preview: bool = False):
    stream = _execute(archive, commit, checkpoint, sha256, job_id, '', retain_raw=retain_raw, source21_preview=source21_preview, source22_preview=source22_preview, source23_preview=source23_preview)
    checkpoint = None
    yield from stream


@app.function(image=native_worker_image, memory=3072, cpu=2, timeout=1800, max_containers=1)
def native_render_boundary(archive: bytes, commit: str, checkpoint: bytes, sha256: str, job_id: str, stop_after: str, stop_after_cache: int = 0, retain_raw: bool = False, source21_preview: bool = False, source22_preview: bool = False, source23_preview: bool = False, stop_after_spatial_cache: int = 0):
    stream = _execute(archive, commit, checkpoint, sha256, job_id, stop_after, stop_after_cache, retain_raw, source21_preview, source22_preview, source23_preview, stop_after_spatial_cache)
    checkpoint = None
    yield from stream


@app.function(image=native_worker_image, memory=3072, cpu=2, timeout=1800, max_containers=1)
def native_resume_boundary(archive: bytes, commit: str, checkpoint: bytes, sha256: str, job_id: str, retain_raw: bool = False, source21_preview: bool = False, source22_preview: bool = False, source23_preview: bool = False):
    stream = _execute(archive, commit, checkpoint, sha256, job_id, '', retain_raw=retain_raw, source21_preview=source21_preview, source22_preview=source22_preview, source23_preview=source23_preview)
    checkpoint = None
    yield from stream


def _receive(items, outer, inner, commit):
    receipt = receive_pack(items, outer, commit)
    if inspect_pack(outer) != 1:
        raise ValueError('Expected one job checkpoint in the transfer wrapper')
    with tarfile.open(outer, mode='r|gz') as archive:
        for member in archive:
            if member.name != 'expanded-demo/checkpoint.tar.gz':
                raise ValueError('Unexpected checkpoint transfer member')
            with archive.extractfile(member) as source, inner.open('xb') as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
    return receipt


@app.local_entrypoint()
def main(project: str = 'examples/production-controls-study', job: str = '.balag-cache/audition-job',
         bars: str = '1-2', solo: str = '', stems: bool = False, stop_after: str = '',
         native_bundle: str = '',
         stop_after_cache: int = 0, retain_raw: bool = False,
         stop_after_spatial_cache: int = 0,
         verify_recovery: bool = False, verify_raw_recovery: bool = False,
         output: str = '.balag-cache/audition-job.tar.gz'):
    # Controller imports stay stdlib-only; no audio library is loaded on the light runner.
    from balag import jobs
    from balag.bounded_io import read_json
    from balag.job_transport import export_job, adopt_checkpoint
    from balag.job_cache import dispatch_identity
    from balag.spatial_job_cache import dispatch_identity as spatial_dispatch_identity
    if verify_raw_recovery:
        verify_recovery = True
    if stop_after_cache and (not 1 <= stop_after_cache <= 4096 or verify_recovery or stop_after):
        raise ValueError('Use one explicit completed-node or stage/recovery control')
    if (type(stop_after_spatial_cache) is not int or not 0 <= stop_after_spatial_cache <= 20
            or stop_after_spatial_cache and (verify_recovery or stop_after or stop_after_cache)):
        raise ValueError('Use one explicit completed-receiver-checkpoint control in1..20')
    archive, commit = committed_source(inputs=())
    dirty = subprocess.run(['git', 'diff', '--quiet', 'HEAD', '--', 'src/balag', 'scripts', 'uv.lock', 'pyproject.toml'], cwd=ROOT)
    if dirty.returncode:
        raise ValueError('Commit implementation changes before dispatch; patch source snapshots may remain independent.')
    directory = Path(job).absolute()
    directory.parent.mkdir(parents=True, exist_ok=True)
    if not directory.exists():
        jobs.create_job(project, directory, bars=bars, solo=solo or None, stems=stems,
            native_bundle=native_bundle or None)
    state = jobs.execution_plan(directory)
    with jobs._locked(directory) as root:
        request = jobs._request(root)
        native = request.get('native_dependency') is not None or 'spatial' in request
        if stop_after_spatial_cache and 'spatial' not in request:
            raise ValueError('A receiver checkpoint requires a spatial job')
        if 'spatial' in request and state['state'] != 'complete':
            from balag.job_spatial import implementation
            if request['spatial']['implementation'] != implementation():
                raise ValueError('Spatial receiver implementation is stale; use its pinned implementation or a new job')
    start_worker, resume_worker = ((native_render_boundary, native_resume_boundary) if native
        else (render_boundary, resume_boundary))
    if stop_after and stop_after not in jobs.STAGES:
        raise ValueError('Unknown stop-after boundary')
    if verify_recovery and state['verified_stages']:
        raise ValueError('Recovery control requires a new job with no completed stage')
    Path(output).absolute().parent.mkdir(parents=True, exist_ok=True)
    source21_preview=os.environ.get("BALAG_SOURCE21_PREVIEW")=="1"
    source22_preview=os.environ.get("BALAG_SOURCE22_PREVIEW")=="1"
    source23_preview=os.environ.get("BALAG_SOURCE23_PREVIEW")=="1"
    reports = []
    rounds = 2 if verify_recovery else 1
    for index in range(rounds):
        state = jobs.status(directory)
        if state['state'] == 'complete':
            break
        dispatched = {name: value['receipt_id'] for name, value in state['verified_stages'].items()}
        dispatched_cache = dispatch_identity(directory)
        dispatched_spatial_cache = spatial_dispatch_identity(directory)
        with tempfile.TemporaryDirectory(prefix='.audition-controller-', dir=directory.parent) as folder:
            work = Path(folder)
            packed = work / 'input.tar.gz'
            incoming = export_job(directory, packed, retain_raw=retain_raw)
            checkpoint = packed.read_bytes()
            if index == 0:
                stream = start_worker.remote_gen(archive, commit, checkpoint, incoming['sha256'],
                    state['job_id'], 'render' if verify_recovery and not verify_raw_recovery else stop_after,
                    1 if verify_raw_recovery else stop_after_cache, retain_raw, source21_preview, source22_preview, source23_preview,
                    stop_after_spatial_cache)
            else:
                stream = resume_worker.remote_gen(archive, commit, checkpoint, incoming['sha256'], state['job_id'], retain_raw, source21_preview, source22_preview, source23_preview)
            inner = work / 'checkpoint.tar.gz'
            _receive(stream, work / 'outer.tar.gz', inner, commit)
            with inner.open('rb') as source:
                sha = hashlib.file_digest(source, 'sha256').hexdigest()
            # Retain transport-authenticated bytes BEFORE adoption can move
            # objects or fail. Restore still performs full canonical validation.
            returned = Path(output + '.returned-' + str(index + 1) + '.tar.gz')
            with returned.open('xb') as target:
                retained = jobs._hash_file(inner, copy_to=target, maximum=jobs.MAX_TOTAL)
            if retained['sha256'] != sha:
                raise RuntimeError('Returned checkpoint changed before retention')
            Path(str(returned) + '.json').write_text(json.dumps({
                'contract': 'production-worker-return-v1', 'source_commit': commit,
                'job_id': state['job_id'], 'archive': {'file': returned.name, **retained},
                'dispatched_receipts': dispatched,
                'validation': 'Transport SHA256 only; adoption/restore verifies the canonical job and cache.'},
                indent=2, allow_nan=False) + '\n')
            result = adopt_checkpoint(directory, inner, expected_sha256=sha, dispatched_receipts=dispatched,
                                      dispatched_cache=dispatched_cache, dispatched_spatial_cache=dispatched_spatial_cache)
            report = read_json(directory / 'worker-result.json', jobs.MAX_METADATA)
            reports.append(report)
            # Retain an externally inspectable boundary before the next cloud call.
            boundary = output + '.boundary-' + str(index + 1) + '.tar.gz'
            export_job(directory, boundary, retain_raw=retain_raw)
            Path(boundary + '.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
            if report['outcome'] == 'failed':
                raise RuntimeError('Worker failed; verified checkpoint retained: ' + report['error_type'])
            if verify_recovery and index == 0:
                if verify_raw_recovery:
                    if report['outcome'] != 'stopped_at_checkpoint' or report['executed'] or report['raw_cache_after']['entries'] < 1:
                        raise RuntimeError('The first recovery boundary did not retain completed raw audio')
                elif report['executed'] != ['render'] or result['state'] != 'partial':
                    raise RuntimeError('The first recovery boundary did not retain exactly one render stage')
    if verify_recovery:
        if (len(reports) != 2 or reports[1]['reused'] != ([] if verify_raw_recovery else ['render'])
                or reports[1]['executed'] != (['render', 'analysis', 'audition'] if verify_raw_recovery else ['analysis', 'audition'])
                or reports[0]['provider_task_id'] == reports[1]['provider_task_id']
                or any(report['provider_task_id'] in ('missing', 'local-worker', '') for report in reports)
                or jobs.status(directory)['state'] != 'complete'):
            raise RuntimeError('Cross-container recovery control did not satisfy its declared gate')
        if verify_raw_recovery and (reports[1]['raw_cache_before']['entries'] < 1 or reports[1]['raw_cache_after']['hits'] < 1):
            raise RuntimeError('Raw recovery did not verify and reuse retained audio')
    Path(output).absolute().parent.mkdir(parents=True, exist_ok=True)
    receipt = export_job(directory, output, retain_raw=retain_raw)
    report = {'contract': 'targeted-audition-job-v1', 'source_commit': commit,
        'job_id': receipt['job_id'], 'state': jobs.status(directory)['state'],
        'checkpoint': receipt, 'worker_reports': reports, 'cross_container_control': verify_recovery,
        'raw_cache_control': verify_raw_recovery,
        'scope': 'Explicit completed-audio-node interruption, checkpoint transfer and fresh-container continuation; not injected provider process death.',
        'listener_requests': 0, 'new_persistent_storage_resources': 0}
    if native:
        report['native_worker_profile'] = 'registered-circuit-sdk-runtime-v1'
    Path(output + '.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    print('AUDITION_JOB_VERIFICATION=' + json.dumps(report, allow_nan=False, sort_keys=True), flush=True)
