"""Immutable, source/render-bound observations; recording never listens or renders."""
from datetime import datetime, timezone
import hashlib
import json
import math
import re

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .schemas import DRAFT, _object, _number

MAX_BYTES = 256 * 1024
MAX_HISTORY = 8
HASH = re.compile(r'[a-f0-9]{64}\Z')


def schema():
    names = {'type': 'array', 'minItems': 1, 'maxItems': 128, 'uniqueItems': True,
             'items': {'type': 'string', 'minLength': 1, 'maxLength': 256}}
    def pair(item):
        return {'type': 'array', 'minItems': 2, 'maxItems': 2, 'items': item}
    observation = _object({'id': {'type': 'string', 'pattern': r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'},
        'text': {'type': 'string', 'minLength': 1, 'maxLength': 4000},
        'seconds': pair(_number(0, 10000)), 'bars': pair(_number(1, 256, integer=True)),
        'tracks': names, 'note_refs': names, 'phrase_refs': names}, ('id', 'text'))
    observation['anyOf'] = [{'required': [field]} for field in ('seconds', 'bars', 'note_refs', 'phrase_refs')]
    return {'$schema': DRAFT, '$id': 'urn:balag:feedback-input:1',
        **_object({'schema_version': {'const': 1, 'type': 'integer'},
                   'author_kind': {'enum': ['human', 'agent', 'listener']},
                   'observations': {'type': 'array', 'minItems': 1, 'maxItems': 128, 'items': observation}},
                  ('schema_version', 'author_kind', 'observations'))}


def _input(value):
    from jsonschema import Draft202012Validator
    from .authoring import _plain
    _plain(value)
    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError('Feedback input: ' + error.message[:500])
    ids = [row['id'] for row in value['observations']]
    if len(ids) != len(set(ids)):
        raise BalagError('Feedback observation IDs must be unique.')


def _binding(job):
    from . import jobs
    from .context import _source_snapshot
    with jobs._locked(job) as root:
        request = jobs._request(root)
        state = jobs._inspect(root, request)
        if 'render' not in state['verified_stages']:
            raise BalagError('Feedback requires a verified canonical render stage.')
        project, files = _source_snapshot(root / 'source')
        if (project.identity != request['source_id'] or
                {k: hashlib.sha256(v).hexdigest() for k, v in files.items()} != request['source_files_sha256']):
            raise BalagError('Feedback source changed during its bounded snapshot.')
        rendered = state['verified_stages']['render']
        return project, {'job_id': request['job_id'], 'source_id': request['source_id'],
            'render_receipt_id': rendered['receipt_id'], 'mix_sha256': rendered['files']['mix.wav']['sha256'],
            'selection': request['selection'], 'geometry': request['geometry']}


def _resolve(value, project, binding):
    bounds = binding['selection']['bars']
    origin = project.seconds_at_bar(bounds[0])
    duration = binding['geometry']['frames'] / binding['geometry']['sample_rate']
    tracks = {t['id'] for t in project.tracks}
    if binding['selection']['solo']:
        tracks = {binding['selection']['solo']}
    notes = {e.id: e for e in project.events() if e.track in tracks}
    phrases = {f"track:{t['id']}/phrase:{p['id']}": (t['id'], p)
               for t in project.tracks if t['id'] in tracks for p in t.get('phrases', [])}
    result = []
    for row in value['observations']:
        selected = set(row.get('tracks', tracks))
        if not selected <= tracks:
            raise BalagError('Feedback names a track outside the audition selection.')
        resolved = {'observation_id': row['id']}
        if 'seconds' in row:
            a, b = row['seconds']
            if not 0 <= a <= b <= duration:
                raise BalagError('Feedback seconds must lie inside the canonical audition file.')
            resolved['project_seconds'] = [origin + a, origin + b]
        if 'bars' in row:
            a, b = row['bars']
            if not bounds[0] <= a <= b <= bounds[1]:
                raise BalagError('Feedback bars exceed the audition selection.')
            if 'seconds' in row:
                left, right = resolved['project_seconds']
                if right < project.seconds_at_bar(a) or left >= project.seconds_at_bar(b + 1):
                    raise BalagError('Feedback bars and seconds do not intersect.')
        for ref in row.get('note_refs', []):
            if ref not in notes or notes[ref].track not in selected:
                raise BalagError('Feedback names an unknown note or a note outside its tracks.')
            a, b = project.event_seconds(notes[ref])
            if a >= origin + duration or b <= origin:
                raise BalagError('Feedback note landmark lies outside this audition file.')
        for ref in row.get('phrase_refs', []):
            if ref not in phrases or phrases[ref][0] not in selected:
                raise BalagError('Feedback names an unknown phrase or a phrase outside its tracks.')
            from .motifs import rational
            phrase = phrases[ref][1]
            a = project.musical_time.seconds_at(rational(phrase['at_q']))
            b = project.musical_time.seconds_at(rational(phrase['at_q']) + rational(phrase['length_q']))
            if a >= origin + duration or b <= origin:
                raise BalagError('Feedback phrase lies outside this audition file.')
        result.append(resolved)
    return result


def verify(packet, depth=0):
    if depth > MAX_HISTORY:
        raise BalagError('Feedback history exceeds eight prior records; start a new explicit history.')
    required = {'contract', 'recorded_at', 'binding', 'input', 'resolved', 'previous', 'scope', 'feedback_id'}
    if (not isinstance(packet, dict) or set(packet) != required or packet['contract'] != 'audition-feedback-v1'
            or packet['feedback_id'] != digest({k: v for k, v in packet.items() if k != 'feedback_id'})):
        raise BalagError('Feedback record is corrupt or has an unknown contract.')
    _input(packet['input'])
    stamp = packet['recorded_at']
    if (not isinstance(stamp, str) or not re.fullmatch(
            r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)', stamp)):
        raise BalagError('Feedback recorded_at requires an explicit UTC ISO timestamp.')
    try:
        datetime.fromisoformat(stamp)
    except ValueError:
        raise BalagError('Feedback recorded_at is not a valid UTC timestamp.') from None
    resolved = packet['resolved']
    observations = packet['input']['observations']
    if not isinstance(resolved, list) or len(resolved) != len(observations):
        raise BalagError('Feedback resolved addresses must match its observations.')
    for row, observation in zip(resolved, observations):
        expected = {'observation_id', 'project_seconds'} if 'seconds' in observation else {'observation_id'}
        if not isinstance(row, dict) or set(row) != expected or row['observation_id'] != observation['id']:
            raise BalagError('Feedback resolved address identities/fields differ from its observations.')
        if 'project_seconds' in row:
            seconds = row['project_seconds']
            if (not isinstance(seconds, list) or len(seconds) != 2
                    or any(type(v) not in (int, float) or not math.isfinite(v) for v in seconds)
                    or not 0 <= seconds[0] <= seconds[1]):
                raise BalagError('Feedback resolved project seconds must be finite ordered coordinates.')
    binding = packet['binding']
    if (not isinstance(binding, dict) or set(binding) != {'job_id', 'source_id', 'render_receipt_id', 'mix_sha256', 'selection', 'geometry'}
            or any(not isinstance(binding[k], str) or not HASH.fullmatch(binding[k])
                   for k in ('job_id', 'source_id', 'render_receipt_id', 'mix_sha256'))):
        raise BalagError('Feedback has an invalid source/render binding.')
    if packet['previous'] is not None:
        verify(packet['previous'], depth + 1)
    return packet


def record(job, value, output, *, previous=None):
    from .music_io import publish_json
    _input(value)
    project, binding = _binding(job)
    history = verify(read_json(previous, MAX_BYTES)) if previous is not None else None
    packet = {'contract': 'audition-feedback-v1', 'recorded_at': datetime.now(timezone.utc).isoformat(),
              'binding': binding, 'input': value, 'resolved': _resolve(value, project, binding), 'previous': history,
              'scope': 'Declared observations bound to canonical bytes; author kind does not qualify model hearing or artistic truth.'}
    packet['feedback_id'] = digest(packet)
    verify(packet)
    if len((json.dumps(packet, indent=2, allow_nan=False) + '\n').encode()) > MAX_BYTES:
        raise BalagError('Feedback and embedded history exceed256KiB; use a smaller record.')
    return {**publish_json(packet, output), 'feedback_id': packet['feedback_id'],
            'source_id': binding['source_id'], 'render_receipt_id': binding['render_receipt_id'],
            'observations': len(value['observations']), 'execution': 'record_only'}


def inspect(path, *, job=None, max_bytes=12000):
    packet = verify(read_json(path, MAX_BYTES))
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Feedback max-bytes must be1024..131072.')
    state, reason = 'unverified_against_job', None
    project, current = None, None
    if job is not None:
        try:
            project, current = _binding(job)
        except (BalagError, OSError, ValueError) as error:
            state, reason = 'unavailable', str(error)[:500]
    def evidence(value):
        if current is None:
            return state, reason
        if current != value['binding']:
            return 'stale', 'Source, selection or canonical render receipt differs.'
        try:
            if _resolve(value['input'], project, current) != value['resolved']:
                raise BalagError('Feedback resolved addresses differ from the bound source.')
        except BalagError as error:
            return 'unavailable', str(error)[:500]
        return 'current', None
    state, reason = evidence(packet)
    history, previous = [], packet['previous']
    while previous is not None:
        previous_state, previous_reason = evidence(previous)
        history.append({'feedback_id': previous['feedback_id'], 'recorded_at': previous['recorded_at'],
            'binding': previous['binding'], 'evidence_status': previous_state, 'reason': previous_reason})
        previous = previous['previous']
    result = {'contract': 'audition-feedback-inspection-v1', 'feedback_id': packet['feedback_id'],
              'recorded_at': packet['recorded_at'],
              'binding': packet['binding'], 'evidence_status': state, 'reason': reason,
              'history': history, 'author_kind': packet['input']['author_kind'],
              'observations': packet['input']['observations'], 'scope': packet['scope']}
    result['omitted_observations'] = 0
    def size():
        return len((json.dumps(result, separators=(',', ':'), ensure_ascii=False) + '\n').encode())
    while size() > max_bytes and result['observations']:
        result['observations'].pop()
        result['omitted_observations'] += 1
    if size() > max_bytes:
        raise BalagError('Feedback framing/history exceed the budget; use a larger max-bytes.')
    return result
