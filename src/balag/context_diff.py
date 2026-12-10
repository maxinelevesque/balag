"""Bounded musical source differences, independent of audio and hit ordinals."""
import copy
from fractions import Fraction
import json
import math

from .bounded_io import read_json
from .errors import BalagError
from .notation import midi, parse
from .project import digest


def _read_json(path):
    if path.is_symlink():
        raise BalagError('Context metadata cannot be a symlink.')
    if not path.exists():
        return {}
    return read_json(path, 8 * 1024 * 1024)


def _load(directory):
    # Diff exactly the bounded bytes that were inspected, never a later reread.
    from .context import _source_snapshot
    project, _ = _source_snapshot(directory)
    return project


def _bounds(value, maximum):
    if value is None:
        return 1, maximum
    if isinstance(value, str):
        pieces = value.split('-')
        if len(pieces) != 2 or not all(piece.isdigit() for piece in pieces):
            raise BalagError('Bars must use inclusive FIRST-LAST.')
        value = [int(piece) for piece in pieces]
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or any(type(v) is not int for v in value) or not 1 <= value[0] <= value[1] <= maximum):
        raise BalagError('Bars must be an inclusive range inside the projects.')
    return tuple(value)


def _tracks(value, available):
    if value is None:
        return available
    values = value.split(',') if isinstance(value, str) else value
    if not isinstance(values, (list, tuple)) or not values or not all(isinstance(v, str) for v in values):
        raise BalagError('Tracks must be a nonempty list or comma-separated IDs.')
    selected = {v.removeprefix('track:').strip() for v in values}
    if not selected <= available:
        raise BalagError('Unknown source-diff track IDs: ' + ', '.join(sorted(selected - available)))
    return selected


def _rows(project, bounds, tracks):
    if project.config['schema_version'] >= 15:
        result = {}
        for event in project.events():
            if event.track not in tracks or not bounds[0] <= event.bar <= bounds[1]:
                continue
            result[(event.track, Fraction(0), event.id)] = {
                'track': event.track, 'bar': event.bar, 'at_qn': list(event.score_at_q),
                'duration_qn': list(event.score_gate_q),
                'pitch': None if event.source_token == 'x' else midi(event.source_token),
                'token': event.source_token, 'frequency': event.frequency,
                'instrument': event.instrument, 'gain_db': 20 * math.log10(event.amplitude),
                'pan': event.pan, 'parameters': event.parameters, 'seed': event.seed,
                'source_ref': event.id, 'touch': event.touch,
                'performance': {'at_q': list(event.performed_at_q), 'gate_q': list(event.performed_gate_q),
                                'onset_seconds': event.onset_seconds, 'end_seconds': event.end_seconds,
                                'voice_id': event.voice_id, 'voice_gate_off_seconds': event.voice_gate_off_seconds,
                                'attack_expected': event.attack_expected, 'connection': event.connection}}
            if hasattr(event,'sounding_slices'):
                result[(event.track,Fraction(0),event.id)]['performance'].update(
                    sounding_slices=list(event.sounding_slices),allocation=event.allocation,
                    actual_attack_seconds=list(event.actual_attack_seconds))
        return result
    resolved = {event.id: event for event in project.events()}
    beats = project.config['beats_per_bar']
    result = {}
    for track in project.tracks:
        if track['id'] not in tracks:
            continue
        for region in track['regions']:
            for bar in range(max(bounds[0], region['bars'][0]), min(bounds[1], region['bars'][1]) + 1):
                for index, hit in enumerate(parse(project.patterns[region['pattern']])):
                    onset = (Fraction(bar - 1) + hit.offset) * beats
                    source_ref = f"track:{track['id']}/bar:{bar}/hit:{index}"
                    event = resolved[source_ref]
                    key = (track['id'], onset)
                    if key in result:
                        raise BalagError('Ambiguous simultaneous source-diff anchor.')
                    result[key] = {'track': track['id'], 'bar': bar,
                        'at_qn': [onset.numerator, onset.denominator],
                        'duration_qn': [(hit.length * beats).numerator, (hit.length * beats).denominator],
                        'pitch': None if hit.token == 'x' else midi(hit.token), 'token': hit.token,
                        'frequency': event.frequency, 'instrument': event.instrument,
                        'gain_db': 20 * math.log10(event.amplitude), 'pan': event.pan,
                        'parameters': event.parameters, 'seed': event.seed, 'source_ref': source_ref}
                    if project.config['schema_version'] >= 9:
                        result[key]['touch'] = event.touch
    return result


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode()


