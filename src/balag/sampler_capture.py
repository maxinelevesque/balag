"""Pure source planning for isolated owned-instrument sample capture matrices.

The result is ordinary source for existing render/jobs, not a composition engine.
Promoting canonical capture audio into a sample bank is a separate worker step.
"""
import copy
from fractions import Fraction
import hashlib
import math
import os
from pathlib import Path
import shutil
import tempfile

from .authoring import _directory, _dump_toml, _plain, _publish_new, _validated_project, _write_files
from .errors import BalagError
from .music_schema import Q
from .project import digest, load
from .schemas import DRAFT, ID, _number, _object


def schema():
    register = _object({'id': ID, 'root_midi': _number(12, 108, integer=True),
        'keys': {'type': 'array', 'minItems': 2, 'maxItems': 2, 'items': _number(0, 127, integer=True)}},
        ('id', 'root_midi', 'keys'))
    layer = _object({'id': ID, 'touches': {'type': 'array', 'minItems': 2, 'maxItems': 2, 'items': _number(0, 1)},
        'capture_touch': _number(0, 1)}, ('id', 'touches', 'capture_touch'))
    return {'$schema': DRAFT, '$id': 'urn:balag:sample-capture:1', **_object({
        'schema_version': {'type': 'integer', 'const': 1}, 'id': ID, 'track': ID,
        'seed': _number(0, 2**31 - 1, integer=True), 'sample_rate': _number(8000, 96000, integer=True),
        'body_q': Q, 'release_seconds': _number(0, 2), 'fade_seconds': _number(0, .05),
        'capture_gain_db': _number(-24, 0), 'round_robin': _number(1, 8, integer=True),
        'take_touch_spread': _number(0, .1),
        'loop_cycles': _number(8, 512, integer=True), 'crossfade_cycles': _number(0, 64, integer=True),
        'loop_start_fraction': _number(.05, .5),
        'registers': {'type': 'array', 'minItems': 1, 'maxItems': 8, 'items': register},
        'layers': {'type': 'array', 'minItems': 1, 'maxItems': 4, 'items': layer}},
        ('schema_version', 'id', 'track', 'seed', 'sample_rate', 'body_q', 'release_seconds',
         'fade_seconds', 'capture_gain_db', 'round_robin', 'loop_cycles', 'crossfade_cycles',
         'loop_start_fraction', 'registers', 'layers'))}


def validate(spec):
    from jsonschema import Draft202012Validator
    from .sample_map import validate as validate_map
    _plain(spec)
    error = next(Draft202012Validator(schema()).iter_errors(spec), None)
    if error:
        raise BalagError('Sample capture: ' + error.message[:500])
    if (len({r['id'] for r in spec['registers']}) != len(spec['registers'])
            or len({r['id'] for r in spec['layers']}) != len(spec['layers'])):
        raise BalagError('Capture register and layer IDs must be unique.')
    gate = Fraction(*spec['body_q'])
    if not Fraction(1, 2) <= gate <= 8:
        raise BalagError('Capture body_q must be1/2..8exact quarter notes (tempo120).')
    if spec['crossfade_cycles'] >= spec['loop_cycles']:
        raise BalagError('Capture crossfade cycles must be shorter than its loop period.')
    cells = len(spec['registers']) * len(spec['layers']) * spec['round_robin']
    if cells * (2 if spec['release_seconds'] else 1) > 64:
        raise BalagError('Capture matrix exceeds64body/release assets; select fewer cells.')
    rate = spec['sample_rate']
    body_frames = round(gate * rate / 2)
    if spec['release_seconds'] and round(spec['release_seconds'] * rate) < 2:
        raise BalagError('A nonempty capture release needs at least2frames at the declared rate.')
    if spec['fade_seconds'] * 2 >= min(float(gate) / 2, spec['release_seconds'] or float(gate) / 2):
        raise BalagError('Capture fades must fit without overlapping within body/release slices.')
    zones = []
    for register in spec['registers']:
        if not register['keys'][0] <= register['root_midi'] <= register['keys'][1]:
            raise BalagError('Capture roots must lie within their declared key zones.')
        frequency = 440 * 2 ** ((register['root_midi'] - 69) / 12)
        period = round(rate / frequency * spec['loop_cycles'])
        crossfade = round(rate / frequency * spec['crossfade_cycles'])
        start = round(body_frames * spec['loop_start_fraction'])
        if start + period + crossfade > body_frames - round(spec['fade_seconds'] * rate):
            raise BalagError('Capture loop exceeds the body before its fade; lengthen body_q or reduce loop cycles.')
        for layer in spec['layers']:
            lower, upper = layer['touches']
            if not lower <= layer['capture_touch'] < upper and not layer['capture_touch'] == upper == 1:
                raise BalagError('Capture touch must select its declared half-open velocity layer.')
            spread = spec.get('take_touch_spread', 0) if spec['round_robin'] > 1 else 0
            for touch in (layer['capture_touch'] - spread, layer['capture_touch'] + spread):
                if not lower <= touch < upper and not touch == upper == 1:
                    raise BalagError('Take touch spread must remain within its declared velocity layer.')
            zones.append({'id': 'z-' + digest([register['id'], layer['id']])[:16],
                'keys': register['keys'], 'touches': layer['touches'], 'root_midi': register['root_midi'],
                'samples': ['pending-owned-body'], 'loop': {'start_frame': start,
                    'end_frame': start + period + crossfade, 'crossfade_frames': crossfade}})
    validate_map({'schema_version': 1, 'id': spec['id'], 'seed': spec['seed'], 'interpolation': 'linear', 'zones': zones})
    return zones


