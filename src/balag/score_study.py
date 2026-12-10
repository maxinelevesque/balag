"""Symbolic score studies and compact context, separate from renderable music."""
import copy
import hashlib
import itertools
import json
import tempfile
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest

VERSION = 'score-context-v1'
MAX_JSON = 32 * 1024 * 1024


def select_measures(score, first, last):
    """Select original part-measure ordinals after inherited attributes are read."""
    if type(first) is not int or type(last) is not int or not 1 <= first <= last:
        raise BalagError('Select a positive inclusive measure-ordinal range.')
    result = copy.deepcopy(score)
    for part in result['parts']:
        effective_transpose = part.get('transpose', 0)
        for measure in part['measures']:
            if measure['index'] > first:
                break
            for context in measure.get('contexts', []):
                if measure['index'] < first or Fraction(context['onset_q']) == 0:
                    effective_transpose = context.get('transpose', effective_transpose)
        part['transpose'] = effective_transpose
        measures = [m for m in part['measures'] if first <= m['index'] <= last]
        if len(measures) != last - first + 1:
            raise BalagError('The selected measure range must exist in every part.')
        offset = Fraction(measures[0]['start_q'])
        part['measures'] = measures
        for measure in measures:
            measure['start_q'] = str(Fraction(measure['start_q']) - offset)
        part['events'] = [e for e in part['events'] if first <= e['measure_index'] <= last]
        for event in part['events']:
            event['t_q'] = str(Fraction(event['t_q']) - offset)
    result['selection'] = {'measure_ordinals': [first, last],
                           'basis': 'Original 1-based measure ordinal in every part; printed numbers may restart.'}
    return result


def chord_candidates(classes):
    """Pitch-set matches only; not root/function/key/cadence inference."""
    templates = {'major': (0, 4, 7), 'minor': (0, 3, 7), 'diminished': (0, 3, 6),
                 'augmented': (0, 4, 8), 'dominant7': (0, 4, 7, 10),
                 'major7': (0, 4, 7, 11), 'minor7': (0, 3, 7, 10),
                 'half-diminished7': (0, 3, 6, 10), 'diminished7': (0, 3, 6, 9)}
    pcs = set(classes)
    return [{'root_pc': root, 'quality': name} for root in range(12)
            for name, intervals in templates.items() if pcs == {(root + i) % 12 for i in intervals}]


