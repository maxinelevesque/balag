"""Bounded source context/export; owned-asset byte/header checks, no DSP or execution."""
import base64
import codecs
import hashlib
import heapq
import json
import math
import os
import re
import shutil
import stat
import tempfile
from fractions import Fraction
from pathlib import Path, PurePosixPath

from .errors import BalagError
from .notation import midi, parse
from .project import Project, digest, load

CONTRACT = 'balag-context-v1'
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_SOURCE_FILE = 1024 * 1024
MAX_CONTEXT_BYTES = 1024 * 1024
MAX_COMPOSITION_BYTES = 64 * 1024 * 1024
MAX_QUERY_BYTES = 1024 * 1024
MAX_EVENTS = 100000
_ID = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
_HASH = re.compile(r'[0-9a-f]{64}\Z')


def json_bytes(value):
    """The exact public JSON framing used by query budgets and the CLI."""
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode()


def music_identity(project):
    """Normalized declared musical inputs; neither an audio hash nor legacy identity."""
    config = {key: value for key, value in project.config.items() if key != 'title'}
    return digest({'contract': 'declared-music-v1', 'config': config,
                   'instruments': project.instruments, 'patterns': project.patterns, 'tracks': project.tracks})


def _read(path, maximum):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, 'rb') as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > maximum:
                raise BalagError('Context inputs must be bounded regular files, without links.')
            raw = source.read(maximum + 1)
            after, named = os.fstat(source.fileno()), os.stat(path, follow_symlinks=False)
            fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns', 'st_nlink')
            if (len(raw) != before.st_size or len(raw) > maximum
                    or any(getattr(before, key) != getattr(after, key)
                           or getattr(before, key) != getattr(named, key) for key in fields)):
                raise BalagError('Context input changed while reading.')
            return raw
    except OSError as error:
        raise BalagError('Cannot read a bounded context input.') from error


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('Non-finite JSON value')


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('Non-finite JSON value')
    return result


def _json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_constant, parse_float=_finite_float)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise BalagError('Context metadata must be finite JSON with unique keys.') from error


def _source_snapshot(directory):
    root = Path(directory)
    if root.is_symlink() or not root.is_dir():
        raise BalagError('Choose a regular project directory.')
    root = root.resolve()
    instrument_root = root / 'instruments'
    if instrument_root.is_symlink() or not instrument_root.is_dir():
        raise BalagError('Project instruments must be a regular directory.')
    paths = [root / name for name in ('balag.toml', 'patterns.toml', 'arrangement.toml')]
    paths += sorted(instrument_root.glob('*.toml'))
    if len(paths) > 256:
        raise BalagError('Context source inventory exceeds 256 files.')
    snapshots, total = {}, 0
    for path in paths:
        raw = _read(path, MAX_SOURCE_FILE)
        total += len(raw)
        if total > MAX_SOURCE_BYTES:
            raise BalagError('Context source inventory exceeds 16 MiB.')
        snapshots[path.relative_to(root).as_posix()] = raw
    with tempfile.TemporaryDirectory(prefix='balag-context-') as folder:
        frozen = Path(folder)
        for name, raw in snapshots.items():
            target = frozen / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        project = load(frozen)
    project.root = root
    return project, snapshots


def _bars(value, maximum):
    if value is None:
        return [1, maximum]
    if isinstance(value, str):
        match = re.fullmatch(r'([1-9][0-9]*)-([1-9][0-9]*)', value)
        value = list(map(int, match.groups())) if match else None
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(type(item) is not int for item in value) or not 1 <= value[0] <= value[1] <= maximum):
        raise BalagError(f'Use inclusive bars FIRST-LAST within 1-{maximum}.')
    return list(value)


def _tracks(value, project):
    known = [track['id'] for track in project.tracks]
    if value is None:
        return known
    if isinstance(value, str):
        value = value.split(',')
    if not isinstance(value, (list, tuple)) or not value or any(not isinstance(item, str) for item in value):
        raise BalagError('Tracks must be a nonempty CSV string or list of track IDs.')
    selected = [item.strip().removeprefix('track:') for item in value]
    if len(set(selected)) != len(selected) or any(item not in known for item in selected):
        raise BalagError('Choose distinct existing track IDs for the context query.')
    return [name for name in known if name in selected]


def _text(value, label, maximum=4096):
    if not isinstance(value, str) or not value or len(value.encode()) > maximum or '\x00' in value:
        raise BalagError(f'{label} must be bounded nonempty text.')
    return value


