"""Opt-in ordinary exact notes/phrase performance and shared inspection adapters.

Source15 explicitly opts into exact material and performed musical time. Earlier
source versions retain their own timing and renderer paths.
"""
import copy
from fractions import Fraction
import math

from .errors import BalagError

ENABLED = True


def enabled():
    return ENABLED


def document(name):
    from .schemas import document as legacy
    from .performance15 import schema
    if name not in ('project-v15', 'arrangement-v15', 'instrument-v15'):
        raise BalagError('Unknown source15 document.')
    result = legacy(name.replace('-v15', '-v14'))
    planning = schema()
    track = planning['properties']['tracks']['items']
    if name == 'project-v15':
        result['properties']['schema_version']['const'] = 15
        result['properties']['tempo_map'] = copy.deepcopy(planning['properties']['tempo_map'])
    elif name == 'arrangement-v15':
        body = result['properties']['tracks']['items']
        body['required'].remove('regions')
        body['anyOf'] = [{'required': ['regions']}, {'required': ['notes']}]
        for key in ('notes', 'phrases'):
            body['properties'][key] = copy.deepcopy(track['properties'][key])
    result.update({'$id': 'urn:balag:schema:' + name.replace('-v15', ':15'),
                   'title': 'balag ' + name.replace('-v15', ' v15')})
    return result


def planning_document(project):
    return {'schema_version': 1,
            **({'tempo_map': project.config['tempo_map']} if 'tempo_map' in project.config else {}),
            'tracks': [{'id': t['id'], 'phrases': t.get('phrases', [])} for t in project.tracks]}


def plans(project):
    from .performance15 import compile_performance, validate_connections
    result = compile_performance(project, planning_document(project))
    for track in project.tracks:
        validate_connections(project.instruments[track['instrument']], result[track['id']].attacks)
    if project.config['schema_version'] >= 21:
        from .source21 import connect
        result = connect(project,result)
    if project.config['schema_version'] >= 22:
        from .source22 import connect
        result = connect(project,result)
    return result


