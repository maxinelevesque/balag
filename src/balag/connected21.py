"""Neutral connected-mono scheduler for explicit source21.

Written/performed notes remain intact. A separate sounding schedule resolves
priority, interrupted glides, retriggers and exact node lifetime bounds.
"""
from dataclasses import asdict, dataclass, replace
import math

from .authoring import _plain
from .errors import BalagError
from .performance15 import (PitchSegment, TrackPerformance, VoiceAttack, VoiceUpdate,
                            _plain_values, validate_connections)
from .project import digest
from .schemas import _number, _object


def schema():
    return _object({'mode': {'const':'mono'}, 'priority': {'enum':['last','high','low']},
        'retrigger': {'enum':['always','legato']}, 'repeat': {'enum':['rearticulate','continue']},
        'connect_touching': {'type':'boolean'}, 'portamento': {'enum':['fingered','always']},
        'portamento_seconds': _number(0,2), 'release_limit_seconds': _number(0,32)},
        ('mode','priority','retrigger','repeat','connect_touching','portamento',
         'portamento_seconds','release_limit_seconds'))


@dataclass(frozen=True)
class AllocatedVoice:
    attack: VoiceAttack
    stop_seconds: float
    stop_reason: str


@dataclass(frozen=True)
class SoundingSlice:
    note_id: str
    voice_id: str
    start_seconds: float
    end_seconds: float


@dataclass(frozen=True)
class ConnectedPlan:
    original: TrackPerformance
    policy: dict
    voices: tuple[AllocatedVoice, ...]
    sounding: tuple[SoundingSlice, ...]

    @property
    def execution_identity(self):
        return digest({'performed': self.original.execution_identity, 'policy':self.policy,
                       'voices':_plain_values(asdict(self)['voices']),
                       'sounding':_plain_values(asdict(self)['sounding'])})

    def describe(self):
        return {'contract':'connected-mono-plan-v1' if self.policy['mode']=='mono' else 'allocated-poly-plan-v1', 'source_id':self.original.source_id,
                'track_id':self.original.track_id, 'execution_id':self.execution_identity,
                'policy':self.policy, 'voices':_plain_values(asdict(self)['voices']),
                'sounding':_plain_values(asdict(self)['sounding']),
                'maximum_live_nodes':self.policy.get('max_voices',1),
                'scope':'Declared performed/sounding ownership and node-lifetime bounds; actual execution and listening require separate evidence.'}


def _winner(active, priority):
    if not active:
        return None
    def key(note):
        recent = (note.at, note.id)
        if priority == 'last':
            return recent
        return ((note.midi if priority == 'high' else -note.midi), *recent)
    return max(active.values(), key=key)


def _trim(segments, at, initial):
    """Truncate an interrupted glide at its actual continuous pitch."""
    current, cursor = initial, 0.0
    while segments and segments[-1][0] >= at:
        segments.pop()
    if segments:
        start, end, first, target = segments[-1]
        if end > at:
            current = first+(target-first)*(at-start)/(end-start)
            segments[-1] = (start, at, first, current)
            return current
        current, cursor = target, end
    if cursor < at:
        segments.append((cursor, at, current, current))
    return current


