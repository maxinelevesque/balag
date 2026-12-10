"""Owned instruments derived from authenticated isolated canonical capture jobs.

Planning/inspection are stdlib/source-only. Derivation is an explicit worker
operation, never a synthesizer invocation or an implicit normalization pass.
"""
import copy
import hashlib
import math
import os
from pathlib import Path
import shutil
import struct
import tempfile

from . import jobs
from .audition_package import _bounded, _input, _pcm_span
from .authoring import _directory, _dump_toml, _publish_new, _write_files
from .bounded_io import read_json
from .errors import BalagError
from .project import digest, load
from .sampler_capture import plan as capture_plan

CONTRACT = 'owned-sample-bank-v1'


def _plan(root, spec):
    project, binding, canonical = _input(root)
    if binding['selection']['bars'] != [1, project.config['bars']] or binding['selection']['solo'] is not None:
        raise BalagError('Owned banks require the complete canonical capture job, without solo/cropping.')
    files, capture = capture_plan(project, spec, capture_track='capture')
    request = jobs._request(root)
    if capture['renderer_source_files_sha256'] != request['source_files_sha256']:
        raise BalagError('Canonical source is not the exact declared isolated capture matrix.')
    # _input verifies published bytes; its geometry is checked again before PCM
    # interpretation. Canonical jobs use stereo float32, not arbitrary WAVs.
    with canonical.open('rb') as stream:
        jobs._wave_header(stream.fileno(), canonical.stat().st_size, 'mix.wav',
                          spec['sample_rate'], binding['geometry']['frames'])
    result = {'contract': 'owned-sample-bank-plan-v1', 'spec': copy.deepcopy(spec),
        'input': binding, 'capture_source_id': project.identity, 'cells': capture['cells'],
        'edge_fade_frames': round(spec['fade_seconds'] * spec['sample_rate']),
        'assets': len(capture['cells']) * (2 if spec['release_seconds'] else 1),
        'new_synthesis_required': False,
        'scope': 'Owned isolated source rendered by an authenticated canonical job; explicit frame slices and edge fades, no normalization or acoustic-realism claim.'}
    from .sampler16 import MAX_DECODED
    result['decoded_bytes_bound'] = sum((c['body_file_frames'][1] - c['body_file_frames'][0]
        + c['release_file_frames'][1] - c['release_file_frames'][0]) * 8 for c in capture['cells'])
    if result['decoded_bytes_bound'] > MAX_DECODED:
        raise BalagError('Planned owned bank exceeds the128MiB stereo pool bound; reduce cells/gates/rate.')
    result['plan_id'] = digest(result)
    return result, files, canonical


def plan(job, spec, *, max_bytes=12000):
    with jobs._locked(job) as root:
        return _bounded(_plan(root, spec)[0], max_bytes)


def _slice(source, target, first, last, rate, fade):
    """Bounded stereo float32 copy with exact declared linear edge fades."""
    offset, length = _pcm_span(source)
    count = last - first
    if count < 2 or first < 0 or last * 8 > length or fade * 2 >= count:
        raise BalagError('Owned bank slice/fade exceeds canonical geometry.')
    size = count * 8
    original, processed = hashlib.sha256(), hashlib.sha256()
    peak = 0.0
    with source.open('rb') as left, target.open('xb') as right:
        right.write(struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', 36 + size, b'WAVE',
            b'fmt ', 16, 3, 2, rate, rate * 8, 8, 32, b'data', size))
        left.seek(offset + first * 8)
        for begin in range(0, count, 4096):
            frames = min(4096, count - begin)
            raw = left.read(frames * 8)
            if len(raw) != frames * 8:
                raise BalagError('Canonical PCM changed while deriving the owned bank.')
            original.update(raw)
            output = bytearray(raw)
            for index, (a, b) in enumerate(struct.iter_unpack('<ff', raw)):
                if not math.isfinite(a) or not math.isfinite(b):
                    raise BalagError('Canonical bank input contains nonfinite PCM.')
                frame = begin + index
                gain = min(1, frame / fade, (count - 1 - frame) / fade) if fade else 1
                if gain != 1:
                    struct.pack_into('<ff', output, index * 8, a * gain, b * gain)
                peak = max(peak, abs(a * gain), abs(b * gain))
            right.write(output)
            processed.update(output)
    return {'canonical_file_frames': [first, last], 'frames': count,
        'canonical_pcm_sha256': original.hexdigest(), 'processed_pcm_sha256': processed.hexdigest(),
        'processing': {'kind': 'linear-edge-fades-v1', 'fade_frames': fade,
            'formula': 'min(1, i/fade, (frames-1-i)/fade); fade=0 is exact identity',
            'normalization': False}, 'peak_linear': peak}


