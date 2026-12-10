"""Pure multisample selection kernel; playback/source-version enablement is separate.

This module neither opens assets nor claims ownership, geometry or audio behavior.
All attacks in the full track must be selected before cropping. Selection is fixed
at attack and is not repeated for held-note pitch/touch updates.
"""
import copy
from fractions import Fraction
import math
import re
import json
import hashlib
from pathlib import Path
import tempfile

from .authoring import _plain
from .errors import BalagError
from .music_schema import ID
from .project import digest
from .schemas import DRAFT, _number, _object

MAX_ATTACKS = 4096
MAX_ZONES = 32


def schema():
    sample_list = {'type': 'array', 'minItems': 1, 'maxItems': 8, 'items': ID}
    def pair(item):
        return {'type': 'array', 'minItems': 2, 'maxItems': 2, 'items': item}
    loop = _object({'start_frame': _number(0, 2**24, integer=True),
        'end_frame': _number(1, 2**24, integer=True),
        'crossfade_frames': _number(0, 2**20, integer=True)},
        ('start_frame', 'end_frame', 'crossfade_frames'))
    zone = _object({'id': ID, 'keys': pair(_number(0, 127, integer=True)),
        'touches': pair(_number(0, 1)), 'root_midi': _number(0, 127),
        'samples': sample_list, 'release_samples': sample_list,
        'gain_db': _number(-48, 12), 'release_gain_db': _number(-48, 12), 'loop': loop},
        ('id', 'keys', 'touches', 'root_midi', 'samples'))
    return {'$schema': DRAFT, '$id': 'urn:balag:sample-map:1', **_object({
        'schema_version': {'type': 'integer', 'const': 1}, 'id': ID,
        'seed': _number(0, 2**31 - 1, integer=True),
        'interpolation': {'type': 'string', 'enum': ['linear']},
        'zones': {'type': 'array', 'minItems': 1, 'maxItems': MAX_ZONES, 'items': zone}},
        ('schema_version', 'id', 'seed', 'interpolation', 'zones'))}


def selection_schema():
    onset = {'type': 'array', 'prefixItems': [_number(0, 2**47, integer=True),
        _number(1, 2**47, integer=True)], 'items': False, 'minItems': 2, 'maxItems': 2}
    attack = _object({'id': {'type': 'string', 'pattern': r'^[a-zA-Z0-9][a-zA-Z0-9_:./-]{0,191}$'},
        'onset_q': onset, 'midi': _number(0, 127), 'touch': _number(0, 1)},
        ('id', 'onset_q', 'midi', 'touch'))
    return {'$schema': DRAFT, '$id': 'urn:balag:sample-selection:1', **_object({
        'schema_version': {'type': 'integer', 'const': 1}, 'track_id': ID,
        'attacks': {'type': 'array', 'maxItems': MAX_ATTACKS, 'items': attack}},
        ('schema_version', 'track_id', 'attacks'))}


def validate(spec):
    from jsonschema import Draft202012Validator
    _plain(spec)
    error = next(Draft202012Validator(schema()).iter_errors(spec), None)
    if error:
        raise BalagError('Sample map: ' + error.message[:500])
    zones = spec['zones']
    if len({zone['id'] for zone in zones}) != len(zones):
        raise BalagError('Sample-map zone IDs must be unique.')
    for index, zone in enumerate(zones):
        if zone['keys'][0] > zone['keys'][1] or zone['touches'][0] >= zone['touches'][1]:
            raise BalagError('Sample-map key/touch ranges must be ascending and nonempty.')
        if 'release_gain_db' in zone and 'release_samples' not in zone:
            raise BalagError('A release gain requires release samples.')
        if 'loop' in zone:
            loop = zone['loop']
            length = loop['end_frame'] - loop['start_frame']
            if length < 2 or 2 * loop['crossfade_frames'] >= length:
                raise BalagError('Loop requires end-start>=2 and2*crossfade<end-start.')
        for other in zones[:index]:
            keys_overlap = max(zone['keys'][0], other['keys'][0]) <= min(zone['keys'][1], other['keys'][1])
            touches_overlap = max(zone['touches'][0], other['touches'][0]) < min(zone['touches'][1], other['touches'][1])
            if keys_overlap and touches_overlap:
                raise BalagError('Sample-map zones overlap in both key and touch; split zones explicitly.')
    return spec


def sample_ids(spec):
    validate(spec)
    return sorted({sample for zone in spec['zones'] for name in ('samples', 'release_samples')
        for sample in zone.get(name, [])})


def validate_geometry(spec, geometry):
    """Check caller-bound headers, not provenance or the file bytes themselves."""
    validate(spec)
    ids = sample_ids(spec)
    if not isinstance(geometry, dict) or set(geometry) != set(ids):
        raise BalagError('Sample-map geometry must bind exactly every body/release asset.')
    total = 0
    for value in geometry.values():
        if (not isinstance(value, dict) or set(value) != {'frames', 'sample_rate', 'channels'}
                or any(type(value[key]) is not int for key in value)
                or not 2 <= value['frames'] <= 2**24 or not 8000 <= value['sample_rate'] <= 192000
                or value['channels'] not in (1, 2) or value['frames'] / value['sample_rate'] > 32):
            raise BalagError('Sample-map assets require mono/stereo,8000..192000Hz and2frames..32seconds.')
        total += value['frames'] * value['channels'] * 4
    if total > 128 * 1024 * 1024:
        raise BalagError('Sample-map decoded pool exceeds128MiB.')
    for zone in spec['zones']:
        if 'loop' in zone and any(zone['loop']['end_frame'] > geometry[name]['frames'] for name in zone['samples']):
            raise BalagError('Loop extends beyond a body sample; verify every round-robin member.')
    return copy.deepcopy(geometry)