def _scope(value, project, *, allow_alias=False):
    allowed = {'tracks', 'bars', 'pattern'} | ({'alias'} if allow_alias else set())
    if not isinstance(value, dict) or not value or value.keys() - allowed:
        raise BalagError('Annotation scopes use tracks, bars and/or pattern.')
    result = {}
    if 'tracks' in value:
        if not isinstance(value['tracks'], list):
            raise BalagError('Annotation scope tracks must be a list.')
        result['tracks'] = _tracks(value['tracks'], project)
    if 'bars' in value:
        result['bars'] = _bars(value['bars'], project.config['bars'])
    if 'pattern' in value:
        pattern = value['pattern']
        if not isinstance(pattern, str) or pattern not in project.patterns:
            raise BalagError('Annotation scope names an unknown pattern.')
        first, last = result.get('bars', [1, project.config['bars']])
        tracks = result.get('tracks', [track['id'] for track in project.tracks])
        if not any(track['id'] in tracks and region['pattern'] == pattern
                   and region['bars'][0] <= last and region['bars'][1] >= first
                   for track in project.tracks for region in track['regions']):
            raise BalagError('Annotation pattern does not occur within its track/bar scope.')
        result['pattern'] = pattern
    if 'alias' in value:
        result['alias'] = _text(value['alias'], 'Alias reference', 64)
    return result


def validate_annotations(value, project):
    """Validate optional context.json independently of renderer input validation.

    Relationships' preparation/continuation may name an alias/section or an
    explicit scope. Evidence references are inert safe relative paths, never read.
    """
    if (not isinstance(project, Project) or not isinstance(value, dict)
            or value.keys() - {'version', 'sections', 'aliases', 'relationships', 'claims'}
            or type(value.get('version')) is not int or value['version'] != 1):
        raise BalagError('context.json requires version=1 and known typed context fields.')
    result = {'version': 1, 'sections': [], 'aliases': {}, 'relationships': [], 'claims': []}
    sections = value.get('sections', [])
    if not isinstance(sections, list) or len(sections) > 256:
        raise BalagError('Context sections must be a list of at most 256 entries.')
    ids = set()
    for section in sections:
        if (not isinstance(section, dict) or section.keys() - {'id', 'name', 'bars', 'intent'}
                or not {'id', 'name', 'bars'} <= section.keys()
                or not isinstance(section['id'], str) or not _ID.fullmatch(section['id']) or section['id'] in ids):
            raise BalagError('Context sections require distinct stable IDs, names and bar ranges.')
        ids.add(section['id'])
        row = {'id': section['id'], 'name': _text(section['name'], 'Section name', 512),
               'bars': _bars(section['bars'], project.config['bars'])}
        if 'intent' in section:
            row['intent'] = _text(section['intent'], 'Section intent')
        result['sections'].append(row)
    aliases = value.get('aliases', {})
    if not isinstance(aliases, dict) or len(aliases) > 512:
        raise BalagError('Context aliases must be a bounded object.')
    for name, scope in aliases.items():
        if not isinstance(name, str) or not _ID.fullmatch(name) or name in ids:
            raise BalagError('Aliases require distinct stable names, separate from section IDs.')
        result['aliases'][name] = _scope(scope, project)
    relationships = value.get('relationships', [])
    if not isinstance(relationships, list) or len(relationships) > 512:
        raise BalagError('Context relationships must be a bounded list.')
    relationship_ids = set()
    for relationship in relationships:
        fields = {'id', 'kind', 'bars', 'tracks', 'intent'}
        if (not isinstance(relationship, dict) or not fields <= relationship.keys()
                or relationship.keys() - (fields | {'preparation', 'continuation'})
                or not isinstance(relationship['id'], str) or not _ID.fullmatch(relationship['id'])
                or relationship['id'] in relationship_ids):
            raise BalagError('Relationships require distinct IDs, kind, bars, tracks and intent.')
        relationship_ids.add(relationship['id'])
        row = {'id': relationship['id'], 'kind': _text(relationship['kind'], 'Relationship kind', 64),
               **_scope({key: relationship[key] for key in ('bars', 'tracks')}, project),
               'intent': _text(relationship['intent'], 'Relationship intent')}
        for field in ('preparation', 'continuation'):
            if field not in relationship:
                continue
            ref = relationship[field]
            if isinstance(ref, str):
                if ref not in result['aliases'] and ref not in ids:
                    raise BalagError('Relationship endpoint names an unknown alias or section.')
                row[field] = ref
            else:
                row[field] = _scope(ref, project)
        result['relationships'].append(row)
    claims = value.get('claims', [])
    if not isinstance(claims, list) or len(claims) > 512:
        raise BalagError('Context claims must be a bounded list.')
    for claim in claims:
        if (not isinstance(claim, dict) or not {'kind', 'text'} <= claim.keys()
                or claim.keys() - {'kind', 'text', 'source_id', 'render_id', 'evidence_ref'}
                or claim['kind'] not in ('intent', 'source_fact', 'measured_audio', 'human_feedback')):
            raise BalagError('Use a typed intent/source_fact/measured_audio/human_feedback claim.')
        row = {'kind': claim['kind'], 'text': _text(claim['text'], 'Claim text')}
        required = {'source_id'} if claim['kind'] == 'source_fact' else (
            {'source_id', 'render_id', 'evidence_ref'} if claim['kind'] in ('measured_audio', 'human_feedback') else set())
        if not required <= claim.keys():
            raise BalagError('Evidence claims require exact source/render bindings and an evidence reference.')
        for field in ('source_id', 'render_id'):
            if field in claim:
                if not isinstance(claim[field], str) or not _HASH.fullmatch(claim[field]):
                    raise BalagError('Claim source/render IDs must be exact 64-character hashes.')
                row[field] = claim[field]
        if 'evidence_ref' in claim:
            name = _text(claim['evidence_ref'], 'Evidence reference', 1024)
            path = PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or '\\' in name or path.as_posix() != name or name == '.':
                raise BalagError('Evidence references must be inert relative POSIX paths without traversal.')
            row['evidence_ref'] = name
        result['claims'].append(row)
    if len(json_bytes(result)) > MAX_CONTEXT_BYTES:
        raise BalagError('Normalized context annotations exceed 1 MiB.')
    return result


