"""Owned physical bank to NRT; one persistent node and explicit block controls."""
from dataclasses import asdict
import json
import math
from pathlib import Path
import re
import shutil
import struct
import tempfile

from ..errors import BalagError
from ..source22 import MODEL, MechanicalPerformance, delivery, parameters


def render_track(project, track_id, plan, output, *, evidence=None):
    from ..runtime import require_memory, executable, run_audio
    from ..circuit_runtime import require, plugin_path
    require_memory()
    track = next(t for t in project.tracks if t['id'] == track_id)
    patch = project.instruments[track['instrument']]
    model = patch['mechanical']['model']
    require(model)
    if not isinstance(plan, MechanicalPerformance) or plan.execution_identity != project.performed()[track_id].execution_identity:
        raise BalagError('Physical rendering requires the exact compiled keybed plan.')
    from supriya import Options, Score, SynthDefBuilder, ugens
    from supriya.ugens.core import UGen, param, ugen
    import numpy as np
    import soundfile as sf
    keybed = plan.mechanical
    n = len(keybed.keys)
    rate = project.config['sample_rate']
    oversample = patch['quality']['oversample']
    processing = rate*oversample
    preroll_frames = math.ceil(.05*processing/64)*64
    preroll = preroll_frames/processing
    stop_frame = math.ceil(plan.duration_seconds*processing/64)*64
    rows = delivery(keybed, rate, oversample)

    @ugen(ar=True, channel_count=66, fixed_channel_count=True)
    class BalagTineBank(UGen):
        count = param(1.)
        body = param(unexpanded=True)
        keys = param(unexpanded=True)
        controls = param(unexpanded=True)

    @ugen(ar=True, channel_count=66, fixed_channel_count=True)
    class BalagModalBank(UGen):
        count = param(1.)
        body = param(unexpanded=True)
        keys = param(unexpanded=True)
        controls = param(unexpanded=True)

    defaults = {f'{kind}_{i}':0. for i in range(n) for kind in ('strike','touch','key','pedal')}
    mode_counts = []
    with SynthDefBuilder(**defaults) as builder:
        if n:
            physical = [parameters(patch,440*2**((key-69)/12),rate=processing) for key in keybed.keys]
            unit = BalagTineBank if model == MODEL else BalagModalBank
            packets = [tuple(asdict(p).values()) if model == MODEL else p.packet() for p,_ in physical]
            mode_counts = [2 if model == MODEL else len(p.modes) for p,_ in physical]
            signal = unit.ar(count=n,body=list(asdict(physical[0][1]).values()),
                keys=[v for packet in packets for v in packet],
                controls=[builder[f'{kind}_{i}'] for i in range(n) for kind in ('strike','touch','key','pedal')])
            voltage = sum(signal[i] for i in range(n))
            # Geometry/touch shapes the pickup. Electrical gain stays outside
            # that nonlinear observation and therefore cannot alter mechanics.
            volts = patch['mechanical']['output_volts_per_fs']
            # Serialize a constant reciprocal rather than asking stock server
            # division to choose its numerical calibration path. Diagnostic399
            # isolates that operator and reproduces the original canonical bank.
            ugens.Out.ar(bus=0, source=ugens.Pan2.ar(source=voltage*(1./volts)*10**(track.get('gain_db',-12)/20), position=track.get('pan',0)))
        else:
            ugens.Out.ar(bus=0, source=[ugens.DC.ar(source=0),ugens.DC.ar(source=0)])
    from ..project import digest
    definition = builder.build(name='balag_physical_'+digest([patch,keybed.keys])[:16])
    options = Options(executable=executable('scsynth'), input_bus_channel_count=0, output_bus_channel_count=2,
        audio_bus_channel_count=128, control_bus_channel_count=256, wire_buffer_count=512, maximum_node_count=128,
        memory_size=16384, threads=1, load_synthdefs=False, zero_configuration=False, verbosity=-1,
        realtime=False, block_size=64, ugen_plugins_path=plugin_path())
    score = Score(options=options)
    with score.at(0):
        score.add_synthdefs(definition)
    voice = None
    if n:
        with score.at(preroll):
            voice = score.add_synth(definition)
        index = {key:i for i,key in enumerate(keybed.keys)}
        batches = {}
        for frame, row in rows:
            i = index[row.key]
            batches.setdefault(frame,{}).update({f'strike_{i}':row.strike,f'touch_{i}':row.touch,
                                                  f'key_{i}':int(row.key_down),f'pedal_{i}':int(row.pedal_down)})
        for frame, controls in sorted(batches.items()):
            with score.at(preroll+frame/processing):
                voice.set(**controls)
        with score.at(preroll+stop_frame/processing):
            voice.free(force=True)
    until = preroll + stop_frame/processing + 2*64/processing
    with tempfile.TemporaryDirectory(prefix='balag-physical-nrt-') as folder:
        tmp = Path(folder)
        osc = tmp/'score.osc'
        with osc.open('xb') as stream:
            for data in score.iterate_datagrams(until=until):
                stream.write(struct.pack('>i',len(data)))
                stream.write(data)
        if evidence is not None:
            evidence = Path(evidence)
            evidence.mkdir(parents=True,exist_ok=False)
            shutil.copyfile(osc,evidence/'score.osc')
            (evidence/'voice.scsyndef').write_bytes(definition.compile())
            (evidence/'options.json').write_text(json.dumps(options.serialize())+'\n')
            (evidence/'mechanical-plan.json').write_text(json.dumps(plan.describe(),indent=2)+'\n')
            (evidence/'delivery.json').write_text(json.dumps({'processing_rate':processing,
                'quantum_frames':64,'preroll_frames':preroll_frames,'stop_frame':stop_frame,
                'keys':list(keybed.keys),'server_nodes':int(n>0),'mechanical_coordinates':sum(mode_counts)+int(n>0),
                'model':model,'family':patch['mechanical'].get('family','tine'),'modes_per_key':mode_counts,
                'timing':'Nearest processing block; collisions refuse before rendering.',
                'state':'One fixed physical key set to piece end; no voice/reset stealing.'},indent=2)+'\n')
        raw = tmp/'raw.wav'
        r = run_audio(options.serialize()+['-N',str(osc),'_',str(raw),str(processing),'WAV','float'])
        log = r.stdout+'\n'+r.stderr
        if evidence is not None:
            (evidence/'physical-nrt.log').write_text(log)
        if re.search(r'BALAG_MECHANICS_ERROR|FAILURE|exception|not installed|ERROR:',log,re.I) or not raw.is_file():
            raise BalagError('Physical bank NRT failed; no output encoded: '+log[-1600:])
        for block in sf.blocks(raw,blocksize=16384,dtype='float32',always_2d=True):
            if not np.isfinite(block).all():
                raise BalagError('Physical bank produced nonfinite raw audio; no output encoded.')
        first = preroll_frames//oversample
        count = round(plan.duration_seconds*rate)
        filters = (f'aresample={rate}:resampler=soxr:precision=28,' if oversample>1 else '')
        filters += f'atrim=start_sample={first}:end_sample={first+count},asetpts=PTS-STARTPTS'
        run_audio([executable('ffmpeg'),'-v','error','-nostdin','-y','-threads','1','-i',str(raw),'-af',filters,
                   '-c:a','pcm_f32le',str(output)])
