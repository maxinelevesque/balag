"""Canonical-job excerpts and comparisons; synthesis is never invoked here."""
from contextlib import ExitStack
import copy
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile

from . import jobs
from .authoring import _directory, _plain, _publish_new, _relative
from .bounded_io import read_json
from .errors import BalagError
from .music_schema import ID
from .project import digest, load
from .schemas import DRAFT, _number, _object

MAX_BYTES = 512 * 1024 * 1024
MAX_METADATA = 512 * 1024
MAX_FILES = 256


def schema():
    return {'$schema': DRAFT, '$id': 'urn:balag:audition-package:1',
        **_object({'schema_version': {'type': 'integer', 'const': 1}, 'id': ID,
            'excerpts': {'type': 'array', 'maxItems': 8, 'items': _object({'id': ID,
                'bars': {'type': 'array', 'minItems': 2, 'maxItems': 2,
                         'items': _number(1, 256, integer=True)}}, ('id', 'bars'))},
            'images': {'type': 'boolean'}, 'blind_seed': _number(0, 2**31 - 1, integer=True),
            'matched_lufs': _number(-36, -9), 'peak_ceiling_dbtp': _number(-6, 0)},
            ('schema_version', 'id', 'excerpts'))}


def _validate(spec):
    from jsonschema import Draft202012Validator
    _plain(spec)
    error = next(Draft202012Validator(schema()).iter_errors(spec), None)
    if error:
        raise BalagError('Audition package: ' + error.message[:500])
    ids = [row['id'] for row in spec['excerpts']]
    if len(set(ids)) != len(ids) or 'full' in ids:
        raise BalagError('Excerpt IDs must be unique; full is reserved for the complete audition.')
    if 'peak_ceiling_dbtp' in spec and 'matched_lufs' not in spec:
        raise BalagError('A matched-copy peak ceiling requires matched_lufs.')


def _input(root):
    request = jobs._request(root)
    state = jobs._inspect(root, request)
    if 'render' not in state['verified_stages']:
        raise BalagError('Packaging requires a verified canonical render stage.')
    rendered = jobs._stage(root, 'render', request, None)
    project = load(root / 'source')
    binding = {'job_id': request['job_id'], 'source_id': request['source_id'],
        'render_receipt_id': rendered['receipt_id'], 'mix_sha256': rendered['files']['mix.wav']['sha256'],
        'selection': request['selection'], 'geometry': request['geometry'],
        'render_runtime': rendered['runtime']}
    return project, binding, root / 'objects' / rendered['object'] / 'mix.wav'


def _plan(inputs, spec):
    _validate(spec)
    bindings = {role: row[1] for role, row in inputs.items()}
    labels = {'before': 'before', 'after': 'after'}
    if 'blind_seed' in spec:
        order = int(digest([spec['blind_seed'], spec['id'], bindings])[-1], 16) % 2
        labels = dict(zip(('before', 'after'), ('A', 'B') if order == 0 else ('B', 'A')))
    windows = []
    total = 0
    for excerpt in [{'id': 'full'}, *spec['excerpts']]:
        row = {'id': excerpt['id'], 'roles': {}}
        for role, (project, binding, _) in inputs.items():
            available = binding['selection']['bars']
            a, b = excerpt.get('bars', available)
            if not available[0] <= a <= b <= available[1]:
                raise BalagError('Excerpt bars exceed a canonical audition selection.')
            origin = project.frame_at_bar(available[0])
            first, last = project.frame_bounds(a, b)
            frames = [first - origin, last - origin]
            if frames[0] < 0 or frames[1] > binding['geometry']['frames']:
                raise BalagError('Excerpt geometry exceeds its verified canonical file.')
            row['roles'][role] = {'label': labels[role], 'bars': [a, b], 'file_frames': frames,
                'frames': frames[1] - frames[0], 'sample_rate': binding['geometry']['sample_rate']}
            total += (frames[1] - frames[0]) * 8 + 256
        windows.append(row)
    # Reserve room for bounded metadata/images; matched copies double PCM space.
    if total * (2 if 'matched_lufs' in spec else 1) + 16 * 1024 * 1024 > MAX_BYTES:
        raise BalagError('Planned audio exceeds512MiB; request shorter canonical auditions or fewer excerpts.')
    return {'contract': 'audition-package-plan-v1', 'spec_id': digest(spec), 'id': spec['id'],
        'inputs': bindings, 'labels': labels, 'windows': windows,
        'estimated_pcm_bytes': total, 'new_synthesis_required': False,
        'scope': 'Slices of verified full-context canonical audio; labels do not establish a blind milestone.'}