def _bounded(report, changes, maximum):
    if type(maximum) is not int or not 512 <= maximum <= 1024 * 1024:
        raise BalagError('max_bytes must be between512 and1048576.')
    report.update(changes=[], truncated=bool(changes), omitted_changes=len(changes))
    if len(_json_bytes(report)) > maximum:
        raise BalagError('Budget cannot fit the diff summary; increase max_bytes or narrow the query.')
    for change in changes:
        report['changes'].append(change)
        report.update(omitted_changes=len(changes) - len(report['changes']),
                      truncated=len(report['changes']) < len(changes))
        if len(_json_bytes(report)) > maximum:
            report['changes'].pop()
            report.update(omitted_changes=len(changes) - len(report['changes']), truncated=True)
            break
    return report


def semantic_diff(before, after, *, bars=None, tracks=None, max_bytes=12000):
    """Compare exact source anchors; report hypotheses/metadata separately from music."""
    from .context import music_identity, validate_annotations

    left, right = _load(before), _load(after)
    available = {track['id'] for project in (left, right) for track in project.tracks}
    selected = _tracks(tracks, available)
    bounds = _bounds(bars, max(left.config['bars'], right.config['bars']))
    rows = [_rows(project, bounds, selected) for project in (left, right)]
    changes, gain_by_track = [], {}
    counts = dict(added=0, removed=0, pitch_changed=0, duration_changed=0,
                  instrument_changed=0, gain_changed=0, parameter_changed=0,
                  pan_changed=0, seed_changed=0, spelling_changed=0)
    expressive = max(left.config['schema_version'], right.config['schema_version']) >= 9
    if expressive:
        counts['touch_changed'] = 0
    performed = max(left.config['schema_version'], right.config['schema_version']) >= 15
    if performed:
        counts.update(onset_changed=0, performance_changed=0)
    def order(key):
        row = rows[1].get(key) or rows[0][key]
        return Fraction(*row['at_qn']), row['track'], row['source_ref']
    keys = sorted(rows[0].keys() | rows[1].keys(), key=order)
    unchanged_notes = 0
    for key in keys:
        old, new = rows[0].get(key), rows[1].get(key)
        current = new or old
        anchor = {k: current[k] for k in ('track', 'bar', 'at_qn')}
        if performed:
            anchor['source_ref'] = current['source_ref']
        if old is None or new is None:
            kind = 'added' if old is None else 'removed'
            counts[kind] += 1
            changes.append({'kind': kind, **anchor, 'note': current})
            continue
        note_same = True
        if performed:
            for field, kind in (('at_qn', 'onset_changed'), ('performance', 'performance_changed')):
                if old.get(field) != new.get(field):
                    counts[kind] += 1
                    changes.append({'kind': kind, **anchor, 'field': field,
                                    'before': old.get(field), 'after': new.get(field)})
                    if field == 'at_qn':
                        note_same = False
        if expressive and old.get('touch', 1) != new.get('touch', 1):
            counts['touch_changed'] += 1
            changes.append({'kind': 'touch_changed', **anchor, 'field': 'touch',
                            'before': old.get('touch', 1), 'after': new.get('touch', 1)})
        for field, kind in (('pitch', 'pitch_changed'), ('duration_qn', 'duration_changed'),
                            ('instrument', 'instrument_changed'), ('parameters', 'parameter_changed'),
                            ('pan', 'pan_changed'), ('seed', 'seed_changed')):
            changed = old[field] != new[field]
            if field == 'pitch' and old['pitch'] is None and new['pitch'] is None:
                changed = old['frequency'] != new['frequency']
            if changed:
                counts[kind] += 1
                shown = 'frequency' if field == 'pitch' and old['pitch'] is None and new['pitch'] is None else field
                changes.append({'kind': kind, **anchor, 'field': shown, 'before': old[shown], 'after': new[shown]})
                if field in ('pitch', 'duration_qn'):
                    note_same = False
        if old['pitch'] == new['pitch'] and old['token'] != new['token']:
            counts['spelling_changed'] += 1
            changes.append({'kind': 'spelling_changed', **anchor, 'before': old['token'], 'after': new['token']})
        delta = new['gain_db'] - old['gain_db']
        if abs(delta) > 1e-9:
            counts['gain_changed'] += 1
            gain_by_track.setdefault(current['track'], []).append(delta)
            changes.append({'kind': 'gain_changed', **anchor, 'delta_db': round(delta, 9)})
        unchanged_notes += note_same
    control_changes = []
    track_maps = [{track['id']: track for track in project.tracks} for project in (left, right)]
    control_fields = ('continuous_parameters', 'parameter_automation', 'gain_automation', 'sends',
                      'send_automation', 'effects', 'gain_db', 'pan', 'instrument', 'frequency', 'parameters')
    if expressive:
        control_fields += ('touch',)
    if performed:
        control_fields += ('phrases',)
    if max(left.config['schema_version'],right.config['schema_version'])>=21:
        control_fields += ('voicing',)
    for name in sorted(selected):
        old, new = track_maps[0].get(name, {}), track_maps[1].get(name, {})
        for field in control_fields:
            if old.get(field) != new.get(field):
                control_changes.append({'kind': 'track_setting_changed', 'track': name, 'field': field,
                                        'before': old.get(field), 'after': new.get(field)})
    changes.extend(control_changes)
    configs = [copy.deepcopy(project.config) for project in (left, right)]
    for config in configs:
        config.pop('title', None)
    global_changes = [name for name in configs[0].keys() | configs[1].keys()
                      if configs[0].get(name) != configs[1].get(name)]
    for name in sorted(global_changes):
        changes.append({'kind': 'global_setting_changed', 'field': name,
                        'before': configs[0].get(name), 'after': configs[1].get(name)})
    patches_changed = sorted(name for name in left.instruments.keys() | right.instruments.keys()
                             if left.instruments.get(name) != right.instruments.get(name))
    for name in patches_changed:
        changes.append({'kind': 'instrument_graph_changed', 'instrument': name})
    annotation_values = []
    contexts = []
    for project in (left, right):
        annotation = _read_json(project.root / 'context.json')
        if annotation:
            annotation = validate_annotations(annotation, project)
        annotation_values.append(annotation)
        composition = _read_json(project.root / 'composition.json')
        contexts.append({key: composition.get(key) for key in ('form', 'harmonic_plan', 'formal_treatment')
                         if key in composition})
    annotations_changed = annotation_values[0] != annotation_values[1]
    if annotations_changed:
        changes.append({'kind': 'annotations_changed',
                        'before_context_id': digest(annotation_values[0]), 'after_context_id': digest(annotation_values[1])})
    harmony_context_changed = contexts[0] != contexts[1]
    if harmony_context_changed:
        changes.append({'kind': 'composition_context_changed',
                        'before_context_id': digest(contexts[0]), 'after_context_id': digest(contexts[1])})
    report = {'schema_version': 1, 'kind': 'musical-source-diff',
        'sources': {label: {'source_id': project.identity, 'music_id': music_identity(project)}
                    for label, project in (('before', left), ('after', right))},
        'query': {'bars': list(bounds), 'tracks': sorted(selected)},
        'summary': {'events': counts, 'unchanged_pitches_and_gates': unchanged_notes,
            'gain_by_track': [{'track': name, 'events': len(values),
                              'delta_db_range': [round(min(values), 9), round(max(values), 9)]}
                             for name, values in sorted(gain_by_track.items())],
            'track_settings_changed': len(control_changes), 'global_fields_changed': sorted(global_changes),
            'instrument_graphs_changed': patches_changed,
            'annotations_changed': annotations_changed, 'composition_context_changed': harmony_context_changed},
        'preserved': {'selected_note_pitches_and_gates': not any(counts[key] for key in
                      ('added', 'removed', 'pitch_changed', 'duration_changed')),
                      'instrument_graphs': not patches_changed},
        'limits': ['Source differences are not measured audio or musical preference.',
                   'Track/global control changes are reported even if their knots lie outside selected bars; state can carry in.',
                   'Legacy source hit ordinals can alter deterministic seeds; seed changes are explicit.',
                   'Narrow bars/tracks to retrieve omitted detail. Identities are declared-input hashes, not acoustic-equivalence proofs.']}
    if performed:
        report['preserved'].update(written_onsets=not counts['onset_changed'],
                                   performed_timing=not counts['performance_changed'])
    return _bounded(report, changes, max_bytes)
