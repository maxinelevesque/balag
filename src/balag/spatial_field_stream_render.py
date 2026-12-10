"""Guarded global-clock FOA motion/projection and saved-speaker FIR rendering."""

from collections import OrderedDict
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import uuid

from .errors import BalagError
from .project import digest
from .spatial_field_stream import plan, _clock, control_sample, KERNEL_FRAMES, same_source_plan
from .spatial_production_scene import control_intervals
from .spatial_field_stream_export import read_export, inspect_export, files_for
from .spatial_field_stream_media import context_header, kernel_header, context_info, kernel_info
from .spatial_field_export import WAVS, write_json
from .spatial_field_render import _writer, _write, _observe, _auditions, BLOCK
from .spatial_field_wave import inspect as wave_info


def identity(*, processed=False):
    names = ('spatial_field_stream.py', 'spatial_field_stream_media.py', 'spatial_field_stream_export.py',
             'spatial_field_stream_render.py', 'spatial_field_render.py', 'spatial_field_export.py',
             'spatial_field_wave.py', 'spatial_field_math.py', 'spatial_geometry.py', 'spatial_sofa.py',
             'spatial_trajectory.py', 'spatial_production_scene.py', 'spatial_projection_scene.py',
             'spatial_media.py', 'spatial_field_transport.py', 'analysis.py', 'runtime.py',
             'spatial_field_room.py', 'spatial_field_room_render.py', 'spatial_room_geometry.py',
             'spatial_field_statistics.py')
    if processed:
        names += ('spatial_processed_field.py', 'spatial_processed_scene.py', 'spatial_ensemble_scene.py', 'processed_source.py')
    files = {n: hashlib.sha256((Path(__file__).parent/n).read_bytes()).hexdigest() for n in names}
    contract = 'spatial-processed-field-renderer-v1' if processed else 'spatial-field-stream-renderer-v1'
    return {'contract': contract, 'files_sha256': files, 'id': digest(files)}


def _control_cache(value):
    cache = OrderedDict()

    def at(frame):
        if frame not in cache:
            cache[frame] = control_sample(value['scene'], value['profile'], frame)
            if len(cache) > 16:
                cache.popitem(last=False)
        cache.move_to_end(frame)
        return cache[frame]
    return at


def _source_files(stack, root, request, value):
    import numpy as np
    import soundfile as sf
    from .job_worker import _receipt_files
    from .spatial_field_stream import _legs
    inputs = _receipt_files(root, request, 'render')
    legs = _legs(value['scene'])
    point_files = {n for leg in legs if leg['requires_identical_stereo'] for n in leg['files']}
    readers = {}
    source_frames = (value['clock']['source_clock']['file_frames'][1]
                     if value['scene']['schema_version'] in (7, 8) else value['work']['source_frames'])
    for name in value['source_files']:
        reader = stack.enter_context(sf.SoundFile(inputs[name]))
        if (reader.frames, reader.channels, reader.samplerate) != (source_frames, 2, 48000):
            raise BalagError('Field stream canonical source has different actual geometry.')
        for block in reader.blocks(blocksize=BLOCK, dtype='float64', always_2d=True):
            if not np.isfinite(block).all() or (name in point_files and not np.array_equal(block[:, 0], block[:, 1])):
                raise BalagError('Field stream needs finite source PCM and exact identical stereo for point legs.')
        readers[name] = reader
    return readers


def _mono(readers, source, first, last):
    import numpy as np
    stereo = np.zeros((last-first, 2), dtype=np.float64)
    for name in source['files']:
        readers[name].seek(first)
        data = readers[name].read(last-first, dtype='float64', always_2d=True)
        if data.shape != stereo.shape or not np.isfinite(data).all():
            raise BalagError('Field stream source changed or became nonfinite.')
        stereo += data
    left, right = source['matrix']
    if (left, right) == (1, 0):
        return stereo[:, 0].copy()
    if (left, right) == (.5, .5):
        return (stereo[:, 0]+stereo[:, 1])*.5
    return stereo[:, 0]*left+stereo[:, 1]*right