def events(project, resolved=None, *, _legacy=False):
    if project.config['schema_version'] >= 22 and not _legacy:
        from .source22 import events as physical_events
        return physical_events(project,resolved)
    if project.config['schema_version'] >= 21 and not _legacy:
        from .source21 import events as connected_events
        return connected_events(project,resolved)
    from .project import PerformedEvent
    from .performance15 import _notes
    material = {row['ref']: (row, track) for track in project.tracks
                for row in _notes(project, track, None)}
    resolved = plans(project) if resolved is None else resolved
    result = []
    meter = project.config['beats_per_bar']
    for plan in resolved.values():
        voices = {note: attack for attack in plan.attacks for note in attack.note_ids}
        by_id = {note.id: note for note in plan.notes}
        for note in plan.notes:
            voice = voices[note.id]
            written, track = material[note.id]
            last = by_id[voice.note_ids[-1]]
            def pair(value):
                return (value.numerator, value.denominator)
            result.append(PerformedEvent(
                id=note.id, track=note.track, instrument=note.instrument,
                bar=int(note.score_at // meter) + 1, beat=float(note.score_at),
                duration_beats=float(note.score_gate), frequency=note.frequency,
                amplitude=note.amplitude, pan=note.pan, seed=note.seed,
                parameters=note.parameters, touch=note.touch,
                score_at_q=pair(note.score_at), score_gate_q=pair(note.score_gate),
                performed_at_q=pair(note.at), performed_gate_q=pair(note.gate),
                onset_seconds=note.onset_seconds, end_seconds=note.end_seconds,
                voice_id=voice.id, voice_onset_seconds=voice.onset_seconds,
                voice_gate_off_seconds=voice.end_seconds,
                voice_gate_off_q=pair(last.at + last.gate),
                phrase=note.phrase, connection=note.connection, glide_q=pair(note.glide),
                attack_expected=note.attack_expected, touch_clipped=note.touch_clipped,
                written_touch=written.get('touch', track.get('touch', 1)),
                note_gain_db=written.get('gain_db', 0), source_token=written['pitch'],
                source_pattern=written.get('pattern')))
    return sorted(result, key=lambda e: (Fraction(*e.score_at_q), e.track, e.id))


def summary(project, resolved=None):
    resolved = plans(project) if resolved is None else resolved
    return {'contract': 'performed-source-v1', 'time_map': project.musical_time.resolved(),
            'written_time': 'exact_quarters', 'tempo_interpolation': 'linear_seconds_per_quarter',
            'tail_policy': 'last_tempo_holds; output_truncated_at_declared_piece_end',
            'gate_control_quantum': 'backend-declared; scsynth64processing_frames',
            'tracks': {name: {'plan_id': p.identity, 'execution_id': p.execution_identity,
                             'notes': len(p.notes), 'attacks': len(p.attacks),
                             'held_voices': sum(len(a.note_ids) > 1 for a in p.attacks),
                             'clipped_touch_notes': sum(n.touch_clipped for n in p.notes)} |
                            ({'connected':{'policy':p.connected.policy,'planned_maximum_nodes':p.connected.policy.get('max_voices',1),
                                'sounding_slices':len(p.connected.sounding),
                                'fully_masked_notes':len({n.id for n in p.notes}-
                                                        {s.note_id for s in p.connected.sounding})}}
                             if hasattr(p,'connected') else {})
                            | ({'mechanical':{'keys':list(p.mechanical.keys),
                                'planned_server_nodes':int(bool(p.mechanical.keys)),
                                'key_controls':len(p.mechanical.updates),
                                'state_stop_seconds':p.duration_seconds,
                                'scope':'Physical topology/state persists across all keys; actual audio is separate.'}}
                               if hasattr(p,'mechanical') else {})
                       for name, p in resolved.items()}}


def expression_specs(project, patch):
    from .expression9 import specs
    result = specs(patch, project.config['tempo'])
    if 'mechanical' in patch:
        result.update(mechanical=patch['mechanical'], release='Key/pedal changes viscous damping; bank state persists to piece end.',
                      touch='Force impulse scales by touch^touch_exponent; gain is separate post-pickup electrical gain.')
        if patch['mechanical'].get('family') == 'string':
            result['touch'] = 'Finite plucking-force amplitude scales by touch^touch_exponent; gain is separate electrical gain.'
    for source in result['sources'].values():
        if 'period_beats' in source:
            source.pop('rate_hz', None)
            source['phase_semantics'] = 'elapsed_project_quarters_from_selected_origin'
            source['rate_hz_range'] = [1 / max(project.musical_time.spq) / source['period_beats'],
                                       1 / min(project.musical_time.spq) / source['period_beats']]
    result['timing'].update(time_map=project.musical_time.resolved())
    return result


def legacy_modulation_specs(project, patch):
    from .project import modulation_specs
    result = modulation_specs(patch, project.config['tempo'])
    for source in result:
        source.pop('rate_hz', None)
        source.update(phase_semantics='note_relative_elapsed_project_quarters',
                      rate_hz_range=[1 / max(project.musical_time.spq) / source['period_beats'],
                                     1 / min(project.musical_time.spq) / source['period_beats']])
    return result


def context_rows(project, bounds, selected, include_derived, *, _legacy=False):
    """Written material with performed/voice bounds; source estimates, not audibility."""
    if project.config['schema_version'] >= 22 and not _legacy:
        from .source22 import note_rows
        yield from note_rows(project,bounds,selected,include_derived=include_derived)
        return
    if project.config['schema_version'] >= 21 and not _legacy:
        from .source21 import note_rows
        yield from note_rows(project,bounds,selected,include_derived=include_derived)
        return
    from .expression9 import amplitude_envelope, release_seconds
    from .motifs import _name
    timeline = project.musical_time
    first = project.seconds_at_bar(bounds[0])
    last = project.seconds_at_bar(bounds[1] + 1)
    resolved = project.performed() if project.config['schema_version'] >= 16 else None
    if _legacy and resolved is not None:
        resolved = {name:getattr(plan,'original',plan) for name,plan in resolved.items()}
    sampled = {}
    if resolved is not None:
        from .sampler16 import resolve_track
        for track in project.tracks:
            if track['id'] in selected and 'multisample' in project.instruments[track['instrument']]:
                plan = resolve_track(project, track, resolved[track['id']])
                sampled[track['id']] = (plan, {a['attack_id']: a for a in plan['attacks']})
    for event in events(project, resolved,_legacy=_legacy):
        if event.track not in selected:
            continue
        patch = project.instruments[event.instrument]
        envelope = amplitude_envelope(patch)
        def captured(name):
            value = envelope[name]
            return event.parameters[value.removeprefix('$param:')] if isinstance(value, str) else value
        gated = envelope.get('type') in ('adsr', 'circuit_rc') or envelope.get('gate') == 'note'
        if envelope.get('type') == 'circuit_rc':
            if project.config['schema_version'] >= 20 and 'circuit_variation' in patch:
                from .circuit_variation import release_bound
                release = release_bound(patch,sample_rate=project.config['sample_rate'],oversample=patch['quality']['oversample'])
            else:
                release = release_seconds(envelope)
            dry_end = event.voice_gate_off_seconds + release
        elif envelope.get('type') == 'segments':
            dry_end = event.voice_gate_off_seconds + release_seconds(envelope) if gated else event.voice_onset_seconds + sum(envelope['seconds'])
        elif gated:
            dry_end = event.voice_gate_off_seconds + captured('release')
        else:
            dry_end = event.voice_onset_seconds + captured('attack') + captured('decay')
        sample_plan, choice = None, None
        if event.track in sampled:
            sample_plan, by_voice = sampled[event.track]
            choice = by_voice[event.voice_id]
            dry_end = max(dry_end, choice.get('release_sample_end_seconds', 0))
        track = next(t for t in project.tracks if t['id'] == event.track)
        dry_end = min(dry_end, project.duration_seconds)
        delay = sum(e['time_beats'] * e['taps'] for e in track.get('effects', []) if e['op'] == 'delay')
        end_q = timeline.beat_at(dry_end) + delay
        estimated_end = min(timeline.seconds_at(end_q), project.duration_seconds)
        if event.onset_seconds >= last or estimated_end <= first:
            continue
        pitch = round(69 + 12 * math.log2(event.frequency / 440))
        token = event.source_token
        row = {'anchor': 'note:' + event.id, 'source_ref': event.id,
               'track': event.track, 'instrument': event.instrument, 'bar': event.bar,
               'token': token or _name(pitch), 'offset_qn': list(event.score_at_q),
               'duration_qn': list(event.score_gate_q),
               'performed_offset_qn': list(event.performed_at_q),
               'performed_duration_qn': list(event.performed_gate_q),
               'gain_db': 20 * math.log10(event.amplitude), 'pan': event.pan,
               'parameters': event.parameters, 'touch': event.touch, 'written_touch': event.written_touch, 'touch_clipped': event.touch_clipped,
               'performed_seconds': [event.onset_seconds, event.end_seconds],
               'voice_gate_off_seconds': event.voice_gate_off_seconds,
               'voice_id': event.voice_id, 'phrase': event.phrase, 'connection': event.connection,
               'attack_expected': event.attack_expected,
               'estimated_end_seconds': estimated_end,
               'overlap': ('onset_in_range' if event.onset_seconds >= first else 'held_from_before'
                           if event.end_seconds > first else 'voice_history_from_before'
                           if event.voice_gate_off_seconds > first else 'tail_from_before'),
               'estimate': 'captured_voice_envelope_plus_finite_beat_delay; full_history_required'}
        if choice is not None:
            row['sampler'] = {'selection_id': sample_plan['selection_id'], 'attack_id': event.voice_id,
                'zone': choice['zone'], 'sample': choice['sample'],
                'sample_sha256': sample_plan['assets'][choice['sample']]['sha256'],
                'release_sample': choice.get('release_sample'),
                'release_sample_end_seconds': choice.get('release_sample_end_seconds'),
                'scope': 'Bound asset/source choice and conservative tail bound; no measured audibility.'}
            row['estimate'] = 'captured_body_envelope_or_independent_sample_release_plus_finite_beat_delay; full_history_required'
        if include_derived:
            rate = project.config['sample_rate']
            row['derived'] = {'offset_seconds': event.onset_seconds,
                'duration_seconds': event.end_seconds - event.onset_seconds,
                'voice_gate_off_seconds': event.voice_gate_off_seconds,
                'offset_frame': round(event.onset_seconds * rate),
                'duration_frames': round(event.end_seconds * rate) - round(event.onset_seconds * rate),
                'midi': None if row['token'] == 'x' else pitch, 'frequency_hz': event.frequency}
        yield row