def compile_mono(plan, patch, policy):
    from jsonschema import Draft202012Validator
    _plain(policy)
    if (not isinstance(plan, TrackPerformance)
            or next(Draft202012Validator(schema()).iter_errors(policy), None)):
        raise BalagError('Invalid connected mono performance/policy.')
    if not 0 <= len(plan.notes) <= 4096:
        raise BalagError('Connected mono supports0..4096performed notes.')
    events = {}
    seen = set()
    for note in plan.notes:
        if (note.id in seen or note.track != plan.track_id or note.midi is None
                or note.connection != 'retrigger' or not 0 <= note.at < note.at+note.gate
                or not 0 <= note.onset_seconds < note.end_seconds <= plan.duration_seconds):
            raise BalagError('Connected mono needs distinct pitched performed notes and no held-phrase policy conflict.')
        seen.add(note.id)
        events.setdefault(note.at, {'on':[],'off':[]})['on'].append(note)
        events.setdefault(note.at+note.gate, {'on':[],'off':[]})['off'].append(note)
    active, voices, slices = {}, [], []
    current, previous_pitch, sounding_note, slice_start = None, None, None, None

    def close_voice(seconds, reason):
        nonlocal current, previous_pitch
        if current is None:
            return
        relative = seconds-current['at']
        previous_pitch = _trim(current['segments'], relative, current['root'])
        segments = tuple(PitchSegment(b-a, target) for a,b,first,target in current['segments'])
        if all(s.target_midi == current['root'] for s in segments):
            segments = ()
        note = current['first']
        attack = VoiceAttack(current['id'], note.track, note.instrument, tuple(current['ids']),
            current['at'], seconds, 440*2**((current['root']-69)/12), current['root'],
            note.amplitude, note.pan, note.touch, current['seed'], note.parameters,
            segments, tuple(current['updates']))
        validate_connections(patch, [attack])
        stop = min(plan.duration_seconds, seconds+policy['release_limit_seconds'])
        voices.append(AllocatedVoice(attack, stop, reason))
        current = None

    for quarter, event in sorted(events.items()):
        seconds = plan.musical_time.seconds_at(quarter)
        before = set(active)
        old = _winner(active, policy['priority'])
        for note in event['off']:
            active.pop(note.id, None)
        for note in sorted(event['on'], key=lambda n:n.id):
            active[note.id] = note
        if len(active) > 64:
            raise BalagError('Connected mono supports at most64simultaneously held keys.')
        new = _winner(active, policy['priority'])
        if old is not None and new is not None and old.id == new.id:
            continue
        if sounding_note is not None:
            slices.append(SoundingSlice(sounding_note.id, current['id'], slice_start, seconds))
        overlap = bool(before & set(active))
        connected = current is not None and new is not None and (overlap or policy['connect_touching'])
        repeated = (old is not None and new is not None and old.midi == new.midi
                    and any(n.id == new.id for n in event['on']))
        continued = (connected and policy['retrigger'] == 'legato'
                     and not (repeated and policy['repeat'] == 'rearticulate'))
        if new is None:
            close_voice(seconds, 'release_limit_or_piece_end')
            sounding_note = None
            continue
        if not continued:
            close_voice(seconds, 'retrigger')
            if voices and voices[-1].stop_seconds > seconds:
                voices[-1] = replace(voices[-1], stop_seconds=seconds,
                                     stop_reason='mono_slot_reuse')
            root = previous_pitch if policy['portamento'] == 'always' and previous_pitch is not None else new.midi
            identity = f'voice-{len(voices)+1}'
            current = {'id':identity, 'seed':int(digest([new.seed,identity,[quarter.numerator,quarter.denominator]])[:7],16),
                       'first':new, 'ids':[], 'at':seconds, 'root':root,'segments':[],'updates':[]}
        relative = seconds-current['at']
        pitch = _trim(current['segments'], relative, current['root'])
        glide = policy['portamento_seconds'] if policy['portamento'] == 'always' or overlap and continued else 0
        current['segments'].append((relative, relative+glide, pitch, new.midi))
        if new.id not in current['ids']:
            current['ids'].append(new.id)
        if len(current['ids']) > 256 or len(current['segments']) > 512:
            raise BalagError('Connected voice exceeds256note/512pitch-segment bounds; insert an explicit break.')
        if continued:
            current['updates'].append(VoiceUpdate(seconds,new.amplitude,new.touch,new.parameters))
        sounding_note, slice_start = new, seconds
    if current is not None or any(not math.isfinite(v.stop_seconds) for v in voices):
        raise BalagError('Unterminated/nonfinite connected mono schedule.')
    return ConnectedPlan(plan, dict(policy), tuple(voices), tuple(slices))
