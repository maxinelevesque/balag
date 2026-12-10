"""Source-bound ensemble diagnostic preflight; importing this module loads no DSP.

Source activity/register is nominal score truth, not pitch extraction. Numerical
ensemble measurements and figures are a separate worker implementation/gate.
"""
import json
import math
import copy

from . import jobs
from .audition_package import _input
from .authoring import _plain
from .bounded_io import read_json
from .errors import BalagError
from .music_schema import ID
from .project import digest
from .schemas import DRAFT, _number, _object

CHANNEL = {'type': 'string', 'pattern': r'^(mix|(?:track|bus):[a-z][a-z0-9_-]{0,47})$'}
MAX_INPUT = 128 * 1024
MAX_WINDOW_SECONDS = 120
MAX_CELLS = 8192
MAX_TOTAL_CELLS = 131072
FFT_SIZE, HOP, BANDS = 2048, 512, 64


def schema():
    channels = {'type': 'array', 'minItems': 1, 'maxItems': 16, 'uniqueItems': True, 'items': CHANNEL}
    roles = {'type': 'object', 'maxProperties': 8, 'propertyNames': ID, 'additionalProperties': channels}
    return {'$schema': DRAFT, '$id': 'urn:balag:ensemble:1', **_object({
        'schema_version': {'type': 'integer', 'const': 1}, 'id': ID, 'channels': channels,
        'windows': {'type': 'array', 'minItems': 1, 'maxItems': 8, 'items': _object({
            'id': ID, 'bars': {'type': 'array', 'minItems': 2, 'maxItems': 2,
                'items': _number(1, 256, integer=True)}}, ('id', 'bars'))},
        'roles': roles}, ('schema_version', 'id', 'channels', 'windows'))}


def validate(spec):
    from jsonschema import Draft202012Validator
    _plain(spec)
    error = next(Draft202012Validator(schema()).iter_errors(spec), None)
    if error:
        raise BalagError('Ensemble diagnostics: ' + error.message[:500])
    if len({w['id'] for w in spec['windows']}) != len(spec['windows']):
        raise BalagError('Ensemble window IDs must be unique.')
    selected = set(spec['channels'])
    if any(not set(refs) <= selected for refs in spec.get('roles', {}).values()):
        raise BalagError('Author-declared roles may reference only selected channels.')


def _activity(project, channel, start, end, notes):
    if not channel.startswith('track:'):
        return {'status': 'unattributed', 'reason': 'Mix/shared returns have no unique source-voice register.',
                'basis': 'source_only; no spectral pitch inference'}
    track_id = channel.split(':', 1)[1]
    events, pitches_by_id = notes[track_id]
    spans, pitches, count, unpitched = [], [], 0, 0
    for event in events:
        first, last = project.event_seconds(event)
        left, right = max(start, first), min(end, last)
        if right <= left:
            continue
        count += 1
        spans.append((left, right))
        pitch = pitches_by_id[event.id]
        if pitch is None:
            unpitched += 1
        else:
            pitches.append((pitch, right - left))
    union = []
    for a, b in sorted(spans):
        if union and a <= union[-1][1]:
            union[-1] = (union[-1][0], max(b, union[-1][1]))
        else:
            union.append((a, b))
    total = sum(length for _, length in pitches)
    register = {}
    for pitch, length in pitches:
        lower = math.floor(pitch / 12) * 12
        key = str(lower) + '..' + str(lower + 11)
        register[key] = register.get(key, 0) + length / total
    return {'status': 'available', 'intersecting_notes': count, 'unpitched_events': unpitched,
        'nominal_gate_sum_seconds': sum(b - a for a, b in spans),
        'nominal_gate_occupied_fraction': min(1, max(0, sum(b - a for a, b in union) / (end - start))),
        'nominal_midi_min': min((p for p, _ in pitches), default=None),
        'nominal_midi_max': max((p for p, _ in pitches), default=None),
        'nominal_midi_gate_weighted_mean': sum(p * length for p, length in pitches) / total if total else None,
        'nominal_midi_octave_gate_fractions': register,
        'basis': 'Nominal source pitch targets and performed landmark gates; not actual F0, glide trajectory, audibility or prominence.'}