def annotation_schema():
    """Structural schema; reference existence and scope ordering require a Project."""
    text = {'type': 'string', 'minLength': 1, 'maxLength': 4096}
    identifier = {'type': 'string', 'pattern': '^[a-z][a-z0-9_-]{0,63}$'}
    hashes = {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}
    bars = {'type': 'array', 'minItems': 2, 'maxItems': 2,
            'items': {'type': 'integer', 'minimum': 1, 'maximum': 256}}
    tracks = {'type': 'array', 'minItems': 1, 'maxItems': 32, 'uniqueItems': True, 'items': identifier}
    scope = {'type': 'object', 'minProperties': 1, 'additionalProperties': False,
             'properties': {'tracks': tracks, 'bars': bars, 'pattern': identifier}}
    endpoint = {'oneOf': [identifier, {'$ref': '#/$defs/scope'}]}
    section = {'type': 'object', 'required': ['id', 'name', 'bars'], 'additionalProperties': False,
               'properties': {'id': identifier, 'name': {**text, 'maxLength': 512}, 'bars': bars, 'intent': text}}
    relation = {'type': 'object', 'required': ['id', 'kind', 'bars', 'tracks', 'intent'],
                'additionalProperties': False, 'properties': {'id': identifier, 'kind': {**text, 'maxLength': 64},
                    'bars': bars, 'tracks': tracks, 'intent': text, 'preparation': endpoint, 'continuation': endpoint}}
    claims = []
    for kind in ('intent', 'source_fact', 'measured_audio', 'human_feedback'):
        required = ['kind', 'text']
        if kind != 'intent':
            required += ['source_id']
        if kind in ('measured_audio', 'human_feedback'):
            required += ['render_id', 'evidence_ref']
        claims.append({'type': 'object', 'required': required, 'additionalProperties': False,
                       'properties': {'kind': {'const': kind}, 'text': text, 'source_id': hashes,
                           'render_id': hashes, 'evidence_ref': {'type': 'string', 'minLength': 1,
                               'maxLength': 1024, 'description': 'Inert normalized relative POSIX path; never executed or automatically read.'}}})
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema',
            'title': 'balag context sidecar v1', 'type': 'object', 'required': ['version'],
            'additionalProperties': False, '$defs': {'scope': scope}, 'properties': {
                'version': {'type': 'integer', 'const': 1},
                'sections': {'type': 'array', 'maxItems': 256, 'items': section},
                'aliases': {'type': 'object', 'maxProperties': 512, 'propertyNames': identifier,
                            'additionalProperties': {'$ref': '#/$defs/scope'}},
                'relationships': {'type': 'array', 'maxItems': 512, 'items': relation},
                'claims': {'type': 'array', 'maxItems': 512, 'items': {'oneOf': claims}}}}


def _fraction(value):
    return Fraction(str(value))


def _lane(points, coordinate):
    if coordinate <= _fraction(points[0][0]):
        return _fraction(points[0][1])
    for (a, av), (b, bv) in zip(points, points[1:]):
        if coordinate <= _fraction(b):
            return _fraction(av) + (_fraction(bv) - _fraction(av)) * (coordinate - _fraction(a)) / (_fraction(b) - _fraction(a))
    return _fraction(points[-1][1])


def _pair(value):
    return [value.numerator, value.denominator]


