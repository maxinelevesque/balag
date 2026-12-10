"""Remote-only bounded static FOA export, speaker decode and measured auditions."""

from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import uuid

from .errors import BalagError
from .project import digest
from .spatial_field import plan
from .spatial_field_export import WAVS, FILES, write_json, read_export, inspect_export
from .spatial_field_wave import header, inspect as wave_info

BLOCK = 65536


def identity():
    files = {n:hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest()
             for n in ('spatial_field.py','spatial_field_math.py','spatial_field_wave.py',
                       'spatial_field_export.py','spatial_field_render.py','spatial_geometry.py',
                       'spatial_sofa.py','spatial_binaural.py','spatial_media.py','analysis.py','runtime.py',
                       'spatial_field_statistics.py')}
    return {'contract':'spatial-field-renderer-v1','files_sha256':files,'id':digest(files)}


def _writer(path, frames, channels, mask):
    stream = path.open('xb')
    stream.write(header(frames,channels,channel_mask=mask))
    return stream


def _write(stream, values):
    import numpy as np
    block = np.asarray(values,dtype='<f4')
    if not np.isfinite(block).all() or np.max(np.abs(block),initial=0) >= 10**(-1/20):
        raise BalagError('Field derivative is nonfinite or lacks1dBsample headroom.')
    stream.write(block.tobytes())


def _encode(root, request, value, output):
    import numpy as np
    import soundfile as sf
    from .job_worker import _receipt_files
    inputs = _receipt_files(root,request,'render')
    frames = value['frames']
    names = sorted({n for row in value['sources'] for n in row['stems']})
    with ExitStack() as stack:
        readers = {n:stack.enter_context(sf.SoundFile(inputs[n])) for n in names}
        if any((r.frames,r.channels,r.samplerate)!=(frames,2,48000) for r in readers.values()):
            raise BalagError('Field input differs from the actual canonical stereo geometry.')
        field = stack.enter_context(_writer(output/'field.wav',frames,4,0))
        for start in range(0,frames,BLOCK):
            count = min(BLOCK,frames-start)
            blocks = {}
            for name,reader in readers.items():
                raw = reader.read(count,dtype='float64',always_2d=True)
                if raw.shape!=(count,2) or not np.isfinite(raw).all() or not np.array_equal(raw[:,0],raw[:,1]):
                    raise BalagError('Field source policy requires actual finite identical stereo channels.')
                blocks[name] = raw[:,0]
            received = np.zeros((count,4),dtype=np.float64)
            for source in value['sources']:
                mono = np.zeros(count,dtype=np.float64)
                for name in source['stems']:
                    mono += blocks[name]
                received += mono[:,None] * (source['gain'] * np.asarray(source['encoding_coefficients']))
            _write(field,received)


def _decode(value, output):
    import numpy as np
    import soundfile as sf
    frames = value['frames']
    speakers = np.asarray(value['decoder']['matrix_speaker_by_acn'],dtype=np.float64)
    stereo = np.asarray(value['stereo_matrix_left_right_by_acn'],dtype=np.float64)
    with sf.SoundFile(output/'field.wav') as reader, \
            _writer(output/'speakers.wav',frames,len(speakers),0) as spk, \
            _writer(output/'stereo.wav',frames,2,3) as diagnostic:
        for raw in reader.blocks(blocksize=BLOCK,dtype='float64',always_2d=True):
            # Four explicit multiply/add steps keep channel summation order
            # independent of a BLAS matrix-kernel/host choice.
            for destination,weights in ((spk,speakers),(diagnostic,stereo)):
                decoded = np.zeros((len(raw),len(weights)),dtype=np.float64)
                for channel in range(4):
                    decoded += raw[:,channel,None] * weights[None,:,channel]
                _write(destination,decoded)