def _encode(value, readers, support, at):
    if value['scene']['schema_version'] == 4:
        from .spatial_field_room_render import encode
        return encode(value,readers,support,_mono,_writer,_write)
    import numpy as np
    first, last = value['work']['source_support_frames']
    origin = value['clock']['source_clock']['original_frame_at_file_zero'] if value['scene']['schema_version'] in (7, 8) else 0
    clock = _clock(value['scene'], value['work']['source_frames'], value['profile'])
    with _writer(support/'field.wav', last-first, 4, 0) as destination:
        for interval in control_intervals(clock, first_frame=first, last_frame=last):
            start, next_frame = interval['control_frames']
            end = interval['work_frames'][1]
            a, b = at(start), at(next_frame)
            alpha = np.arange(end-start, dtype=np.float64)/(next_frame-start)
            received = np.zeros((end-start, 4), dtype=np.float64)
            for left, right in zip(a['sources'], b['sources']):
                mono = _mono(readers, left, start-origin, end-origin)
                c0 = np.asarray(left['coefficients'], dtype=np.float64)
                c1 = np.asarray(right['coefficients'], dtype=np.float64)
                coefficients = c0[None, :]+alpha[:, None]*(c1-c0)[None, :]
                received += mono[:, None]*coefficients
            low, high = interval['output_frames']
            _write(destination, received[low-start:high-start])


def _speakers(value, support):
    import numpy as np
    import soundfile as sf
    first, last = value['work']['source_support_frames']
    weights = np.asarray(value['decoder']['matrix_speaker_by_acn'], dtype=np.float64)
    with sf.SoundFile(support/'field.wav') as reader, _writer(support/'speakers.wav', last-first, len(weights), 0) as target:
        for raw in reader.blocks(blocksize=BLOCK, dtype='float64', always_2d=True):
            result = np.zeros((len(raw), len(weights)), dtype=np.float64)
            for channel in range(4):
                result += raw[:, channel, None]*weights[None, :, channel]
            _write(target, result)


def _copy_pcm(source, destination, first, count, channels):
    source.seek(80+first*channels*4)
    remaining = count*channels*4
    while remaining:
        block = source.read(min(1024**2, remaining))
        if not block:
            raise BalagError('Truncated saved field/speaker context.')
        destination.write(block)
        remaining -= len(block)


def _select(value, support, output):
    first, last = value['profile']['output_frames']
    history, end = value['work']['source_support_frames']
    for role, channels in (('field', 4), ('speakers', len(value['decoder']['speakers']))):
        with (support/(role+'.wav')).open('rb') as source, _writer(output/(role+'.wav'), last-first, channels, 0) as target:
            _copy_pcm(source, target, first-history, last-first, channels)
    channels = len(value['decoder']['speakers'])
    with (support/'speakers.wav').open('rb') as source, (output/'speaker-context.bin').open('xb') as target:
        target.write(context_header(value['work'], channels))
        _copy_pcm(source, target, 0, first-history, channels)
        _copy_pcm(source, target, last-history, end-last, channels)


def _stereo(value, support, output, at):
    import numpy as np
    import soundfile as sf
    first, last = value['profile']['output_frames']
    history = value['work']['source_support_frames'][0]
    clock = _clock(value['scene'], value['work']['source_frames'], value['profile'])
    with sf.SoundFile(support/'field.wav') as reader, _writer(output/'stereo.wav', last-first, 2, 3) as target:
        for interval in control_intervals(clock, first_frame=first, last_frame=last):
            start, next_frame = interval['control_frames']
            end = interval['work_frames'][1]
            # Support begins before this original global control interval.
            reader.seek(start-history)
            field = reader.read(end-start, dtype='float64', always_2d=True)
            if field.shape != (end-start, 4):
                raise BalagError('Incomplete saved field interval for diagnostic decoding.')
            left = np.asarray(at(start)['stereo_matrix_left_right_by_acn'], dtype=np.float64)
            right = np.asarray(at(next_frame)['stereo_matrix_left_right_by_acn'], dtype=np.float64)
            alpha = np.arange(end-start, dtype=np.float64)/(next_frame-start)
            result = np.zeros((end-start, 2), dtype=np.float64)
            for channel in range(4):
                weights = left[None, :, channel]+alpha[:, None]*(right-left)[None, :, channel]
                result += field[:, channel, None]*weights
            low, high = interval['output_frames']
            _write(target, result[low-start:high-start])


