"""Explicit source21 connected voice adapter; legacy source paths stay intact."""
from dataclasses import asdict, dataclass
import math

from .connected21 import compile_mono
from .errors import BalagError
from .performance15 import TrackPerformance
from .project import PerformedEvent


ENABLED = True


def enabled():
    return ENABLED


def document(name):
    from .circuit20 import document as previous
    from .connected21 import schema
    from .poly21 import schema as poly_schema
    if name not in ('project-v21','arrangement-v21','instrument-v21'):
        raise BalagError('Unknown source21 document.')
    value = previous(name.replace('-v21','-v20'))
    if name == 'project-v21':
        value['properties']['schema_version']['const'] = 21
    if name == 'arrangement-v21':
        value['properties']['tracks']['items']['properties']['voicing'] = {'oneOf':[schema(),poly_schema()]}
    value.update({'$id':'urn:balag:schema:'+name.replace('-v21',':21'),
                  'title':'balag '+name.replace('-v21',' v21'),
                  '$comment':'Explicit source21 connected voice contract; inspection is not an audio or listening certification.'})
    return value


@dataclass(frozen=True)
class ConnectedPerformance(TrackPerformance):
    connected: object

    @property
    def original(self):
        return self.connected.original

    @property
    def execution_identity(self):
        return self.connected.execution_identity

    def describe(self):
        return self.connected.describe() | {'plan_id':self.identity,
                                            'notes':self.original.describe()['notes']}


def connect(project, plans):
    result = dict(plans)
    for track in project.tracks:
        if 'voicing' not in track:
            continue
        if project.config['schema_version'] >= 22 and track['voicing']['mode'] == 'mechanical_keys':
            continue
        patch = project.instruments[track['instrument']]
        if 'multisample' in patch:
            raise BalagError('Connected multisample allocation needs its explicit sample/release adapter; use independent voices.')
        original = plans[track['id']]
        if track['voicing']['mode']=='mono':
            connected = compile_mono(original,patch,track['voicing'])
        else:
            from .poly21 import compile_poly
            connected = compile_poly(original,patch,track['voicing'])
        result[track['id']] = ConnectedPerformance(original.track_id,original.source_id,
            original.document_id,original.duration_seconds,original.notes,
            tuple(v.attack for v in connected.voices),original.musical_time,connected)
    return result


@dataclass(frozen=True)
class ConnectedEvent(PerformedEvent):
    sounding_slices: tuple = ()
    actual_attack_seconds: tuple = ()
    allocation: str = 'independent'


def events(project, resolved=None):
    from .source15 import events as previous
    resolved = project.performed() if resolved is None else resolved
    original = {name:getattr(plan,'original',plan) for name,plan in resolved.items()}
    rows = previous(project,original,_legacy=True)
    result = []
    for event in rows:
        plan = resolved[event.track]
        if not isinstance(plan,ConnectedPerformance):
            result.append(event)
            continue
        selected = [s for s in plan.connected.sounding if s.note_id == event.id]
        voices = {v.attack.id:v for v in plan.connected.voices}
        owners = sorted({s.voice_id for s in selected})
        unique = voices[owners[0]].attack if len(owners) == 1 else None
        attacks = tuple(v.attack.onset_seconds for v in plan.connected.voices
                        if v.attack.note_ids[0] == event.id)
        value = asdict(event)
        value.update(voice_id=unique.id if unique else None,
            voice_onset_seconds=unique.onset_seconds if unique else None,
            voice_gate_off_seconds=unique.end_seconds if unique else None,
            voice_gate_off_q=None,connection='connected_'+plan.connected.policy['mode'],
            attack_expected=event.onset_seconds in attacks)
        result.append(ConnectedEvent(**value,
            sounding_slices=tuple({'voice_id':s.voice_id,'seconds':[s.start_seconds,s.end_seconds],
                                  'node_stop_seconds':voices[s.voice_id].stop_seconds} for s in selected),
            actual_attack_seconds=attacks,allocation='sounding' if selected else 'masked'))
    return result


def note_rows(project,bounds,selected,*,include_derived=False):
    from .source15 import context_rows as previous
    connected = {t['id'] for t in project.tracks if 'voicing' in t}
    for row in previous(project,bounds,selected,include_derived,_legacy=True):
        if row['track'] not in connected:
            yield row
    first,last = project.seconds_at_bar(bounds[0]),project.seconds_at_bar(bounds[1]+1)
    for event in events(project):
        if event.track not in selected or event.track not in connected:
            continue
        limit = max([event.end_seconds]+[s['node_stop_seconds'] for s in event.sounding_slices])
        if event.onset_seconds >= last or limit <= first:
            continue
        row = {'anchor':'note:'+event.id,'source_ref':event.id,'track':event.track,
            'instrument':event.instrument,'bar':event.bar,'token':event.source_token,
            'offset_qn':list(event.score_at_q),'duration_qn':list(event.score_gate_q),
            'performed_offset_qn':list(event.performed_at_q),'performed_duration_qn':list(event.performed_gate_q),
            'gain_db':20*math.log10(event.amplitude),'pan':event.pan,'parameters':event.parameters,
            'touch':event.touch,'written_touch':event.written_touch,'touch_clipped':event.touch_clipped,
            'performed_seconds':[event.onset_seconds,event.end_seconds],
            'voice_id':event.voice_id,'voice_gate_off_seconds':event.voice_gate_off_seconds,
            'phrase':event.phrase,'connection':event.connection,'attack_expected':event.attack_expected,
            'actual_attack_seconds':list(event.actual_attack_seconds),'sounding_slices':list(event.sounding_slices),
            'allocation':event.allocation,'estimated_end_seconds':limit,
            'estimate':('Owned node lifetime bound; a continuous voice and downstream tails are not separable by written note.'
                        if event.sounding_slices else 'Masked written/performed range; no sounding voice is assigned.'),
            'overlap':'onset_in_range' if event.onset_seconds >= first else 'history_from_before'}
        if include_derived:
            rate = project.config['sample_rate']
            row['derived'] = {'offset_seconds':event.onset_seconds,
                'duration_seconds':event.end_seconds-event.onset_seconds,
                'offset_frame':round(event.onset_seconds*rate),
                'duration_frames':round(event.end_seconds*rate)-round(event.onset_seconds*rate),
                'midi':round(69+12*math.log2(event.frequency/440)),'frequency_hz':event.frequency,
                'frequency_scope':'Performed target; actual glides belong to the connected voice plan.'}
        yield row