def _binaural(root, value, output):
    import numpy as np
    import soundfile as sf
    from scipy.signal import oaconvolve
    from .job_spatial import input_names
    from .spatial_sofa import SofaFilters
    frames = value['frames']
    with SofaFilters(root/input_names()[0],48000) as receiver:
        kernels = [receiver.filter(d['head_direction_unit']) for d in value['measured_decode_directions']]
        runtime = receiver.metadata
    if any(k['delays_seconds']!=[0,0] for k in kernels) or len({k['frames'] for k in kernels})!=1:
        raise BalagError('Field reference decode requires the qualified zero-delay equal-length kernels.')
    length = kernels[0]['frames']
    coefficients = [np.asarray(k['coefficients'],dtype=np.float64) for k in kernels]
    tail = np.zeros((length-1,2),dtype=np.float64)
    with sf.SoundFile(output/'speakers.wav') as reader, _writer(output/'binaural.wav',frames,2,3) as destination:
        for start in range(0,frames,BLOCK):
            end = min(frames,start+BLOCK)
            history = max(0,start-length+1)
            reader.seek(history)
            raw = reader.read(end-history,dtype='float64',always_2d=True)
            received = np.zeros((end-start,2),dtype=np.float64)
            for speaker,kernel in enumerate(coefficients):
                for ear in (0,1):
                    full = oaconvolve(raw[:,speaker],kernel[ear],mode='full')
                    received[:,ear] += full[start-history:end-history]
                    if end==frames:
                        tail[:,ear] += full[end-history:end-history+length-1]
            _write(destination,received)
    peak = float(np.max(np.abs(tail),initial=0))
    if peak>1e-7:
        raise BalagError('Field reference FIR tail would be truncated; extend the source tail.')
    write_json(output/'filters.json',{'contract':'spatial-field-measured-kernels-v1','plan_id':value['id'],
               'runtime':runtime,'speakers':{d['id']:k for d,k in zip(value['measured_decode_directions'],kernels)}},
               maximum=512*1024)
    return runtime,peak


def _auditions(value, output):
    import soundfile as sf
    from .analysis import analyze_file
    from .runtime import run_audio,executable
    from . import jobs
    for kind in ('stereo','binaural'):
        gain_db = value['audition_gain_db']['stereo_diagnostic' if kind=='stereo' else kind]
        gain = 10**(gain_db/20)
        with sf.SoundFile(output/(kind+'.wav')) as original, _writer(output/(kind+'-gain.wav'),value['frames'],2,3) as target:
            for block in original.blocks(blocksize=BLOCK,dtype='float64',always_2d=True):
                _write(target,block*gain)
        metrics = analyze_file(output/(kind+'-gain.wav'))
        metrics.pop('path',None)
        from .spatial_field_statistics import levels, POLICY
        metrics.update(levels(output/(kind+'-gain.wav')))
        metrics['field_level_statistics_policy'] = POLICY
        record = {'contract':'spatial-field-stereo-analysis-v1','plan_id':value['id'],'gain_db':gain_db,
                  'source_wav_sha256':jobs._hash_file(output/(kind+'-gain.wav'))['sha256'],'metrics':metrics}
        write_json(output/(kind+'-analysis.json'),{**record,'id':digest(record)})
        run_audio([executable('ffmpeg'),'-v','error','-nostdin','-threads','1','-i',str(output/(kind+'-gain.wav')),
                   '-map_metadata','-1','-c:a','libmp3lame','-b:a','192k','-ar','48000',str(output/(kind+'.mp3'))],
                   timeout=120)


def _observe(path, channels):
    from .spatial_field_statistics import observations
    return observations(path, channels)