def _runtime():
    return {'contract': CONTRACT, 'files_sha256': {name: hashlib.sha256(
        (Path(__file__).parent / name).read_bytes()).hexdigest() for name in
        ('sample_bank.py', 'sampler_capture.py', 'audition_package.py', 'assets.py', 'jobs.py')}}


def inspect(directory, *, max_bytes=12000):
    from . import assets
    from .sampler16 import bind_assets
    root = _directory(directory)
    record = read_json(root / 'sample-bank.json', jobs.MAX_METADATA)
    jobs._unseal(record, 'bank_id')
    if record.get('contract') != CONTRACT or not isinstance(record.get('files'), dict):
        raise BalagError('Unknown owned bank receipt.')
    for name, expected in record['files'].items():
        from .authoring import _relative
        _relative(name)
        _directory((root / name).parent)
        if jobs._hash_file(root / name) != expected:
            raise BalagError('Owned bank file differs from its authenticated receipt: ' + name)
    project = load(root)
    if project.identity != record['source_id']:
        raise BalagError('Owned bank source identity differs from its receipt.')
    patch = project.instruments[record['plan']['spec']['id']]
    bound = bind_assets(project, patch)
    for name in bound:
        assets.load_asset(root, name)
    return _bounded({'contract': 'owned-sample-bank-inspection-v1', 'bank_id': record['bank_id'],
        'source_id': project.identity, 'capture_source_id': record['plan']['capture_source_id'],
        'canonical_job_id': record['plan']['input']['job_id'], 'assets': len(bound),
        'zones': len(patch['multisample']['zones']), 'files': len(record['files']),
        'scope': record['plan']['scope']}, max_bytes)