def iter_event_rows(project, *, bars=None, tracks=None, include_derived=False):
    """Exact source note rows, including dry-envelope overlaps into a selected range.

    anchor/track/offset_qn are stable across an earlier insertion on that track;
    source_ref preserves the renderer's ordinal address. Shared effects require
    full project history and are not represented as independent note tails.
    """
    bounds = _bars(bars, project.config['bars'])
    selected = _tracks(tracks, project)
    beats = project.config['beats_per_bar']
    first, last = Fraction((bounds[0] - 1) * beats), Fraction(bounds[1] * beats)
    if project.config['schema_version'] >= 15:
        from .source15 import context_rows
        yield from context_rows(project, bounds, selected, include_derived)
        return
    tempo = _fraction(project.config['tempo'])

    def voice(track):
        patch = project.instruments[track['instrument']]
        for region in sorted(track['regions'], key=lambda row: row['bars']):
            hits = parse(project.patterns[region['pattern']])
            for bar in range(region['bars'][0], min(region['bars'][1], bounds[1]) + 1):
                for index, hit in enumerate(hits):
                    onset, duration = ((bar - 1) + hit.offset) * beats, hit.length * beats
                    coordinate = Fraction(bar) + hit.offset
                    params = {name: spec['default'] for name, spec in patch.get('parameters', {}).items()}
                    params.update(track.get('parameters', {}))
                    for name, lane in track.get('parameter_automation', {}).items():
                        params[name] = float(_lane(lane, coordinate))
                    envelope = patch['envelope']
                    if project.config['schema_version'] >= 9:
                        from .expression9 import amplitude_envelope
                        envelope = amplitude_envelope(patch)
                    def captured(name):
                        value = envelope[name]
                        return _fraction(params[value.removeprefix('$param:')]) if isinstance(value, str) else _fraction(value)
                    adsr = envelope.get('type') in ('adsr', 'circuit_rc')
                    segment = envelope.get('type') == 'segments'
                    if envelope.get('type') == 'circuit_rc':
                        from .expression9 import release_seconds
                        if project.config['schema_version'] >= 20 and 'circuit_variation' in patch:
                            from .circuit_variation import release_bound
                            release = release_bound(patch,sample_rate=project.config['sample_rate'],oversample=patch['quality']['oversample'])
                        else:
                            release = release_seconds(envelope)
                        dry_end = onset + duration + _fraction(release)*tempo/60
                    elif segment:
                        adsr = envelope['gate'] == 'note'
                        from .expression9 import release_seconds
                        dry_end = onset + ((duration + _fraction(release_seconds(envelope)) * tempo / 60) if adsr
                            else _fraction(sum(envelope['seconds'])) * tempo / 60)
                    else:
                        dry_end = onset + (duration + captured('release') * tempo / 60 if adsr
                                           else (captured('attack') + captured('decay')) * tempo / 60)
                    delay = sum(_fraction(effect['time_beats']) * effect['taps']
                                for effect in track.get('effects', []) if effect['op'] == 'delay')
                    end = dry_end + delay
                    if onset >= last or end <= first:
                        continue
                    gain = _fraction(track.get('gain_db', -12)) + _fraction(region.get('gain_db', 0))
                    if track.get('gain_automation'):
                        gain += _lane(track['gain_automation'], coordinate)
                    row = {'anchor': f'note:{track["id"]}:{onset.numerator}/{onset.denominator}',
                           'track': track['id'], 'instrument': track['instrument'], 'bar': bar,
                           'pattern': region['pattern'], 'token': hit.token,
                           'offset_qn': _pair(onset), 'duration_qn': _pair(duration),
                           'source_ref': f'track:{track["id"]}/bar:{bar}/hit:{index}',
                           'gain_db': float(gain), 'pan': track.get('pan', 0),
                           'estimated_end_qn': _pair(end),
                           'overlap': ('onset_in_range' if onset >= first else 'held_from_before'
                                       if adsr and onset + duration > first else 'tail_from_before'),
                           'estimate': 'gate_plus_captured_release' if adsr else 'captured_attack_plus_decay'}
                    if params:
                        row['parameters'] = params
                    if project.config['schema_version'] >= 9:
                        row['touch'] = getattr(hit, 'touch', region.get('touch', track.get('touch', 1)))
                        if segment:
                            row['estimate'] = 'gate_plus_segment_release' if adsr else 'one_shot_segments'
                    if delay:
                        row['finite_insert_tail_qn'] = _pair(delay)
                    if include_derived:
                        pitch = None if hit.token == 'x' else midi(hit.token)
                        row['derived'] = {'offset_seconds': float(onset * 60 / tempo),
                            'duration_seconds': float(duration * 60 / tempo),
                            'offset_frame': round(onset * 60 / tempo * project.config['sample_rate']),
                            'duration_frames': round(duration * 60 / tempo * project.config['sample_rate']),
                            'midi': pitch, 'frequency_hz': track.get('frequency', 110) if pitch is None
                                else 440 * 2 ** ((pitch - 69) / 12)}
                    yield row

    streams = [voice(track) for track in project.tracks if track['id'] in selected]
    def key(row):
        return Fraction(*row['offset_qn']), row['track']
    for count, row in enumerate(heapq.merge(*streams, key=key), 1):
        if count > MAX_EVENTS:
            raise BalagError('Context expansion exceeds 100000 notes.')
        yield row