def _filters(root, value, output, at):
    import numpy as np
    from .job_spatial import input_names
    from .spatial_sofa import SofaFilters
    first, last = value['profile']['output_frames']
    intervals = control_intervals(_clock(value['scene'], value['work']['source_frames'], value['profile']),
                                  first_frame=first, last_frame=last)
    frames = sorted({f for row in intervals for f in row['control_frames']})
    indices, rows, controls = {}, [], []
    with SofaFilters(root/input_names()[0], 48000) as receiver, (output/'kernels.f32').open('xb') as bank:
        if receiver.frames != KERNEL_FRAMES:
            raise BalagError('Field stream actual filter length differs from the qualified558taps.')
        bank.write(kernel_header(value['work']['unique_filter_directions']))
        for frame in frames:
            mapping = []
            for speaker in at(frame)['measured_decode_directions']:
                direction = speaker['head_direction_unit']
                key = tuple(direction)
                if key not in indices:
                    kernel = receiver.filter(direction)
                    if kernel['frames'] != KERNEL_FRAMES or kernel['delays_seconds'] != [0, 0]:
                        raise BalagError('Field stream requires qualified equal-length zero-delay measured filters.')
                    indices[key] = len(rows)
                    bank.write(np.asarray(kernel['coefficients'], dtype='<f4').tobytes())
                    rows.append({k: v for k, v in kernel.items() if k != 'coefficients'})
                mapping.append(indices[key])
            controls.append({'frame': frame, 'kernel_indices': mapping})
        runtime = receiver.metadata
    if len(rows) != value['work']['unique_filter_directions']:
        raise BalagError('Field stream actual unique-query count differs from preflight.')
    filters = {'contract': 'spatial-field-stream-kernel-bank-v1', 'plan_id': value['id'],
               'runtime': runtime, 'kernels': rows, 'controls': controls}
    write_json(output/'filters.json', filters, maximum=value['work']['budget']['maximum_metadata_bytes'])
    return filters


def _binaural(value, support, output, filters, *, room_tail=None):
    import numpy as np
    import soundfile as sf
    from scipy.signal import oaconvolve
    first, last = value['profile']['output_frames']
    support_first = value['work']['source_support_frames'][0]
    clock = _clock(value['scene'], value['work']['source_frames'], value['profile'])
    controls = {r['frame']: r['kernel_indices'] for r in filters['controls']}
    cache = OrderedDict()
    with sf.SoundFile(support/'speakers.wav') as source, (output/'kernels.f32').open('rb') as bank, \
            _writer(output/'binaural.wav', last-first, 2, 3) as target:
        def kernel(index):
            if index not in cache:
                bank.seek(64+index*2*KERNEL_FRAMES*4)
                raw = bank.read(2*KERNEL_FRAMES*4)
                if len(raw) != 2*KERNEL_FRAMES*4:
                    raise BalagError('Truncated saved field filter-bank row.')
                cache[index] = np.frombuffer(raw, dtype='<f4').astype(np.float64).reshape(2, KERNEL_FRAMES)
                if len(cache) > 64:
                    cache.popitem(last=False)
            cache.move_to_end(index)
            return cache[index]
        for interval in control_intervals(clock, first_frame=first, last_frame=last):
            start, next_frame = interval['control_frames']
            end = interval['work_frames'][1]
            history = max(0, start-KERNEL_FRAMES+1)
            source.seek(history-support_first)
            raw = source.read(end-history, dtype='float64', always_2d=True)
            if raw.shape != (end-history, len(value['decoder']['speakers'])):
                raise BalagError('Field stream saved speaker history is incomplete.')
            result = np.zeros((end-start, 2), dtype=np.float64)
            alpha = np.arange(end-start, dtype=np.float64)/(next_frame-start)
            for speaker in range(raw.shape[1]):
                indices = [controls[f][speaker] for f in (start, next_frame)]
                a, b = [kernel(i) for i in indices]
                for ear in (0, 1):
                    left = oaconvolve(raw[:, speaker], a[ear], mode='full')[start-history:end-history]
                    if indices[0] == indices[1]:
                        values = left
                    else:
                        right = oaconvolve(raw[:, speaker], b[ear], mode='full')[start-history:end-history]
                        values = left+alpha*(right-left)
                    result[:, ear] += values
            low, high = interval['output_frames']
            _write(target, result[low-start:high-start])
        if value['scene']['schema_version'] == 4:
            from .spatial_field_room_render import final_tail
            return final_tail(value,source,support_first,output,kernel,controls[max(controls)],room_tail)
        if last != value['work']['source_frames']:
            return {'kind': 'explicit-crop-with-retained-speaker-context', 'sample_peak': None}
        history = max(0, last-KERNEL_FRAMES+1)
        source.seek(history-support_first)
        raw = source.read(last-history, dtype='float64', always_2d=True)
        tail = np.zeros((KERNEL_FRAMES-1, 2), dtype=np.float64)
        for speaker, index in enumerate(controls[last-1]):
            k = kernel(index)
            for ear in (0, 1):
                tail[:, ear] += oaconvolve(raw[:, speaker], k[ear], mode='full')[len(raw):len(raw)+KERNEL_FRAMES-1]
        peak = float(np.max(np.abs(tail), initial=0))
        if peak > 1e-7:
            raise BalagError('Field stream held-final-kernel tail exceeds1e-7; extend the canonical source.')
        return {'kind': 'held-final-kernel-actual-discarded-tail', 'sample_peak': peak}