def build(job, spec, output):
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise BalagError('Owned bank derivation is worker-only; bank-plan/inspect perform no audio work.')
    from . import assets
    from .runtime import audio_job, require_memory
    from .sampler16 import bind_assets
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    with jobs._locked(job) as root, audio_job():
        if output == root or output.is_relative_to(root):
            raise BalagError('Owned bank output must be outside the immutable capture job.')
        planned, files, canonical = _plan(root, spec)
        runtime = _runtime()
        if output.exists() or output.is_symlink():
            checked = inspect(output)
            record = read_json(output / 'sample-bank.json', jobs.MAX_METADATA)
            if record['plan'] != planned or record['runtime'] != runtime:
                raise BalagError('Owned bank belongs to different source/spec/runtime; use a new output.')
            return checked | {'cached': True}
        require_memory()
        assets.verify_sample_source(output.parent, canonical)
        temporary = Path(tempfile.mkdtemp(prefix='.sample-bank-', dir=output.parent))
        try:
            cache = temporary / '.balag-cache'
            (cache / 'samples').mkdir(parents=True)
            registry, takes, zones = {}, [], {}
            for cell in planned['cells']:
                zone = zones.setdefault(cell['zone'], {'id': cell['zone'], 'keys': cell['keys'],
                    'touches': cell['touches'], 'root_midi': cell['root_midi'],
                    'samples': [], 'loop': cell['loop']})
                for kind, field in (('body', 'samples'), ('release', 'release_samples')):
                    if kind == 'release' and not spec['release_seconds']:
                        continue
                    raw = temporary / 'slice.wav'
                    receipt = _slice(canonical, raw, *cell[kind + '_file_frames'],
                        spec['sample_rate'], planned['edge_fade_frames'])
                    assets.verify_sample_source(temporary, raw)
                    sha = assets._sha256(raw)
                    saved = assets._immutable_copy(raw, cache / 'samples', sha)
                    raw.unlink()
                    asset_id = 'sample-' + digest([planned['plan_id'], cell['id'], kind])[:40]
                    provenance = {'kind': 'owned-canonical-capture-v1',
                        'job_id': planned['input']['job_id'], 'source_id': planned['capture_source_id'],
                        'render_receipt_id': planned['input']['render_receipt_id'],
                        'render_runtime_sha256': digest(planned['input']['render_runtime']),
                        'cell': cell['id'], 'capture_touch': cell['capture_touch'],
                        'root_midi': cell['root_midi'], 'take': cell['take'],
                        'canonical_mix_sha256': planned['input']['mix_sha256'],
                        'canonical_pcm_sha256': receipt['canonical_pcm_sha256'],
                        'canonical_file_frames': receipt['canonical_file_frames']}
                    registry[asset_id] = {'id': asset_id, 'kind': 'sample', 'sha256': sha,
                        'path': saved.relative_to(temporary).as_posix(), 'size_bytes': saved.stat().st_size,
                        'provenance': provenance, 'processing_chain': [receipt['processing']]}
                    zone.setdefault(field, []).append(asset_id)
                    takes.append({'cell': cell['id'], 'kind': kind, 'asset_id': asset_id, **receipt})
            (cache / 'manifest.json').write_bytes(jobs._json({'version': 1, 'assets': registry}))
            (cache / '.gitignore').write_text('*\n!.gitignore\n')
            mapping = {'schema_version': 1, 'id': spec['id'], 'seed': spec['seed'],
                'interpolation': 'linear', 'zones': list(zones.values())}
            patch = {'id': spec['id'], 'multisample': mapping, 'sample_gain': '$param:sample_level',
                'parameters': {'sample_level': {'min': 0, 'max': 1, 'default': .7, 'unit': 'dimensionless'}},
                'envelope': {'type': 'adsr', 'attack': .005, 'decay': .05, 'sustain': 1, 'release': .12}}
            import tomllib
            config = tomllib.loads(files['balag.toml'])
            config.update(schema_version=16, title='Owned bank audition: ' + spec['id'])
            arrangement = tomllib.loads(files['arrangement.toml'])
            track = arrangement['tracks'][0]
            track.update(id='bank', instrument=spec['id'], gain_db=0, parameters={'sample_level': .7})
            output_files = {'balag.toml': _dump_toml(config), 'patterns.toml': files['patterns.toml'],
                'arrangement.toml': _dump_toml(arrangement), 'instruments/' + spec['id'] + '.toml': _dump_toml(patch),
                'sample-map.json': jobs._json(mapping), 'sample-capture.json': jobs._json(spec)}
            _write_files(temporary, output_files)
            bank = load(temporary)
            bind_assets(bank, patch)
            # Reverify complete job/source/runtime bytes before publication.
            if _plan(root, spec)[0] != planned:
                raise BalagError('Canonical capture changed during owned bank derivation.')
            assets.verify_sample_source(output.parent, canonical)
            inventory = {p.relative_to(temporary).as_posix(): jobs._hash_file(p)
                for p in sorted(temporary.rglob('*')) if p.is_file()}
            record = {'contract': CONTRACT, 'plan': planned, 'runtime': runtime, 'takes': takes,
                'source_id': bank.identity, 'files': inventory}
            record['bank_id'] = digest(record)
            (temporary / 'sample-bank.json').write_bytes(jobs._json(record))
            inspect(temporary)
            _publish_new(temporary, output)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    return inspect(output) | {'cached': False}