class _MetadataReader:
    """Validate/skip legacy expanded JSON without materializing its event array."""

    def __init__(self, source):
        self.source, self.buffer, self.position = source, '', 0
        self.decoder = codecs.getincrementaldecoder('utf-8')()
        self.hasher, self.bytes, self.eof = hashlib.sha256(), 0, False

    def peek(self):
        while self.position == len(self.buffer) and not self.eof:
            raw = self.source.read(8192)
            self.hasher.update(raw)
            self.bytes += len(raw)
            if self.bytes > MAX_COMPOSITION_BYTES:
                raise BalagError('Legacy composition metadata exceeds 64 MiB.')
            self.eof = not raw
            self.buffer, self.position = self.decoder.decode(raw, final=self.eof), 0
        return self.buffer[self.position] if self.position < len(self.buffer) else ''

    def take(self, out=None):
        char = self.peek()
        if not char:
            raise BalagError('Truncated legacy composition JSON.')
        self.position += 1
        if out is not None:
            out.append(char)
            if len(out) > MAX_CONTEXT_BYTES:
                raise BalagError('A selected legacy metadata field exceeds 1 MiB.')
        return char

    def whitespace(self, out=None):
        while self.peek() and self.peek() in ' \t\r\n':
            self.take(out)

    def string(self, out=None, *, key=False):
        own = [] if key else out
        if self.take(own) != '"':
            raise BalagError('Invalid legacy composition JSON string.')
        escaped = False
        while True:
            char = self.take(own)
            if not escaped and char == '"':
                break
            if ord(char) < 32:
                raise BalagError('Invalid JSON string control character.')
            if escaped:
                if char == 'u':
                    if any(self.take(own) not in '0123456789abcdefABCDEF' for _ in range(4)):
                        raise BalagError('Invalid JSON unicode escape.')
                elif char not in '"\\/bfnrt':
                    raise BalagError('Invalid JSON string escape.')
            if not escaped and char == '\\':
                escaped = True
            else:
                escaped = False
        if key:
            if len(own) > 4096:
                raise BalagError('Legacy metadata key is too long.')
            return _json(''.join(own))
        return None

    def value(self, out=None, depth=0):
        if depth > 64:
            raise BalagError('Legacy metadata JSON nesting exceeds 64 levels.')
        self.whitespace(out)
        char = self.peek()
        if char == '"':
            self.string(out)
        elif char in ('{', '['):
            end = '}' if self.take(out) == '{' else ']'
            self.whitespace(out)
            if self.peek() == end:
                self.take(out)
                return
            while True:
                if end == '}':
                    self.string(out)
                    self.whitespace(out)
                    if self.take(out) != ':':
                        raise BalagError('Invalid legacy metadata object.')
                self.value(out, depth + 1)
                self.whitespace(out)
                separator = self.take(out)
                if separator == end:
                    break
                if separator != ',':
                    raise BalagError('Invalid legacy metadata JSON separator.')
                self.whitespace(out)
        else:
            atom = []
            while self.peek() and self.peek() not in ' \t\r\n,]}':
                atom.append(self.take(out))
                if len(atom) > 256:
                    raise BalagError('Legacy metadata scalar exceeds its bound.')
            parsed = _json(''.join(atom))
            if isinstance(parsed, (dict, list, str)):
                raise BalagError('Invalid legacy metadata scalar.')


def _legacy_metadata(root):
    path = root / 'composition.json'
    if not path.exists() and not path.is_symlink():
        return {}, None
    selected = {'form', 'sections', 'palette', 'voices', 'motifs', 'technical_windows',
                'technical_targets', 'composition_id', 'original_composition_id', 'generator', 'version'}
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, 'rb') as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_COMPOSITION_BYTES:
                raise BalagError('Legacy composition must be a bounded regular JSON file.')
            reader, values, keys = _MetadataReader(source), {}, set()
            reader.whitespace()
            if reader.take() != '{':
                raise BalagError('Composition metadata must be a JSON object.')
            reader.whitespace()
            while reader.peek() != '}':
                key = reader.string(key=True)
                if key in keys or len(keys) >= 4096:
                    raise BalagError('Duplicate or excessive composition metadata fields.')
                keys.add(key)
                reader.whitespace()
                if reader.take() != ':':
                    raise BalagError('Invalid composition metadata object.')
                capture = [] if key in selected else None
                reader.value(capture)
                if capture is not None:
                    values[key] = _json(''.join(capture))
                reader.whitespace()
                if reader.peek() == '}':
                    break
                if reader.take() != ',':
                    raise BalagError('Invalid composition metadata separator.')
                reader.whitespace()
                if reader.peek() == '}':
                    raise BalagError('Trailing comma in composition metadata.')
            reader.take()
            reader.whitespace()
            if reader.peek():
                raise BalagError('Extra data after composition metadata.')
            after, named = os.fstat(source.fileno()), os.stat(path, follow_symlinks=False)
            for field in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns', 'st_nlink'):
                if getattr(before, field) != getattr(after, field) or getattr(before, field) != getattr(named, field):
                    raise BalagError('Composition metadata changed while reading.')
            return values, reader.hasher.hexdigest()
    except (OSError, UnicodeError) as error:
        raise BalagError('Cannot inspect bounded legacy composition metadata.') from error