def _plan(root, spec):
    validate(spec)
    project, binding, _ = _input(root)
    request = jobs._request(root)
    rendered = jobs._stage(root, 'render', request, None)
    folder = root / 'objects' / rendered['object']
    metadata = read_json(folder / 'render.json', jobs.MAX_METADATA) if 'render.json' in rendered['files'] else {}
    if not isinstance(metadata, dict) or (metadata and (metadata.get('contract') != 'audition-render-v1'
                     or metadata.get('source_id') != binding['source_id'])):
        raise BalagError('Canonical render metadata does not bind this source.')
    renderer = metadata.get('renderer', {})
    if not isinstance(renderer, dict):
        raise BalagError('Canonical renderer metadata has an unknown shape.')
    known = {'mix': 'mix.wav'}
    known.update({'track:' + t['id']: 'stem-' + t['id'] + '.wav' for t in project.tracks})
    known.update({'bus:' + b['id']: 'bus-' + b['id'] + '.wav' for b in project.config.get('buses', [])})
    channels = {}
    for ref in spec['channels']:
        if ref not in known:
            raise BalagError('Unknown source channel: ' + ref)
        name = known[ref]
        if name not in rendered['files']:
            raise BalagError('Canonical channel not exported: ' + ref + '; use a source-bound job selection with stems.')
        path = folder / name
        with path.open('rb') as stream:
            try:
                jobs._wave_header(stream.fileno(), path.stat().st_size, 'mix.wav',
                                  binding['geometry']['sample_rate'], binding['geometry']['frames'])
            except ValueError as error:
                raise BalagError('Canonical ensemble channel geometry differs: ' + ref) from error
        stage = ('canonical_mix' if ref == 'mix' else renderer.get(
            'bus_stem_stage' if ref.startswith('bus:') else 'stem_stage', 'unknown_producer_stage'))
        channels[ref] = {'file': name, 'stage': stage, **rendered['files'][name]}
    selected_tracks = {ref.split(':', 1)[1] for ref in spec['channels'] if ref.startswith('track:')}
    notes = {}
    if selected_tracks:
        from .performance15 import _notes
        events = project.events()
        for track in project.tracks:
            if track['id'] in selected_tracks:
                notes[track['id']] = ([e for e in events if e.track == track['id']],
                    {n['ref']: n['pitch_number'] for n in _notes(project, track, None)})
    windows = []
    for declared in spec['windows']:
        a, b = declared['bars']
        available = binding['selection']['bars']
        if not available[0] <= a <= b <= available[1]:
            raise BalagError('Ensemble window exceeds the canonical job selection.')
        first, last = project.frame_bounds(a, b)
        origin = project.frame_at_bar(available[0])
        selected = [first - origin, last - origin]
        frames = selected[1] - selected[0]
        rate = binding['geometry']['sample_rate']
        cells = math.ceil(frames / HOP)
        if (selected[0] < 0 or selected[1] > binding['geometry']['frames']
                or frames / rate > MAX_WINDOW_SECONDS or cells > MAX_CELLS):
            raise BalagError('Ensemble window exceeds canonical geometry or120s/8192analysis cells; select fewer bars.')
        start, end = project.seconds_at_bar(a), project.seconds_at_bar(b + 1)
        windows.append({'id': declared['id'], 'bars': [a, b], 'canonical_file_frames': selected,
            'source_seconds': [start, end], 'duration_seconds': frames / rate, 'analysis_cells': cells,
            'source_activity': {ref: _activity(project, ref, start, end, notes) for ref in spec['channels']}})
    if sum(row['analysis_cells'] for row in windows) * len(channels) > MAX_TOTAL_CELLS:
        raise BalagError('Ensemble report exceeds131072channel-time cells; select fewer channels/windows.')
    refs = [ref for ref in spec['channels'] if ref != 'mix']
    result = {'contract': 'ensemble-plan-v1', 'spec_id': digest(spec), 'id': spec['id'],
        'binding': binding, 'channels': channels, 'roles': copy.deepcopy(spec.get('roles', {})), 'windows': windows,
        'pairs': [[left, right] for index, left in enumerate(refs) for right in refs[index + 1:]],
        'method_contract': {'version': 1, 'fft_size': FFT_SIZE, 'hop_frames': HOP, 'log_bands': BANDS,
            'floor_dbfs': -100, 'channel_power': 'mean stereo powers; no waveform downmix',
            'pair_basis': 'simultaneous absolute band power and shared/exclusive energy fractions; not perceptual masking',
            'roles': 'author-declared intent, not inferred voice identification'},
        'execution': 'plan_only', 'audio_measurements': 'not_executed',
        'scope': 'Canonical file/stage/frame bindings and nominal source activity only; no listening or measured ensemble competition.'}
    result['plan_id'] = digest(result)
    return result


def plan(directory, spec, *, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_INPUT:
        raise BalagError('Ensemble max-bytes must be1024..131072.')
    with jobs._locked(directory) as root:
        result = _plan(root, spec)
    if len((json.dumps(result, separators=(',', ':'), ensure_ascii=False) + '\n').encode()) > max_bytes:
        raise BalagError('Ensemble plan exceeds max-bytes; select fewer channels/windows or request a larger budget.')
    return result