def _bounded(value, maximum):
    if type(maximum) is not int or not 1024 <= maximum <= 131072:
        raise BalagError('Package max-bytes must be1024..131072.')
    if len((json.dumps(value, separators=(',', ':'), ensure_ascii=False) + '\n').encode()) > maximum:
        raise BalagError('Package framing exceeds max-bytes; use a larger budget.')
    return value


def plan(before, after, spec, *, max_bytes=12000):
    with ExitStack() as stack:
        roots = {role: stack.enter_context(jobs._locked(path)) for role, path in (('before', before), ('after', after))}
        return _bounded(_plan({role: _input(root) for role, root in roots.items()}, spec), max_bytes)


def matching_gains(metrics, target, ceiling=-1):
    """Independent constant gains with one common trim; no limiting/compression."""
    if set(metrics) != {'before', 'after'}:
        raise BalagError('Matched comparison requires before and after measurements.')
    if not -36 <= target <= -9 or not -6 <= ceiling <= 0:
        raise BalagError('Invalid matched loudness or peak ceiling.')
    keys = ('integrated_lufs', 'true_peak_dbtp')
    if any(type(row.get(key)) not in (int, float) or not math.isfinite(row[key]) for row in metrics.values() for key in keys):
        return {'status': 'unavailable', 'reason': 'Silence, short audio or unavailable finite level measurements.'}
    gains = {role: target - row['integrated_lufs'] for role, row in metrics.items()}
    # Metered true peak may be rounded; retain an explicit0.1dB guard margin.
    trim = min(0, *(ceiling - 0.1 - metrics[role]['true_peak_dbtp'] - gain for role, gain in gains.items()))
    return {'status': 'ready', 'target_lufs': target, 'peak_ceiling_dbtp': ceiling,
        'meter_margin_db': 0.1, 'shared_trim_db': trim,
        'gains_db': {role: value + trim for role, value in gains.items()},
        'scope': 'Constant scalar gain derivatives; canonical dynamics remain untouched.'}


def _matched_copy(source, output, gain, target, ceiling):
    """Refine one constant gain against measured BS.1770 absolute gating."""
    from .analysis import analyze_file
    from .runtime import executable, run_audio
    history = []
    for _ in range(6):
        run_audio([executable('ffmpeg'),'-v','error','-nostdin','-y','-threads','1',
            '-filter_threads','1','-i',str(source),'-map_metadata','-1',
            '-af',f'volume={10 ** (gain / 20):.17g}','-c:a','pcm_f32le',str(output)])
        measured = analyze_file(output)
        measured.pop('path',None)
        lufs,peak = measured.get('integrated_lufs'),measured.get('true_peak_dbtp')
        history.append({'gain_db':gain,'measured_lufs':lufs,'true_peak_dbtp':peak})
        if (type(lufs) not in (int,float) or type(peak) not in (int,float)
                or not math.isfinite(lufs) or not math.isfinite(peak) or peak > ceiling+0.05):
            break
        if abs(lufs-target) <= 0.05:
            return gain,measured,history
        # The absolute gate can admit new blocks after amplification. Re-encode
        # from the original, never cascade lossy or scalar copies.
        gain += target-lufs
    raise BalagError('Matched derivative could not meet measured loudness/peak targets: '+
                     json.dumps({'effective_target_lufs':target,'peak_ceiling_dbtp':ceiling,
                                 'measurements':history},allow_nan=False))


def _pcm_span(path):
    """Locate float PCM after job-style geometry validation; no numerical imports."""
    with path.open('rb') as stream:
        header = stream.read(12)
        if header[:4] != b'RIFF' or header[8:] != b'WAVE':
            raise BalagError('Expected a RIFF/WAVE canonical derivative.')
        for _ in range(128):
            raw = stream.read(8)
            if len(raw) != 8:
                break
            name, size = struct.unpack('<4sI', raw)
            if name == b'data' and stream.tell() + size <= path.stat().st_size:
                return stream.tell(), size
            stream.seek(size + (size & 1), 1)
    raise BalagError('Canonical derivative has no bounded PCM data chunk.')


def _exact_slice(source, target, first, last, rate):
    # Publication is contingent on bytes/geometry, not just an ffmpeg exit code.
    with target.open('rb') as stream:
        jobs._wave_header(stream.fileno(), target.stat().st_size, 'mix.wav', rate, last - first)
    offset, length = _pcm_span(source)
    other, size = _pcm_span(target)
    if not 0 <= first * 8 <= last * 8 <= length or size != (last - first) * 8:
        raise BalagError('Derived excerpt geometry does not match the canonical frame selection.')
    digest_bytes = hashlib.sha256()
    with source.open('rb') as left, target.open('rb') as right:
        left.seek(offset + first * 8)
        right.seek(other)
        remaining = size
        while remaining:
            count = min(remaining, 1024 * 1024)
            a, b = left.read(count), right.read(count)
            if len(a) != count or a != b:
                raise BalagError('Derived excerpt PCM differs from its canonical full-context slice.')
            digest_bytes.update(b)
            remaining -= count
    return digest_bytes.hexdigest()