def plan(project, spec, *, capture_track=None):
    from .expression9 import amplitude_envelope, gated, release_seconds
    from .motifs import _name
    zones = validate(spec)
    original = next((t for t in project.tracks if t['id'] == (capture_track or spec['track'])), None)
    if original is None:
        raise BalagError('Unknown source track for sample capture.')
    patch = copy.deepcopy(project.instruments[original['instrument']])
    if not gated(patch):
        raise BalagError('Sample bank capture requires a source instrument with a note gate.')
    parameters = {name: p['default'] for name, p in patch.get('parameters', {}).items()}
    parameters.update(original.get('parameters', {}))
    envelope = amplitude_envelope(patch)
    tail = (release_seconds(envelope) if envelope.get('type') == 'segments' else
        parameters[envelope['release'].removeprefix('$param:')] if isinstance(envelope['release'], str) else envelope['release'])
    gate = Fraction(*spec['body_q'])
    # One quarter-note prefix and a full voice-release budget isolate cells.
    interval_bars = math.ceil((.125 + float(gate) / 2 + max(tail, spec['release_seconds']) + .1) / 2)
    cells, notes = [], []
    rate = spec['sample_rate']
    for r_index, register in enumerate(spec['registers']):
        for l_index, layer in enumerate(spec['layers']):
            zone = zones[r_index * len(spec['layers']) + l_index]
            for take in range(spec['round_robin']):
                key = [register['id'], layer['id'], take]
                note_id = 'c-' + digest(key)[:16]
                at = Fraction(len(cells) * interval_bars * 4) + Fraction(1, 4)
                first = round(at * rate / 2)
                off = round((at + gate) * rate / 2)
                release_end = off + round(spec['release_seconds'] * rate)
                spread = spec.get('take_touch_spread', 0)
                touch = layer['capture_touch'] + spread * (2 * take / (spec['round_robin'] - 1) - 1) if spec['round_robin'] > 1 else layer['capture_touch']
                notes.append({'id': note_id, 'at_q': [at.numerator, at.denominator],
                    'duration_q': [gate.numerator, gate.denominator], 'pitch': _name(register['root_midi']),
                    'touch': touch})
                cells.append({'id': note_id, 'register': register['id'], 'layer': layer['id'], 'take': take,
                    'zone': zone['id'], 'root_midi': register['root_midi'], 'keys': register['keys'],
                    'touches': layer['touches'], 'capture_touch': touch,
                    'body_file_frames': [first, off], 'release_file_frames': [off, release_end],
                    'loop': zone['loop']})
    bars = len(cells) * interval_bars
    if bars > 256:
        raise BalagError('Isolated capture matrix exceeds256bars; reduce cells/gates/source release.')
    config = {'schema_version': 16 if 'multisample' in patch else 15, 'title': 'Owned instrument capture: ' + spec['id'],
        'tempo': 120, 'bars': bars, 'beats_per_bar': 4, 'sample_rate': rate, 'seed': spec['seed'],
        'master_gain_db': 0, 'master_effects': [], 'buses': []}
    track = {'id': 'capture', 'instrument': patch['id'], 'gain_db': spec['capture_gain_db'], 'pan': 0,
        'regions': [], 'notes': notes, **({'parameters': parameters} if parameters else {})}
    files = {'balag.toml': '# balag-sample-capture-spec-sha256: ' + digest(spec) + '\n' + _dump_toml(config),
        'patterns.toml': _dump_toml({}),
        'arrangement.toml': _dump_toml({'tracks': [track]}),
        'instruments/' + patch['id'] + '.toml': _dump_toml(patch)}
    hashes = {name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}
    record = {'contract': 'owned-sample-capture-source-v1', 'spec': copy.deepcopy(spec),
        'parent_source_id': project.identity, 'parent_track': spec['track'],
        'source_id': _validated_project(files).identity,
        'renderer_source_files_sha256': hashes, 'cells': cells,
        'source_release_bound_seconds': tail, 'cell_interval_bars': interval_bars,
        'isolated_capture_bars': bars, 'sample_rate': rate,
        'scope': 'Ordinary isolated-note source; source voice processors retained, original track/master FX, tempo maps and arrangement deliberately excluded. No audio, bank ownership or musical-composition claim.'}
    record['capture_id'] = digest(record)
    return files, record


def materialize(source, spec, output):
    from .jobs import _json
    source = _directory(source)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output == source or output.is_relative_to(source):
        raise BalagError('Capture source needs a new directory outside the original source.')
    project = load(source)
    files, record = plan(project, spec)
    temporary = Path(tempfile.mkdtemp(prefix='.sample-capture-', dir=output.parent))
    try:
        _write_files(temporary, files)
        captured = load(temporary)
        if record['source_id'] != captured.identity:
            raise BalagError('Capture source differs from its exact preflight identity.')
        (temporary / 'capture.json').write_bytes(_json(record))
        _publish_new(temporary, output)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {'contract': 'sample-capture-source-inspection-v1', 'capture_id': record['capture_id'],
        'source_id': record['source_id'], 'source': str(output), 'cells': len(record['cells']),
        'bars': record['isolated_capture_bars'], 'scope': record['scope']}