def _attack(value):
    if (not isinstance(value, dict) or set(value) != {'id', 'onset_q', 'midi', 'touch'}
            or not isinstance(value['id'], str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_:./-]{0,191}', value['id'])
            or not isinstance(value['onset_q'], list) or len(value['onset_q']) != 2
            or any(type(n) is not int or n.bit_length() > 48 for n in value['onset_q'])
            or value['onset_q'][1] <= 0):
        raise BalagError('Sample selection needs stable IDs and bounded exact onset_q pairs.')
    onset = Fraction(*value['onset_q'])
    if not 0 <= onset <= 8192:
        raise BalagError('Sample attack onsets must lie within0..8192quarter notes.')
    for name, lower, upper in (('midi', 0, 127), ('touch', 0, 1)):
        number = value[name]
        if type(number) not in (float, int) or not math.isfinite(number) or not lower <= number <= upper:
            raise BalagError('Sample attack ' + name + ' is outside its finite range.')
    return onset


def select(spec, attacks, *, track_id):
    """Return deterministic full-track choices, ordered by exact onset then ID.

    MIDI floor chooses an inclusive integer key range; touch ranges are half-open
    except that1belongs to an upper endpoint of1. Zone-local round-robin counters
    start at a seeded phase and advance once per attack, including simultaneous
    notes. Release selection uses the same counter modulo its own list length.
    """
    validate(spec)
    _plain(attacks)
    if not isinstance(track_id, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', track_id):
        raise BalagError('Sample selection requires a stable track ID.')
    if not isinstance(attacks, list) or len(attacks) > MAX_ATTACKS:
        raise BalagError('Sample selection accepts at most4096full-track attacks.')
    ordered = [(_attack(attack), attack['id'], attack) for attack in attacks]
    if len({ref for _, ref, _ in ordered}) != len(ordered):
        raise BalagError('Sample attack IDs must be unique.')
    ordered.sort(key=lambda row: (row[0], row[1]))
    counters = {zone['id']: 0 for zone in spec['zones']}
    result = []
    for onset, ref, attack in ordered:
        key, touch = math.floor(attack['midi']), attack['touch']
        eligible = [zone for zone in spec['zones'] if zone['keys'][0] <= key <= zone['keys'][1]
            and zone['touches'][0] <= touch and (touch < zone['touches'][1] or touch == zone['touches'][1] == 1)]
        if len(eligible) != 1:
            raise BalagError('No unique sample zone for attack ' + ref + '; gaps are errors, not nearest-zone fitting.')
        zone = eligible[0]
        count = counters[zone['id']]
        phase = int(digest([spec['id'], spec['seed'], track_id, zone['id']])[:16], 16)
        index = (phase + count) % len(zone['samples'])
        row = {'attack_id': ref, 'onset_q': [onset.numerator, onset.denominator], 'zone': zone['id'],
            'sample': zone['samples'][index], 'round_robin_index': index, 'zone_attack_index': count,
            'root_midi': zone['root_midi'], 'pitch_ratio': 2 ** ((attack['midi'] - zone['root_midi']) / 12),
            'gain_db': zone.get('gain_db', 0), 'loop': copy.deepcopy(zone.get('loop'))}
        if 'release_samples' in zone:
            release_index = (phase + count) % len(zone['release_samples'])
            row.update(release_sample=zone['release_samples'][release_index], release_round_robin_index=release_index,
                release_gain_db=zone.get('release_gain_db', 0))
        counters[zone['id']] += 1
        result.append(row)
    return {'contract': 'sample-selection-v1', 'map_id': digest(spec), 'track_id': track_id, 'attacks': result,
        'scope': 'Symbolic full-track asset selection only; ownership, file hashes, playback and audio are not verified.'}


def plan(spec, request, *, max_bytes=12000, output=None):
    from jsonschema import Draft202012Validator
    _plain(request)
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Sample-plan max-bytes must be1024..131072.')
    error = next(Draft202012Validator(selection_schema()).iter_errors(request), None)
    if error:
        raise BalagError('Sample selection: ' + error.message[:500])
    result = select(spec, request['attacks'], track_id=request['track_id'])
    result['selection_id'] = digest([spec, request])
    encoded = (json.dumps(result, separators=(',', ':'), sort_keys=True, allow_nan=False) + '\n').encode()
    if output is not None:
        from .authoring import _directory, _publish_new
        output = Path(output).absolute()
        _directory(output.parent)
        summary = {'contract': 'sample-selection-file-v1', 'selection_id': result['selection_id'],
            'map_id': result['map_id'], 'track_id': result['track_id'], 'attacks': len(result['attacks']),
            'path': str(output), 'sha256': hashlib.sha256(encoded).hexdigest(), 'bytes': len(encoded), 'scope': result['scope']}
        if len((json.dumps(summary, separators=(',', ':')) + '\n').encode()) > max_bytes:
            raise BalagError('Sample-plan file receipt exceeds max-bytes; request a larger budget.')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(prefix='.sample-plan-', dir=output.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(encoded)
            _publish_new(temporary, output)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return summary
    if len(encoded) > max_bytes:
        raise BalagError('Sample plan exceeds max-bytes; use --output or a larger budget. Do not truncate full-track selection.')
    return result