def _runtime():
    from .runtime import executable
    root = Path(__file__).parent
    return {'contract': 'canonical-derivatives-v1', 'implementation': digest(Path(__file__).read_text()),
        'helpers': {name: digest((root / name).read_text()) for name in
            ('analysis.py', 'views.py', 'project.py', 'source15.py', 'musical_time.py', 'comparison.py', 'runtime.py')},
        'libraries': {name: importlib.metadata.version(name) for name in ('numpy', 'scipy', 'soundfile', 'pyloudnorm', 'matplotlib')},
        'ffmpeg': subprocess.check_output([executable('ffmpeg'), '-version'], text=True, timeout=10).splitlines()[0]}


def package(before, after, spec, output):
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise BalagError('Package derivation is worker-only; package-plan/inspect perform no audio work.')
    from .runtime import audio_job, executable, limit_threads, require_memory, run_audio
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    with ExitStack() as stack:
        roots = {role: stack.enter_context(jobs._locked(path)) for role, path in (('before', before), ('after', after))}
        if any(output == root or output.is_relative_to(root) for root in roots.values()):
            raise BalagError('Package output must be outside the immutable source jobs.')
        inputs = {role: _input(root) for role, root in roots.items()}
        planned = _plan(inputs, spec)
        limit_threads()
        require_memory()
        stack.enter_context(audio_job())
        runtime = _runtime()
        if output.exists() or output.is_symlink():
            inspected = inspect(output, max_bytes=131072)
            record = read_json(output / 'package.json', MAX_METADATA)
            if record['plan'] != planned or record['runtime'] != runtime:
                raise BalagError('Package path belongs to different source/spec/runtime; choose a new output.')
            return inspected | {'cached': True}
        from .analysis import analyze_file
        from .comparison import metric_delta
        from .views import view
        stage = Path(tempfile.mkdtemp(prefix='.balag-package-', dir=output.parent))
        try:
            public = {'contract': 'audition-public-package-v1', 'id': spec['id'],
                      'labels': sorted(planned['labels'].values()), 'windows': [],
                      'scope': 'Audio derivatives and measured numbers/images; no preference or hearing claim.'}
            private_windows = []
            for window in planned['windows']:
                displayed = {'id': window['id'], 'clips': {}}
                metrics, native, receipts = {}, {}, {}
                for role, details in window['roles'].items():
                    label = details['label']
                    folder = stage / 'public' / label / window['id']
                    folder.mkdir(parents=True)
                    path = folder / 'native.wav'
                    first, last = details['file_frames']
                    run_audio([executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1',
                        '-filter_threads', '1', '-i', str(inputs[role][2]), '-map_metadata', '-1',
                        '-af', f'atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS',
                        '-c:a', 'pcm_f32le', str(path)])
                    pcm = _exact_slice(inputs[role][2], path, first, last, details['sample_rate'])
                    native[role] = path
                    metrics[role] = analyze_file(path)
                    metrics[role].pop('path', None)
                    clip = {'audio': path.relative_to(stage / 'public').as_posix(), 'bars': details['bars'],
                        'frames': details['frames'], 'sample_rate': details['sample_rate'], 'metrics': metrics[role], 'images': {}}
                    if spec.get('images', True):
                        selected = copy.deepcopy(inputs[role][0])
                        if inputs[role][1]['selection']['solo']:
                            selected.tracks = [t for t in selected.tracks if t['id'] == inputs[role][1]['selection']['solo']]
                        for kind in ('spectrogram', 'piano-roll'):
                            image = folder / (kind + '.png')
                            view(kind, path, image, project=selected,
                                 manifest={'bars': details['bars'], 'project_hash': selected.identity})
                            clip['images'][kind] = image.relative_to(stage / 'public').as_posix()
                    displayed['clips'][label] = clip
                    receipts[role] = {'canonical_binding': inputs[role][1], 'file_frames': [first, last],
                        'native_path': path.relative_to(stage).as_posix(), 'native_pcm_sha256': pcm}
                comparison = {'id': window['id'], 'delta_after_minus_before': metric_delta(metrics['before'], metrics['after']),
                              'native_receipts': receipts}
                if 'matched_lufs' in spec:
                    matching = matching_gains(metrics, spec['matched_lufs'], spec.get('peak_ceiling_dbtp', -1))
                    comparison['matching'] = matching
                    displayed['matching'] = {k: matching[k] for k in ('status', 'reason', 'target_lufs') if k in matching}
                    if matching['status'] == 'ready':
                        matching['effective_target_lufs'] = matching['target_lufs']+matching['shared_trim_db']
                        matching['initial_gains_db'] = dict(matching['gains_db'])
                    for role, gain in list(matching.get('gains_db', {}).items()):
                        path = native[role].with_name('matched.wav')
                        gain,measured,history = _matched_copy(native[role],path,gain,
                            matching['effective_target_lufs'],matching['peak_ceiling_dbtp'])
                        matching['gains_db'][role] = gain
                        matching.setdefault('gain_refinement',{})[role] = history
                        displayed['clips'][planned['labels'][role]]['matched'] = {
                            'audio': path.relative_to(stage / 'public').as_posix(), 'metrics': measured}
                        matching.setdefault('derivatives', {})[role] = {'path': path.relative_to(stage).as_posix(),
                            'gain_db': gain, 'metrics': measured}
                public['windows'].append(displayed)
                private_windows.append(comparison)
            # Revalidate originals before publishing; source jobs are never edited.
            if {role: _input(root)[1] for role, root in roots.items()} != planned['inputs']:
                raise BalagError('Canonical evidence changed during derivation; retain original jobs and retry.')
            (stage / 'public/index.json').write_bytes(jobs._json(public))
            inventory, total = {}, 0
            for path in sorted(stage.rglob('*')):
                if not path.is_file():
                    continue
                row = jobs._hash_file(path)
                inventory[path.relative_to(stage).as_posix()] = row
                total += row['bytes']
                if total > MAX_BYTES or len(inventory) > MAX_FILES:
                    raise BalagError('Audition package exceeds512MiB/256files; request fewer excerpts/images.')
            record = {'contract': 'audition-package-v1', 'spec': copy.deepcopy(spec), 'plan': planned,
                'runtime': runtime, 'windows': private_windows, 'files': inventory,
                'scope': 'Canonical-derived PCM, separate optional gain derivatives; share only public/ for anonymous labels.'}
            record['package_id'] = digest(record)
            encoded = jobs._json(record)
            if total + len(encoded) > MAX_BYTES:
                raise BalagError('Complete package and receipt exceed512MiB.')
            (stage / 'package.json').write_bytes(encoded)
            _publish_new(stage, output)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    return inspect(output, max_bytes=131072) | {'cached': False}