def analyze_score(score):
    pitch_duration = defaultdict(Fraction)
    signed, absolute = Counter(), Counter()
    streams, ranges = [], []
    grace = rests = tied_stops = note_segments = 0
    all_events = []
    for part in score['parts']:
        notes = [e for e in part['events'] if e['kind'] == 'note' and e.get('pitch')]
        grace += sum(e['grace'] for e in notes)
        rests += sum(e['kind'] == 'rest' for e in part['events'])
        tied_stops += sum('stop' in e['ties'] for e in notes)
        note_segments += len(notes)
        pitches = [e['pitch']['midi'] for e in notes if not e['grace']]
        ranges.append({'part': part['id'], 'name': part['name'],
                       'lowest_written_midi': min(pitches) if pitches else None,
                       'highest_written_midi': max(pitches) if pitches else None})
        grouped = defaultdict(list)
        for event in notes:
            if not event['grace']:
                pitch_duration[event['pitch']['midi'] % 12] += Fraction(event['duration_q'])
                grouped[(event['voice'], event['staff'])].append(event)
                all_events.append(event)
        for (voice, staff), events in sorted(grouped.items()):
            ordered = sorted(events, key=lambda e: (Fraction(e['t_q']), e['id']))
            attacks = [e for e in ordered if e['attack']]
            attack_groups = defaultdict(list)
            changes = defaultdict(list)
            for event in ordered:
                changes[Fraction(event['t_q'])].append((True, event))
                changes[Fraction(event['t_q']) + Fraction(event['duration_q'])].append((False, event))
            for event in attacks:
                attack_groups[Fraction(event['t_q'])].append(event)
            active, unambiguous = set(), {}
            overlap = False
            for instant in sorted(changes):
                for entering, event in changes[instant]:
                    if entering:
                        active.add(event['id'])
                    else:
                        active.discard(event['id'])
                overlap = overlap or len(active) > 1
                if instant in attack_groups:
                    group = attack_groups[instant]
                    unambiguous[instant] = group[0] if len(group) == len(active) == 1 else None
            # Retain safe neighboring transitions, without picking a chord note or
            # bridging an ambiguous onset to invent a continuous voice.
            groups = [unambiguous[t] for t in sorted(unambiguous)]
            intervals = [b['pitch']['midi'] - a['pitch']['midi']
                         for a, b in zip(groups, groups[1:]) if a is not None and b is not None]
            signed.update(intervals)
            absolute.update(abs(i) for i in intervals)
            streams.append({'part': part['id'], 'voice': voice, 'staff': staff,
                            'attacks': len(attacks), 'ambiguous_polyphonic_stream': overlap,
                            'ambiguous_attack_groups': sum(g is None for g in groups),
                            'ambiguous_transitions_excluded': max(0, len(groups)-1-len(intervals)),
                            'intervals_counted': len(intervals),
                            'signed_interval_semitones': {str(k): v for k, v in sorted(Counter(intervals).items())}})
    lengths = [[m['advance_q'] for m in part['measures']] for part in score['parts']]
    aligned = bool(lengths) and all(items == lengths[0] for items in lengths)
    concert = (all(part.get('transpose', 0) == 0 for part in score['parts'])
               and all(context.get('transpose', 0) == 0 for part in score['parts']
                       for measure in part['measures'] for context in measure.get('contexts', [])))
    vertical = defaultdict(Fraction)
    if aligned and concert:
        boundaries = sorted({Fraction(e['t_q']) for e in all_events}
                            | {Fraction(e['t_q']) + Fraction(e['duration_q']) for e in all_events})
        changes = defaultdict(list)
        for event in all_events:
            changes[Fraction(event['t_q'])].append((True, event))
            changes[Fraction(event['t_q']) + Fraction(event['duration_q'])].append((False, event))
        active = {}
        for start, stop in zip(boundaries, boundaries[1:]):
            for entering, event in changes[start]:
                if entering:
                    active[event['id']] = event['pitch']['midi']
                else:
                    active.pop(event['id'], None)
            pcs = tuple(sorted({pitch % 12 for pitch in active.values()}))
            if pcs:
                vertical[pcs] += stop - start
    count = sum(absolute.values())
    return {'schema_version': 1, 'version': VERSION, 'score_id': score['score_id'],
            'parts': len(score['parts']), 'selected_measures_per_part': [len(p['measures']) for p in score['parts']],
            'note_segments': note_segments, 'grace_notes_excluded': grace,
            'rest_segments': rests, 'tie_stop_segments': tied_stops,
            'written_pitch_class_quarter_durations': {str(k): str(v) for k, v in sorted(pitch_duration.items())},
            'registers': ranges, 'streams': streams,
            'motion': {'intervals_counted': count, 'signed_interval_semitones': {str(k): v for k, v in sorted(signed.items())},
                       'absolute_interval_semitones': {str(k): v for k, v in sorted(absolute.items())},
                       'repeat_fraction': round(absolute[0] / count, 6) if count else None,
                       'step_1_or_2_semitones_fraction': round((absolute[1] + absolute[2]) / count, 6) if count else None,
                       'larger_than_octave_fraction': round(sum(v for k, v in absolute.items() if k > 12) / count, 6) if count else None},
            'parts_measure_spans_align': aligned,
            'vertical_pitch_sets': [{'pcs': list(pcs), 'quarter_duration': str(duration),
                                     'pitch_set_candidates': chord_candidates(pcs)}
                                    for pcs, duration in sorted(vertical.items(), key=lambda x: (-x[1], x[0]))],
            'vertical_statistics_enabled': aligned and concert,
            'definitions': {'motion': 'Neighboring nongrace attack groups within explicit part/voice/staff streams; tie stops excluded. Transitions touching simultaneous/overlapping ambiguous onsets are excluded, never bridged or voice-separated. Rests can intervene between attacks.',
                'duration': 'Written duration in quarter-note units; all tied segments count, grace excluded; no tempo or repeat expansion.',
                'vertical': 'Duration-weighted simultaneous written pitch classes at every note boundary, only with aligned part measure spans and zero transposition. Passing tones are included.',
                'interpretation': 'Chord templates are ambiguous pitch-set candidates only; no inferred Roman numerals, keys, cadences or composer-wide style claims.'}}