def _working(directory, annotations):
    project, sources = _source_snapshot(directory)
    legacy, legacy_sha = _legacy_metadata(project.root)
    path = Path(annotations) if annotations is not None and not isinstance(annotations, dict) else project.root / 'context.json'
    annotation_sha = None
    if isinstance(annotations, dict):
        context = validate_annotations(annotations, project)
    elif annotations is not None or path.exists() or path.is_symlink():
        raw = _read(path, MAX_CONTEXT_BYTES)
        context, annotation_sha = validate_annotations(_json(raw), project), hashlib.sha256(raw).hexdigest()
    else:
        context = validate_annotations({'version': 1}, project)
    roles = {}
    palette = legacy.get('palette', {})
    if isinstance(palette, dict) and isinstance(palette.get('tracks'), dict):
        for name, row in palette['tracks'].items():
            if isinstance(row, dict) and isinstance(row.get('role'), str):
                roles[name] = row['role'][:128]
    form = []
    legacy_form = legacy.get('form', legacy.get('sections', []))
    if not isinstance(legacy_form, list):
        raise BalagError('Legacy form must be a bounded list of section records.')
    for index, row in enumerate(legacy_form):
        if index >= 256:
            raise BalagError('Legacy form exceeds 256 sections.')
        if not isinstance(row, dict) or 'bars' not in row:
            continue
        name = row.get('name', f'Section {index + 1}')
        name = _text(name, 'Legacy section name', 512)
        form.append({'id': f'section-{index + 1}', 'name': name,
                     'bars': _bars(row['bars'], project.config['bars']),
                     **({'intent': _text(row['intent'], 'Legacy section intent')} if row.get('intent') else {})})
    summary = {'form': form, 'roles': roles}
    for name in ('motifs', 'technical_windows', 'technical_targets', 'composition_id', 'original_composition_id', 'generator', 'version'):
        if name in legacy:
            summary[name] = legacy[name]
    ids = {'source_id': project.identity, 'music_id': music_identity(project),
           'context_id': digest({'contract': CONTRACT, 'title': project.config.get('title'),
                                 'annotations': context, 'legacy': summary})}
    provenance = {'source_files_sha256': {name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()},
                  'composition_json_sha256': legacy_sha, 'annotations_json_sha256': annotation_sha}
    return project, sources, summary, context, ids, provenance


def _claim(claim, ids):
    row = dict(claim)
    source = claim.get('source_id')
    stale = source is not None and source not in (ids['source_id'], ids['music_id'])
    row.update(stale=stale, binding_status='stale_source' if stale else
               'declared_intent' if claim['kind'] == 'intent' else 'source_bound_claim',
               evidence_status='reference_not_loaded' if 'evidence_ref' in claim else 'not_applicable')
    if 'render_id' in claim:
        row['render_status'] = 'unverified_reference'
    return row


def _history(project):
    return {'independent_crop': False, 'required_processing': 'full_project_before_crop',
            'note_selection': 'dry_captured_envelopes_and_finite_track_delay_bounds',
            'shared_buses': [bus['id'] for bus in project.config.get('buses', [])],
            'uncertainty': ['Envelope ends are source estimates, not measured audibility.',
                'Sample playback may end earlier; no sample audio is read.',
                'Shared returns and filter state can carry earlier history beyond selected note rows.']}


def _overlaps(scope, bounds, tracks):
    first, last = scope.get('bars', bounds)
    return first <= bounds[1] and last >= bounds[0] and bool(set(scope.get('tracks', tracks)) & set(tracks))