def render(job, profile, output):
    # Before input paths, output creation, native lookup or numerical imports.
    from .spatial_binaural import _guard
    _guard()
    from . import jobs
    from .runtime import audio_job
    from .authoring import _directory
    from .job_transport import _publish_new
    from .spatial_media import mp3_info
    from .progress import emit
    value = plan(job,profile)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.is_relative_to(_directory(job)):
        raise BalagError('Field derivatives must be outside the immutable canonical job.')
    if output.exists() or output.is_symlink():
        existing,stored = read_export(output)
        if stored['id']!=value['id'] or existing['implementation']!=identity():
            raise BalagError('Existing field export uses another source/profile/implementation; choose a new output.')
        return {'execution':'not_started_complete_export','export':inspect_export(output,max_bytes=131072)}
    with tempfile.TemporaryDirectory(prefix='.field-export-',dir=output.parent) as folder:
        stage = Path(folder)/'export'
        stage.mkdir()
        try:
            with audio_job():
                with jobs._locked(job) as root:
                    request = jobs._request(root)
                    source = jobs._stage(root,'render',request,None)
                    if source['receipt_id']!=value['source_render_receipt_id']:
                        raise BalagError('Canonical source changed after field planning.')
                    write_json(stage/'plan.json',value)
                    for name,call in (
                        ('field',lambda:_encode(root,request,value,stage)),
                        ('speakers-and-stereo',lambda:_decode(value,stage))):
                        call()
                        emit('field-export','complete',item=name)
                    runtime,tail = _binaural(root,value,stage)
                    emit('field-export','complete',item='measured-binaural')
                    _auditions(value,stage)
                    if jobs._stage(root,'render',request,None)!=source:
                        raise BalagError('Canonical source changed during field rendering.')
                from .spatial_sofa import descriptor
                declared = descriptor()
                (stage/'ATTRIBUTION.txt').write_text(declared['attribution']+'\n'+declared['license_id']+'\n'+declared['source']+'\n')
                labels = {'field':['W','Y','Z','X'],'speakers':[s['id'] for s in value['decoder']['speakers']],
                          'stereo':['left','right'],'stereo-gain':['left','right'],
                          'binaural':['left-ear','right-ear'],'binaural-gain':['left-ear','right-ear']}
                artifacts,observed = {},{}
                for name in WAVS:
                    channels = len(labels[name])
                    mask = 0 if name in ('field','speakers') else 3
                    artifacts[name] = {'file':name+'.wav','channel_labels':labels[name],
                                       'geometry':wave_info(stage/(name+'.wav'),value['frames'],channels,channel_mask=mask)}
                    observed[name] = _observe(stage/(name+'.wav'),channels)
                for kind in ('stereo','binaural'):
                    artifacts[kind+'-mp3'] = {'file':kind+'.mp3','source_role':kind+'-gain',
                        'gain_db':value['audition_gain_db']['stereo_diagnostic' if kind=='stereo' else kind],
                        'codec':mp3_info(stage/(kind+'.mp3'),frames=value['frames'])}
                from importlib.metadata import version
                from .runtime import executable
                libraries = {n:version(n) for n in ('numpy','scipy','soundfile','pyloudnorm')}
                record = {'schema_version':1,'contract':'spatial-static-field-export-v1','plan_id':value['id'],
                    'implementation':identity(),'geometry':{'sample_rate':48000,'frames':value['frames']},
                    'artifacts':artifacts,'files':{n:jobs._hash_file(stage/n) for n in sorted(FILES)},
                    'filter_runtime':runtime,'dropped_tail_sample_peak':tail,'observed':observed,
                    'runtime':{'libraries':libraries,'ffmpeg':jobs._hash_file(Path(executable('ffmpeg')),maximum=128*1024**2)},
                    'processing':{'block_frames':BLOCK,'quantization':'Canonical float32 field then float32 speakers before FIR decode.',
                                  'matrix_order':'Float64 multiply/add in fixed W,Y,Z,X order, then one float32 quantization.',
                                  'fir_history':'Complete finite source history at each global65536-frame boundary.',
                                  'stereo':'Head-relative diagnostic L=(W+Y)/2 R=(W-Y)/2; front/back ambiguity retained.'},
                    'scope':'First-order angular approximation and declared virtual-speaker measured-head decode. No bass management, playback-room simulation, live tracking, personalized hearing or Atmos.'}
                write_json(stage/'receipt.json',{**record,'id':digest(record)})
                read_export(stage)
            _publish_new(stage,output)
        except BaseException:
            # Keep completed/partial DSP evidence on the worker, explicitly
            # outside the closed export contract. It is never a cache hit.
            retained = output.with_name(output.name+'-incomplete-'+uuid.uuid4().hex[:12])
            if stage.is_dir():
                shutil.move(stage,retained)
            raise
    return {'execution':'complete','export':inspect_export(output,max_bytes=131072)}