def pitch_text(event):
    if event['kind'] == 'rest':
        return 'R'
    if not event.get('pitch'):
        return 'UNPITCHED'
    pitch = event['pitch']
    accidental = ('#' * pitch['alter']) if pitch['alter'] >= 0 else ('b' * -pitch['alter'])
    return pitch['step'] + accidental + str(pitch['octave'])


def context_text(score, analysis, *, max_measures=4):
    if type(max_measures) is not int or not 1 <= max_measures <= 16:
        raise BalagError('Context excerpts use 1–16 selected measures per part.')
    lines = [f'@score-context {VERSION}',
             f'score {score["score_id"]} title={json.dumps(score["title"], ensure_ascii=False)}',
             'composers ' + json.dumps(score['composers'], ensure_ascii=False),
             'source-sha256 ' + score['source_sha256'],
             'reading notated; repeats unexpanded; pitches written; time-unit quarter',
             'scope measured selected notation; harmonic functions unannotated',
             f'excerpt at most {max_measures} selected measures per part; statistics cover full selection']
    if 'selection' in score:
        lines.append('selection ordinals=' + '-'.join(map(str, score['selection']['measure_ordinals'])))
    for part in score['parts']:
        lines.append(f'part {part["id"]} name={json.dumps(part["name"], ensure_ascii=False)} transpose={part.get("transpose", 0)}')
        for measure in part['measures'][:max_measures]:
            events = [e for e in part['events'] if e['measure_index'] == measure['index']]
            lines.append(f'  m{measure["index"]}[{measure["number"]}] span={measure["advance_q"]} '
                         f'key={json.dumps(measure["key"], separators=(",", ":"))} '
                         f'meter={json.dumps(measure["meter"], separators=(",", ":"))}')
            for context in measure.get('contexts', []):
                lines.append('    context ' + json.dumps(context, separators=(',', ':')))
            for (voice, staff), items in itertools.groupby(sorted(events, key=lambda e: (e['voice'], e['staff'], Fraction(e['onset_q']), e['id'])),
                                                          key=lambda e: (e['voice'], e['staff'])):
                tokens = []
                for event in items:
                    suffix = ('~' + ','.join(event['ties'])) if event['ties'] else ''
                    suffix += '!grace' if event['grace'] else ''
                    tokens.append(f'{event["onset_q"]}+{event["duration_q"]}:{pitch_text(event)}{suffix}')
                lines.append(f'    v{voice}/s{staff} ' + ' '.join(tokens))
    lines.append('@measured ' + json.dumps({'motion': analysis['motion'], 'registers': analysis['registers'],
                 'grace_excluded': analysis['grace_notes_excluded']}, separators=(',', ':')))
    lines.append('@pitch-set-candidates ' + json.dumps(analysis['vertical_pitch_sets'][:8], separators=(',', ':')))
    for warning in score['warnings']:
        lines.append('@warning ' + json.dumps(warning, ensure_ascii=False))
    return '\n'.join(lines) + '\n'


def _implementation():
    return {name: hashlib.sha256(read_regular(Path(__file__).with_name(name), 256 * 1024)).hexdigest()
            for name in ('score_import.py', 'score_study.py', 'bounded_io.py', 'project.py')}