def _items(project, legacy, context, ids, bounds, tracks, detail):
    if detail == 'notes':
        for row in iter_event_rows(project, bars=bounds, tracks=tracks):
            yield {'kind': 'note', **row}
    elif detail == 'overview':
        yield {'kind': 'piece', 'title': project.config.get('title', 'Untitled'),
               'bars': project.config['bars'], 'tempo_bpm': project.config['tempo'],
               'beats_per_bar': project.config['beats_per_bar'], 'sample_rate_hz': project.config['sample_rate'],
               'source_schema_version': project.config['schema_version'],
               **({'musical_time': project.musical_time.resolved(), 'duration_seconds': project.duration_seconds} if project.config['schema_version'] >= 15 else {}),
               **{key: legacy[key] for key in ('motifs', 'technical_windows', 'technical_targets') if key in legacy}}
        for section in context['sections'] or legacy['form']:
            if _overlaps(section, bounds, tracks):
                yield {'kind': 'section', **section}
        for track in project.tracks:
            if track['id'] not in tracks:
                continue
            patch = project.instruments[track['instrument']]
            row = {'kind': 'voice', 'id': track['id'], 'alias': 'voice:' + track['id'],
                   'instrument': track['instrument'], 'role': legacy['roles'].get(track['id'], 'unspecified'),
                   'envelope': patch['envelope'], 'envelope_time_unit': 'seconds',
                   'parameters': patch.get('parameters', {}), 'modulations': patch.get('modulations', []),
                   'region_count': len(track['regions']),
                   **({'literal_note_count': len(track.get('notes', [])), 'phrase_count': len(track.get('phrases', []))} if project.config['schema_version'] >= 15 else {}), 'gain_db': track.get('gain_db', -12), 'pan': track.get('pan', 0)}
            if project.config['schema_version'] >= 9:
                from .expression9 import specs
                row['expressive_controls'] = specs(patch, project.config['tempo'])
                if project.config['schema_version'] >= 15:
                    from .source15 import expression_specs, legacy_modulation_specs
                    row['expressive_controls'] = expression_specs(project, patch)
                    row['modulations'] = legacy_modulation_specs(project, patch)
            if project.config['schema_version'] >= 10 and 'operators' in patch:
                from .operators10 import specs as operator_specs
                row['operator_synthesis'] = operator_specs(patch)
            if project.config['schema_version'] >= 11 and ('excitation' in patch or patch.get('body_processors')):
                from .resonance11 import specs as resonance_specs
                row['resonance'] = resonance_specs(patch)
            if project.config['schema_version'] >= 12 and ('spectrum' in patch or patch.get('wave_processors')):
                from .waveforms12 import specs as waveform_specs
                row['waveform'] = waveform_specs(patch)
            if project.config['schema_version'] >= 13 and 'granular' in patch:
                from .granular13 import specs as granular_specs
                row['granular'] = granular_specs(patch)
            yield row
    else:
        if project.config['schema_version'] >= 14:
            from .production14 import detector_graph
            yield {'kind':'mix','stage':'detectors',**detector_graph(project)}
        if project.config['schema_version'] >= 23:
            from .ir_assets23 import project_bindings
            for asset_id,descriptors in project_bindings(project).items():
                yield {'kind':'mix','stage':'owned_ir','asset_id':asset_id,'instances':descriptors}
        yield {'kind': 'mix', 'stage': 'master', 'gain_db': project.config['master_gain_db'],
               'gain_automation': project.config.get('master_gain_automation', []),
               'effects': project.config.get('master_effects', []),
               'units': {'gain': 'dB', 'automation_coordinates': 'one_based_bar', 'filter_frequency': 'Hz',
                         'delay_time': 'quarter_note_beats'},
               'stages': ['event_gain_pan', 'track_inserts', 'parallel_sends_and_returns', 'master_gain', 'master_effects']}
        for track in project.tracks:
            if track['id'] in tracks:
                yield {'kind': 'mix', 'stage': 'track', **{key: value for key, value in track.items() if key not in ('regions', 'notes', 'phrases')}}
        for bus in project.config.get('buses', []):
            if any(bus['id'] in track.get('sends', {}) for track in project.tracks if track['id'] in tracks):
                yield {'kind': 'mix', 'stage': 'shared_return', **bus}
    for alias, scope in context['aliases'].items():
        if _overlaps(scope, bounds, tracks):
            yield {'kind': 'alias', 'id': alias, **scope}
    for relation in context['relationships']:
        if _overlaps(relation, bounds, tracks):
            yield {'kind': 'relationship', **relation}
    for claim in context['claims']:
        yield {'kind': 'claim', 'claim': _claim(claim, ids)}


def _token(value):
    return base64.urlsafe_b64encode(json_bytes(value)).decode().rstrip('=')


