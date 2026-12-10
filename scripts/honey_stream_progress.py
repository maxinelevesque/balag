"""Bounded audition progress outside the unchanged closed musical file framing."""
import json
import math
import os
from pathlib import Path
import selectors
import time
from balag.spatial_review_policy import IMMERSIVE_REVIEW_INTENTS

INTENT='4ca4fccaa84776adb369367b1707324f8f6e300a759627904dbe2f7197e8bd01'
ALLOWED_INTENTS=(INTENT,'6207a3d42086fa53b23f151d48abf93a5773575060f4280e81c9faac341369cb', '31f4f3fb3d68441e775fce9c2ca9587e3013591aef221023a92c3c9ae65c4350',*IMMERSIVE_REVIEW_INTENTS)
CONTRACT='honey-stream-progress-v1'


def lines(process, interval=20):
    """Yield complete bounded lines, or None while an owned child is quiet."""
    fd=process.stdout.fileno()
    os.set_blocking(fd,False)
    pending=b''
    due=time.monotonic()+interval
    with selectors.DefaultSelector() as selector:
        selector.register(fd,selectors.EVENT_READ)
        while True:
            ready=selector.select(max(0,due-time.monotonic()))
            if time.monotonic()>=due:
                yield None
                due=time.monotonic()+interval
            if not ready:
                continue
            chunk=os.read(fd,65536)
            if not chunk:
                if pending:
                    yield pending
                return
            pending+=chunk
            if len(pending.split(b'\n',1)[0])>1024**2:
                raise ValueError('Processed child log line exceeds1MiB')
            while b'\n' in pending:
                line,pending=pending.split(b'\n',1)
                if len(line)>1024**2:
                    raise ValueError('Processed child log line exceeds1MiB')
                yield line+b'\n'
                if time.monotonic()>=due:
                    yield None
                    due=time.monotonic()+interval
            if len(pending)>1024**2:
                raise ValueError('Processed child log line exceeds1MiB')


class Reporter:
    def __init__(self,dispatch,work,keys):
        assert dispatch['intent_id'] in ALLOWED_INTENTS
        self.dispatch,self.work,self.keys=dispatch,Path(work),keys
        self.started=time.monotonic()
        self.sequence=0
        self.event=None
    def frame(self):
        from balag.bounded_io import read_json
        from balag.project import digest
        path=self.work/'progress.json'
        packets={}
        if path.exists():
            state=read_json(path,1024**2)
            assert state['session_id']==self.dispatch['session_id'] and state['id']==digest({k:v for k,v in state.items() if k!='id'})
            packets=state['packets']
            assert set(packets)<=set(self.keys)
        value={'contract':CONTRACT,'type':'honey-progress','dispatch_id':self.dispatch['id'],
            'session_id':self.dispatch['session_id'],'source_commit':self.dispatch['source_commit'],
            'sequence':self.sequence,'registered_packets':len(packets),'planned_packets':len(self.keys),
            'next_stage':next((key for key in self.keys if key not in packets),None),
            'last_stage_event':self.event,'elapsed_seconds':round(time.monotonic()-self.started,3)}
        self.sequence+=1
        return {**value,'id':digest(value)}


def files(frames,received,dispatch,keys):
    """Authenticate/cache progress; pass file frames unchanged to their readers."""
    from balag.project import digest
    from balag.processed_session_wire import save
    from balag.errors import BalagError
    last=-1
    terminal=False
    fields={'contract','type','dispatch_id','session_id','source_commit','sequence','registered_packets',
        'planned_packets','next_stage','last_stage_event','elapsed_seconds','id'}
    for frame in frames:
        if not isinstance(frame,dict) or frame.get('type')!='honey-progress':
            if isinstance(frame,dict) and frame.get('type')=='result':
                terminal=True
            yield frame
            continue
        try:
            valid_json=len(json.dumps(frame,allow_nan=False).encode())<=4096
            sealed=frame.get('id')==digest({k:v for k,v in frame.items() if k!='id'})
        except (ValueError,TypeError,RecursionError,OverflowError):
            valid_json=sealed=False
        if (terminal or not valid_json or not sealed or dispatch['intent_id'] not in ALLOWED_INTENTS or set(frame)!=fields or frame['contract']!=CONTRACT
                or frame['id']!=digest({k:v for k,v in frame.items() if k!='id'})
                or any(frame[k]!=dispatch[v] for k,v in (('dispatch_id','id'),('session_id','session_id'),('source_commit','source_commit')))
                or type(frame['sequence']) is not int or not last<frame['sequence']<=65536
                or type(frame['registered_packets']) is not int or not 0<=frame['registered_packets']<=len(keys)
                or type(frame['planned_packets']) is not int or frame['planned_packets']!=len(keys) or frame['next_stage'] not in [None,*keys]
                or frame['last_stage_event'] is not None and (not isinstance(frame['last_stage_event'],dict)
                    or set(frame['last_stage_event'])!={'stage','state'} or frame['last_stage_event']['stage'] not in keys
                    or frame['last_stage_event']['state'] not in ('started','complete'))
                or type(frame['elapsed_seconds']) not in (int,float) or not math.isfinite(frame['elapsed_seconds'])
                or not 0<=frame['elapsed_seconds']<=10800 or len(json.dumps(frame,allow_nan=False).encode())>4096):
            raise BalagError('Invalid, reordered or foreign Honey progress frame.')
        last=frame['sequence']
        save(Path(received),'worker-progress.json',frame,4096)
        print('HONEY_REMOTE_PROGRESS='+json.dumps({**frame,'scope':'Worker-reported cached phase; musical artifacts require their closed readers.'}),flush=True)