def import_study(source, output, *, source_id, measures=None, provenance=None):
    from .score_import import read_score
    score = read_score(source, source_id=source_id)
    if measures:
        score = select_measures(score, *measures)
    provenance = provenance or {'status': 'not supplied; source bytes identified only'}
    if provenance.get('sha256', score['source_sha256']) != score['source_sha256']:
        raise BalagError('Score bytes differ from the supplied source provenance.')
    body = {'version': VERSION, 'score': score, 'provenance': provenance,
            'implementation_sha256': _implementation()}
    identity = digest(body)
    output = Path(output)
    if output.exists() or output.is_symlink():
        previous = inspect_study(output)
        if previous['study_id'] != identity:
            raise BalagError('Existing score study differs; preserve it and choose a new output directory.')
        return {**previous, 'cached': True}
    analysis = analyze_score(score)
    text = context_text(score, analysis)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.score-study-', dir=output.parent) as tmp:
        stage = Path(tmp) / 'study'
        stage.mkdir(mode=0o700)
        files = {'score.json': json.dumps(body, indent=2, allow_nan=False) + '\n',
                 'analysis.json': json.dumps(analysis, indent=2, allow_nan=False) + '\n',
                 'context.sctx': text}
        for name, content in files.items():
            if len(content.encode()) > MAX_JSON:
                raise BalagError('Score study output exceeds its bounded size.')
            (stage / name).write_text(content)
        receipt = {'schema_version': 1, 'version': VERSION, 'study_id': identity,
                   'score_id': source_id, 'source_sha256': score['source_sha256'],
                   'files': {name: hashlib.sha256(content.encode()).hexdigest() for name, content in files.items()}}
        (stage / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
        inspect_study(stage)
        if output.exists() or output.is_symlink():
            raise BalagError('Score study output appeared during publication; nothing was overwritten.')
        stage.rename(output)
    return {**receipt, 'cached': False, 'output': str(output.resolve())}


def load_study(output):
    """Consume exactly the verified snapshots, never reread paths after hashing."""
    output = Path(output)
    if output.is_symlink() or not output.is_dir():
        raise BalagError('A score study must be a regular directory.')
    receipt = read_json(output / 'receipt.json')
    if receipt['version'] != VERSION or set(receipt['files']) != {'score.json', 'analysis.json', 'context.sctx'}:
        raise BalagError('Score study receipt/files differ from the versioned contract.')
    snapshots = {}
    for name, expected in receipt['files'].items():
        snapshots[name] = read_regular(output / name, MAX_JSON)
        if hashlib.sha256(snapshots[name]).hexdigest() != expected:
            raise BalagError('Score study file hash differs; preserve the corrupted cache.')
    body = json.loads(snapshots['score.json'])
    if digest(body) != receipt['study_id'] or body['score']['source_sha256'] != receipt['source_sha256']:
        raise BalagError('Score study identity/source hashes disagree.')
    return {'receipt': receipt, 'body': body, 'analysis': json.loads(snapshots['analysis.json']),
            'context': snapshots['context.sctx'].decode('utf-8')}


def inspect_study(output):
    return load_study(output)['receipt']


def collate_studies(directories):
    if not 1 <= len(directories) <= 32:
        raise BalagError('Collate 1–32 bounded score studies.')
    studies, counts = [], Counter()
    composers = defaultdict(lambda: {'score_ids': [], 'intervals': Counter()})
    seen = set()
    coverage = defaultdict(set)
    for directory in directories:
        snapshot = load_study(directory)
        receipt = snapshot['receipt']
        if receipt['study_id'] in seen:
            raise BalagError('Duplicate study would double-count a corpus observation.')
        seen.add(receipt['study_id'])
        body, analysis = snapshot['body'], snapshot['analysis']
        notation = body['score']['notation_sha256']
        ordinals = {m['index'] for part in body['score']['parts'] for m in part['measures']}
        if coverage[notation] & ordinals:
            raise BalagError('Overlapping measures from the same score encoding would be double-counted.')
        coverage[notation].update(ordinals)
        motion = {int(k): v for k, v in analysis['motion']['absolute_interval_semitones'].items()}
        counts.update(motion)
        labels = ([body['provenance']['composer']] if body['provenance'].get('composer')
                  else body['score']['composers'])
        for composer in labels:
            composers[composer]['score_ids'].append(receipt['score_id'])
            composers[composer]['intervals'].update(motion)
        studies.append({'score_id': receipt['score_id'], 'study_id': receipt['study_id'],
                        'composers': body['score']['composers'], 'provenance': body['provenance'],
                        'analysis': analysis})
    total = sum(counts.values())
    report = {'schema_version': 1, 'version': VERSION, 'studies': studies,
              'composer_subsets': {name: {'score_ids': item['score_ids'],
                  'intervals_counted': sum(item['intervals'].values()),
                  'absolute_interval_semitones': {str(k): v for k, v in sorted(item['intervals'].items())}}
                  for name, item in sorted(composers.items())},
              'aggregate_motion': {'intervals_counted': total,
                 'absolute_interval_semitones': {str(k): v for k, v in sorted(counts.items())},
                 'repeat_fraction': round(counts[0] / total, 6) if total else None,
                 'step_1_or_2_semitones_fraction': round((counts[1]+counts[2])/total, 6) if total else None},
              'scope': 'Observed selected written movements, not a composer-wide model or style classifier. Repeats unexpanded; grace excluded; transitions touching ambiguous polyphonic onsets excluded from motion.'}
    report['profile_id'] = digest(report)
    return report