def _position(cursor, query_id):
    if cursor is None:
        return 0
    try:
        if not isinstance(cursor, str) or len(cursor) > 4096:
            raise ValueError('bad cursor size')
        value = _json(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
        if (not isinstance(value, dict) or set(value) != {'contract', 'query_id', 'offset'}
                or value['contract'] != CONTRACT or value['query_id'] != query_id
                or type(value['offset']) is not int or not 0 <= value['offset'] <= MAX_EVENTS + 4096):
            raise ValueError('stale cursor')
        return value['offset']
    except (ValueError, BalagError) as error:
        raise BalagError('Cursor is invalid or stale; restart the same source/context query without it.') from error


def query_context(directory, *, bars=None, tracks=None, detail='overview', max_bytes=12000,
                  cursor=None, annotations=None):
    """Return a valid, byte-bounded page; a continuation is bound to source/query/context."""
    if detail not in ('overview', 'notes', 'mix'):
        raise BalagError('Context detail must be overview, notes or mix.')
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_QUERY_BYTES:
        raise BalagError('Context max_bytes must be an integer within 1..1048576.')
    project, _, legacy, context, ids, _ = _working(directory, annotations)
    bounds, selected = _bars(bars, project.config['bars']), _tracks(tracks, project)
    query = {'bars': bounds, 'tracks': selected, 'detail': detail}
    query_id = digest({'contract': CONTRACT, **ids, 'query': query})
    offset = _position(cursor, query_id)
    result = {'schema_version': 1, 'contract': CONTRACT, **ids, 'query': query,
              'history': _history(project), 'items': [], 'truncated': False, 'cursor': None}
    iterator = iter(_items(project, legacy, context, ids, bounds, selected, detail))
    for _ in range(offset):
        if next(iterator, None) is None:
            raise BalagError('Cursor offset exceeds this context query.')
    current = next(iterator, None)
    while current is not None:
        following = next(iterator, None)
        next_offset = offset + len(result['items']) + 1
        candidate = {**result, 'items': [*result['items'], current], 'truncated': following is not None,
                     'cursor': _token({'contract': CONTRACT, 'query_id': query_id, 'offset': next_offset})
                               if following is not None else None}
        size = len(json_bytes(candidate))
        if size > max_bytes:
            if not result['items']:
                raise BalagError(f'Increase max_bytes to at least {size} for the next context item.')
            result.update(truncated=True, cursor=_token({'contract': CONTRACT, 'query_id': query_id,
                                                       'offset': offset + len(result['items'])}))
            break
        result = candidate
        current = following
    if len(json_bytes(result)) > max_bytes:
        raise BalagError(f'Increase max_bytes to at least {len(json_bytes(result))} for JSON framing.')
    return result


def export_bundle(directory, output, *, annotations=None):
    """Write a new source/context bundle, streaming expanded events to JSONL.

    The single-writer publisher stages next to its destination, verifies hashes,
    and renames only after every file is complete. Existing outputs are refused.
    """
    from .authoring import _directory as real_directory, _publish_new
    project, sources, legacy, context, ids, provenance = _working(directory, annotations)
    output = Path(os.path.abspath(output))
    if output.exists() or output.is_symlink():
        raise BalagError('Bundle output already exists; choose a new directory.')
    for ancestor in (output.parent, *output.parent.parents):
        if ancestor.is_symlink():
            raise BalagError('Bundle destination ancestors must be real directories, without symbolic links.')
    output.parent.mkdir(parents=True, exist_ok=True)
    parent = real_directory(output.parent)
    output = parent / output.name
    stage = Path(tempfile.mkdtemp(prefix='.balag-source-bundle-', dir=parent))
    maximum, written, inventory = 128 * 1024 * 1024, 0, {}

    def write(name, chunks):
        nonlocal written
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        checksum, size = hashlib.sha256(), 0
        with target.open('xb') as destination:
            os.chmod(target, 0o600)
            for chunk in chunks:
                size += len(chunk)
                written += len(chunk)
                if written > maximum:
                    raise BalagError('Expanded source bundle exceeds its 128 MiB byte bound.')
                destination.write(chunk)
                checksum.update(chunk)
            destination.flush()
            os.fsync(destination.fileno())
        inventory[name] = {'bytes': size, 'sha256': checksum.hexdigest()}

    try:
        for name, raw in sources.items():
            write('source/' + name, (raw,))
        write('context.json', (json_bytes(context),))
        overview = {'schema_version': 1, 'contract': CONTRACT, **ids,
                    'history': _history(project), 'items': list(_items(project, legacy, context, ids,
                        [1, project.config['bars']], _tracks(None, project), 'overview'))}
        raw = json_bytes(overview)
        if len(raw) > 2 * MAX_CONTEXT_BYTES:
            raise BalagError('Bundle overview exceeds its 2 MiB bound.')
        write('overview.json', (raw,))
        count = 0
        def event_chunks():
            nonlocal count
            for row in iter_event_rows(project):
                count += 1
                yield json_bytes({'kind': 'note', **row})
        write('events.jsonl', event_chunks())
        manifest = {'schema_version': 1, 'contract': 'balag-source-bundle-v1', **ids,
                    'event_contract': CONTRACT, 'event_count': count, 'files': inventory,
                    'provenance': provenance,
                    'identity_scope': 'Declared musical inputs, context annotations, and exported file bytes are separate identities.',
                    'limitations': ['events.jsonl is derived source context, not a renderer input.',
                        'No acoustic measurements or evidence-file verification occurred.']}
        manifest['bundle_id'] = digest(manifest)
        manifest_raw = json_bytes(manifest)
        if len(manifest_raw) > MAX_CONTEXT_BYTES:
            raise BalagError('Bundle manifest exceeds its 1 MiB bound.')
        target = stage / 'manifest.json'
        with target.open('xb') as destination:
            os.chmod(target, 0o600)
            destination.write(manifest_raw)
            destination.flush()
            os.fsync(destination.fileno())
        if output.exists() or output.is_symlink():
            raise BalagError('Bundle destination appeared during publication; choose a new directory.')
        _publish_new(stage, output)
        return {'schema_version': 1, **ids, 'bundle_id': manifest['bundle_id'],
                'files': len(inventory) + 1, 'events': count, 'output': str(output)}
    finally:
        if stage.exists():
            shutil.rmtree(stage)
