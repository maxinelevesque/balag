"""Bounded poly allocation with explicit sustain-gate pedal semantics.

This pedal holds gates. Mechanical damper response belongs to the physical model.
"""
from dataclasses import replace

from .authoring import _plain
from .connected21 import AllocatedVoice,ConnectedPlan,SoundingSlice
from .errors import BalagError
from .motifs import rational
from .performance15 import TrackPerformance,VoiceAttack
from .schemas import _number,_object,_tuple


def schema():
    return _object({'mode':{'const':'poly'},'max_voices':_number(1,32,integer=True),
        'steal':{'const':'released-first-oldest'},'release_limit_seconds':_number(0,32),
        'damper':{'type':'array','maxItems':256,'items':_object({
            'at_q':_tuple(_number(0,65536,integer=True),_number(1,65536,integer=True)),
            'down':{'type':'boolean'}},('at_q','down'))}},
        ('mode','max_voices','steal','release_limit_seconds'))


def compile_poly(plan,patch,policy):
    from jsonschema import Draft202012Validator
    _plain(policy)
    if (not isinstance(plan,TrackPerformance)
            or next(Draft202012Validator(schema()).iter_errors(policy),None)):
        raise BalagError('Invalid poly allocation performance/policy.')
    if not 0<=len(plan.notes)<=4096:
        raise BalagError('Poly allocation supports0..4096performed notes.')
    from .expression9 import gated
    if policy.get('damper') and not gated(patch):
        raise BalagError('Damper gate hold requires a note-gated amplitude envelope.')
    pedal=[]
    previous=None
    for point in policy.get('damper',[]):
        at=rational(point['at_q'])
        if (not 0<=at<=plan.musical_time.length or previous is not None and at<=previous
                or previous is None and at!=0):
            raise BalagError('Damper points start at zero and strictly increase within the source.')
        pedal.append((at,point['down']))
        previous=at
    def gate_end(note):
        end=note.at+note.gate
        down=False
        for at,value in pedal:
            if at>end:
                if down and not value:
                    return plan.musical_time.seconds_at(at)
            else:
                down=value
        return plan.duration_seconds if down else note.end_seconds
    voices=[]
    slots={}
    seen=set()
    for note in sorted(plan.notes,key=lambda n:(n.at,n.id)):
        if (note.id in seen or note.track!=plan.track_id or note.connection!='retrigger'
                or not 0<=note.onset_seconds<note.end_seconds<=plan.duration_seconds):
            raise BalagError('Poly allocation needs distinct performed notes without held-phrase conflicts.')
        seen.add(note.id)
        at=note.onset_seconds
        for slot,index in list(slots.items()):
            if voices[index].stop_seconds<=at:
                del slots[slot]
        free=next((i for i in range(policy['max_voices']) if i not in slots),None)
        if free is None:
            free=min(slots,key=lambda slot:(
                0 if voices[slots[slot]].attack.end_seconds<=at else 1,
                voices[slots[slot]].attack.onset_seconds,slot))
            index=slots[free]
            prior=voices[index]
            if prior.attack.onset_seconds==at:
                # A simultaneous over-limit key was stolen before it could sound.
                voices[index]=None
            else:
                voices[index]=replace(prior,
                    attack=replace(prior.attack,end_seconds=min(prior.attack.end_seconds,at)),
                    stop_seconds=at,stop_reason='poly_slot_steal')
        end=gate_end(note)
        attack=VoiceAttack(f'voice-{len(voices)+1}',note.track,note.instrument,(note.id,),
            at,end,note.frequency,note.midi,note.amplitude,note.pan,note.touch,note.seed,
            note.parameters,(),())
        slots[free]=len(voices)
        voices.append(AllocatedVoice(attack,min(plan.duration_seconds,end+policy['release_limit_seconds']),
                                     'release_limit_or_piece_end'))
    voices=tuple(v for v in voices if v is not None)
    slices=tuple(SoundingSlice(v.attack.note_ids[0],v.attack.id,v.attack.onset_seconds,v.attack.end_seconds)
                 for v in voices)
    return ConnectedPlan(plan,dict(policy),voices,slices)
