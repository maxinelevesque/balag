"""Remote static directional room encoding and complete finite ending evidence."""

from pathlib import Path

from .errors import BalagError
from .spatial_field_room import tail_header, tail_info, TAIL_FILE
from .spatial_field_stream import _clock
from .spatial_production_scene import control_intervals


def _guard():
    from .spatial_binaural import _guard as audio_guard
    audio_guard()


def _block(value, readers, first, last, mono):
    import numpy as np
    result = np.zeros((last-first,4),dtype=np.float64)
    frames = value['work']['source_frames']
    room = value['work']['room_field']
    for source in value['scene']['sources']:
        paths = room['paths'][source['id']]
        source_first = max(0,first-room['maximum_input_delay_frames'])
        source_last = min(last,frames)
        spec = {'files':['stem-'+t+'.wav' for t in source['signal']['tracks']], 'matrix':[1,0]}
        data = mono(readers,spec,source_first,source_last) if source_first < source_last else np.zeros(0,dtype=np.float64)
        for path in paths:
            if not path['active']:
                continue
            delayed = np.zeros(last-first,dtype=np.float64)
            base = path['integer_delay_frames']
            fraction = path['fractional_delay_weight']
            for delay,weight in ((base,1-fraction),(base+1,fraction)):
                if not weight:
                    continue
                indices = np.arange(first,last)-delay
                valid = (indices>=source_first)&(indices<source_last)
                delayed[valid] += data[indices[valid]-source_first]*weight
            result += delayed[:,None]*np.asarray(path['encoding_coefficients'],dtype=np.float64)[None,:]
    return result


def encode(value, readers, support, mono, writer, write):
    _guard()
    import numpy as np
    first,last = value['work']['source_support_frames']
    clock = _clock(value['scene'],value['work']['source_frames'],value['profile'])
    with writer(Path(support)/'field.wav',last-first,4,0) as destination:
        for interval in control_intervals(clock,first_frame=first,last_frame=last):
            start,end = interval['work_frames']
            result = _block(value,readers,start,end,mono)
            low,high = interval['output_frames']
            write(destination,result[low-start:high-start])
    if value['profile']['output_frames'][1] != value['work']['source_frames']:
        return None
    frames = value['work']['source_frames']
    length = value['work']['room_field']['held_final_tail_frames']
    # Zero-extended canonical source, including all delayed future field samples.
    result = _block(value,readers,frames,frames+length,mono).astype('<f4')
    if not np.isfinite(result).all():
        raise BalagError('Nonfinite room-field future pressure.')
    return result


def final_tail(value, source, support_first, output, kernel, indices, field):
    _guard()
    import numpy as np
    from scipy.signal import oaconvolve
    path = Path(output)/TAIL_FILE
    if value['profile']['output_frames'][1] != value['work']['source_frames']:
        if field is not None:
            raise BalagError('Cropped room field unexpectedly carries a final-source tail.')
        path.write_bytes(tail_header(value))
        return {'kind':'explicit-crop-with-retained-speaker-context','sample_peak':None}
    frames = value['work']['source_frames']
    count = value['work']['room_field']['held_final_tail_frames']
    if field is None or field.shape != (count,4) or field.dtype != np.dtype('<f4'):
        raise BalagError('Room field ending needs its actual bounded float32future pressure.')
    weights = np.asarray(value['decoder']['matrix_speaker_by_acn'],dtype=np.float64)
    speakers = np.zeros((count,len(weights)),dtype=np.float64)
    for c in range(4):
        speakers += field[:,c,None].astype(np.float64)*weights[None,:,c]
    speakers = speakers.astype('<f4')
    history = max(0,frames-557)
    source.seek(history-support_first)
    prefix = source.read(frames-history,dtype='float64',always_2d=True)
    if prefix.shape != (frames-history,len(weights)):
        raise BalagError('Room ending is missing the saved speaker FIR history.')
    actual = np.concatenate((prefix,speakers.astype(np.float64)),axis=0)
    ears = np.zeros((count,2),dtype=np.float64)
    for sp,index in enumerate(indices):
        k = kernel(index)
        for ear in (0,1):
            full = oaconvolve(actual[:,sp],k[ear],mode='full')
            ears[:,ear] += full[len(prefix):len(prefix)+count]
    ears = ears.astype('<f4')
    payload = np.concatenate((field,speakers,ears),axis=1).astype('<f4')
    if not np.isfinite(payload).all() or np.max(np.abs(payload),initial=0)>1e-7:
        raise BalagError('Room field/speaker/ear discarded tail exceeds1e-7; extend the canonical source.')
    with path.open('xb') as target:
        target.write(tail_header(value))
        target.write(payload.tobytes())
    observed = tail_info(path,value)
    return {'kind':'held-final-kernel-actual-discarded-tail',
            'sample_peak':max(observed['channel_sample_peak'][-2:])}