def render(job, profile, output):
    from .spatial_binaural import _guard
    _guard()  # Before any input/output path, numerical import or native lookup.
    return _render(job, plan(job, profile), output)


def render_processed(job, scene, profile, receiver, output):
    from .spatial_binaural import _guard
    _guard()
    from .spatial_processed_field import plan as processed_plan
    return _render(job, processed_plan(job, scene, profile, receiver), output, receiver=receiver)


def _render(job, value, output, *, receiver=None):
    from .spatial_binaural import _guard
    _guard()
    from . import jobs
    from .authoring import _directory
    from .job_transport import _publish_new
    from .runtime import audio_job, executable
    from .spatial_media import mp3_info
    from .spatial_sofa import descriptor
    from .progress import emit
    from importlib.metadata import version
    processed = value['scene']['schema_version'] in (7, 8)
    if processed:
        from .spatial_processed_field import validate_plan, same_source_plan as same_plan
        validate_plan(value)
    else:
        same_plan = same_source_plan
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.is_relative_to(_directory(job)):
        raise BalagError('Field stream derivatives must be outside the immutable source job.')
    if output.exists() or output.is_symlink():
        existing, stored = read_export(output)
        if not same_plan(stored,value):
            raise BalagError('Existing field stream binds different source/profile/work; choose a new output.')
        return {'execution': 'not_started_complete_export', 'preserved_implementation':existing['implementation']['id'],
                'current_implementation':identity(processed=processed)['id'], 'export': inspect_export(output, max_bytes=131072)}
    with tempfile.TemporaryDirectory(prefix='.field-stream-', dir=output.parent) as folder:
        stage, support = Path(folder)/'export', Path(folder)/'support'
        stage.mkdir()
        support.mkdir()
        try:
            with audio_job(), jobs._locked(job) as root, ExitStack() as stack:
                request = jobs._request(root)
                source = jobs._stage(root, 'render', request, None)
                if source['receipt_id'] != value['source_render_receipt_id']:
                    raise BalagError('Canonical source changed after field stream planning.')
                write_json(stage/'plan.json', value)
                readers = _source_files(stack, root, request, value)
                at = _control_cache(value)
                room_tail = _encode(value, readers, support, at)
                emit('field-stream', 'complete', item='global-field')
                _speakers(value, support)
                _select(value, support, stage)
                _stereo(value, support, stage, at)
                emit('field-stream', 'complete', item='saved-speakers-and-context')
                if processed:
                    from .spatial_processed_field import receiver_inputs
                    if receiver_inputs(receiver) != value['hrtf_inputs']:
                        raise BalagError('Processed field receiver changed after planning.')
                filters = _filters(Path(receiver) if processed else root, value, stage, at)
                tail = _binaural(value, support, stage, filters, room_tail=room_tail)
                emit('field-stream', 'complete', item='global-measured-binaural')
                first, last = value['profile']['output_frames']
                count = last-first
                _auditions({'frames': count, 'id': value['id'], 'audition_gain_db': value['audition_gain_db']}, stage)
                declared = descriptor()
                (stage/'ATTRIBUTION.txt').write_text(declared['attribution']+'\n'+declared['license_id']+'\n'+declared['source']+'\n')
                labels = {'field': ['W', 'Y', 'Z', 'X'], 'speakers': [s['id'] for s in value['decoder']['speakers']],
                          'stereo': ['left', 'right'], 'stereo-gain': ['left', 'right'],
                          'binaural': ['left-ear', 'right-ear'], 'binaural-gain': ['left-ear', 'right-ear']}
                artifacts, observed = {}, {}
                for role in WAVS:
                    channels = len(labels[role])
                    geometry = wave_info(stage/(role+'.wav'), count, channels, channel_mask=0 if role in ('field', 'speakers') else 3)
                    artifacts[role] = {'file': role+'.wav', 'channel_labels': labels[role], 'geometry': geometry}
                    observed[role] = _observe(stage/(role+'.wav'), channels)
                artifacts['speaker-context'] = {'file': 'speaker-context.bin',
                    'geometry': context_info(stage/'speaker-context.bin', value['work'], len(value['decoder']['speakers']))}
                from .job_spatial import input_names
                artifacts['kernel-bank'] = {'file': 'kernels.f32', 'geometry': kernel_info(
                    stage/'kernels.f32', filters['kernels'], value['work'],
                    dataset_sha256=value['hrtf_inputs'][input_names()[0]]['sha256'])}
                if value['scene']['schema_version'] == 4:
                    from .spatial_field_room import tail_info,TAIL_FILE
                    artifacts['room-tail'] = {'file':TAIL_FILE,'geometry':tail_info(stage/TAIL_FILE,value)}
                for kind in ('stereo', 'binaural'):
                    artifacts[kind+'-mp3'] = {'file': kind+'.mp3', 'source_role': kind+'-gain',
                        'gain_db': value['audition_gain_db']['stereo_diagnostic' if kind == 'stereo' else kind],
                        'codec': mp3_info(stage/(kind+'.mp3'), frames=count)}
                if jobs._stage(root, 'render', request, None) != source:
                    raise BalagError('Canonical source changed during field stream work.')
                if processed and receiver_inputs(receiver) != value['hrtf_inputs']:
                    raise BalagError('Processed field receiver changed during rendering.')
                record = {'schema_version': 1 if processed else 2,
                    'contract': 'spatial-processed-field-export-v1' if processed else 'spatial-field-stream-export-v1', 'plan_id': value['id'],
                    'implementation': identity(processed=processed), 'geometry': {'sample_rate': 48000, 'frames': count, 'source_output_frames': [first, last]},
                    'artifacts': artifacts, 'files': {n: jobs._hash_file(stage/n) for n in sorted(files_for(value))},
                    'filter_runtime': filters['runtime'], 'tail': tail, 'observed': observed,
                    'runtime': {'libraries': {n: version(n) for n in ('numpy', 'scipy', 'soundfile', 'pyloudnorm')},
                                'ffmpeg': jobs._hash_file(Path(executable('ffmpeg')), maximum=128*1024**2)},
                    'processing': value['work']['policy'],
                    'scope': 'Sampled first-order moving-origin field and saved-speaker reference decode. No continuous trajectory proof, field translation, physical SPL, live tracking or Atmos.'}
                write_json(stage/'receipt.json', {**record, 'id': digest(record)})
                read_export(stage)
            _publish_new(stage, output)
        except BaseException:
            retained = output.with_name(output.name+'-incomplete-'+uuid.uuid4().hex[:12])
            if Path(folder).is_dir():
                shutil.move(folder, retained)
            raise
    return {'execution': 'complete', 'export': inspect_export(output, max_bytes=131072)}