def inspect(directory, *, max_bytes=12000, public_only=False):
    root = _directory(directory)
    record = read_json(root / 'package.json', MAX_METADATA)
    required = {'contract', 'spec', 'plan', 'runtime', 'windows', 'files', 'scope', 'package_id'}
    if (set(record) != required or record['contract'] != 'audition-package-v1'
            or record['package_id'] != digest({k: v for k, v in record.items() if k != 'package_id'})):
        raise BalagError('Corrupt or unknown audition package.')
    _validate(record['spec'])
    total = 0
    if not isinstance(record['files'], dict) or not 1 <= len(record['files']) <= MAX_FILES:
        raise BalagError('Invalid package inventory size.')
    if 'public/index.json' not in record['files']:
        raise BalagError('Package lacks its public index binding.')
    observed = set()
    for count, path in enumerate(root.rglob('*'), 1):
        if count > MAX_FILES * 4:
            raise BalagError('Unexpected package tree expansion.')
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError('Package artifacts must be regular unlinked files.')
        observed.add(path.relative_to(root).as_posix())
    if observed != set(record['files']) | {'package.json'}:
        raise BalagError('Package contains missing or unknown artifacts.')
    for name, expected in record['files'].items():
        _relative(name)
        if not name.startswith('public/'):
            raise BalagError('Only explicitly published artifacts belong in package inventory.')
        _directory((root / name).parent)
        if jobs._hash_file(root / name) != expected:
            raise BalagError('Package artifact differs from its recorded bytes.')
        total += expected['bytes']
    if total > MAX_BYTES:
        raise BalagError('Package inventory exceeds512MiB.')
    public = read_json(root / 'public/index.json', MAX_METADATA)
    if (hashlib.sha256(jobs._json(public)).hexdigest() != record['files']['public/index.json']['sha256']
            or public.get('contract') != 'audition-public-package-v1' or public.get('id') != record['spec']['id']):
        raise BalagError('Public index differs from its sealed package binding.')
    if public_only:
        result = public
    else:
        result = {'contract': 'audition-package-inspection-v1', 'package_id': record['package_id'],
            'id': record['spec']['id'], 'inputs': record['plan']['inputs'], 'labels': record['plan']['labels'],
            'windows': [{'id': row['id'], 'delta_after_minus_before': row['delta_after_minus_before'],
                         'matching_status': row.get('matching', {}).get('status', 'not_requested')} for row in record['windows']],
            'files': len(record['files']), 'bytes': total, 'synthesis_executed': False, 'scope': record['scope']}
    return _bounded(result, max_bytes)
