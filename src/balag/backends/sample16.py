"""SuperCollider lowering for neutral multisample maps; no selection inside DSP."""
import math

from ..project import digest


def as_audio(value, ugens):
    from supriya.ugens.core import ConstantProxy
    if isinstance(value, (int, float, ConstantProxy)):
        return ugens.DC.ar(source=float(value))
    return value if value.calculation_rate == 2 else ugens.K2A.ar(source=value)


def audio_pair(signal, ugens):
    """Silent literal arithmetic still needs audio buffers at stereo UGens."""
    from supriya.ugens.core import ConstantProxy, UGenVector
    channels = [signal, signal] if isinstance(signal, (int, float, ConstantProxy)) else signal
    return UGenVector(*(as_audio(value, ugens) for value in channels))


def controls():
    return {'sample_root_frequency': 440, 'sample_zone_gain': 1, 'sample_mono_gain': 1,
        'sample_loop_start': 0, 'sample_loop_end': 1, 'sample_loop_xfade': 0,
        'sample_loop_on': 0, 'sample_frames': 2}


def lower(patch, builder, values, ugens, Envelope, processing_rate, graph):
    def resolve(value):
        return values[value] if isinstance(value, str) else value
    looping = builder['sample_loop_on']
    crossfade = builder['sample_loop_xfade']
    end = builder['sample_loop_end']
    start = builder['sample_loop_start']
    # Phasor wraps values below start as well as above end, so start>0 cannot
    # preserve a sample's prelude even with a reset to0. Keep its range at0..P,
    # use an unwrapped counter only for the first pass, then map the bounded
    # phase to start+crossfade..end. DC trigger selects audio-rate increment
    # handling, including held pitch/glide, without adding spurious resets.
    ratio = values['$frequency'] / builder['sample_root_frequency']
    period = (end - start - crossfade).max(1)
    cycle = ugens.Phasor.ar(trigger=ugens.DC.ar(source=0),
        rate=ratio * ugens.BufRateScale.kr(buffer_id=builder['buffer_id']),
        start=0, stop=period, reset_pos=0)
    prelude = ugens.Sweep.ar(trigger=0, rate=ratio * ugens.BufSampleRate.kr(buffer_id=builder['buffer_id']))
    wrapped = start + crossfade + ((cycle - start - crossfade) % period)
    phase = ugens.Select.ar(selector=looping * (prelude >= end), sources=[prelude, wrapped])
    weight = ((phase - (end - crossfade)) / crossfade.max(1)).clip(0, 1) * looping * (crossfade > 0)
    main = ugens.BufRd.ar(channel_count=2, buffer_id=builder['buffer_id'], phase=phase, loop=0, interpolation=2)
    alternate = ugens.BufRd.ar(channel_count=2, buffer_id=builder['buffer_id'],
        phase=start + phase - (end - crossfade), loop=0, interpolation=2)
    alive = (looping + (phase < builder['sample_frames'])).clip(0, 1)
    signal = (main * (1 - weight) + alternate * weight) * alive
    signal *= builder['sample_mono_gain'] * builder['sample_zone_gain'] * resolve(patch.get('sample_gain', 1))
    if 'hybrid_gain' in patch:
        if 'operators' in patch:
            from .operators10 import lower as hybrid
            synthesized = hybrid(patch, builder, values, ugens, Envelope,
                key_frequency=values.get('$nominal_frequency', values['$frequency']))
        elif 'excitation' in patch:
            from .resonance11 import lower as hybrid
            synthesized = hybrid(patch, builder, values, ugens, Envelope, processing_rate)
        elif 'spectrum' in patch:
            from .waveforms12 import lower as hybrid
            synthesized = hybrid(patch, builder, values, ugens, processing_rate)
        else:
            synthesized = graph(patch, values, ugens)
        # Synth body is mono; its explicit hybrid gain feeds equal-power center
        # stereo before the shared voice processors/envelope/pan.
        source = as_audio(synthesized * resolve(patch['hybrid_gain']), ugens)
        signal += ugens.Pan2.ar(source=source, position=0)
    return audio_pair(signal, ugens)


def arguments(choice, assets):
    geometry = assets[choice['sample']]['geometry']
    loop = choice['loop']
    return {'sample_root_frequency': 440 * 2 ** ((choice['root_midi'] - 69) / 12),
        'sample_zone_gain': 10 ** (choice['gain_db'] / 20),
        'sample_mono_gain': 1 / math.sqrt(2) if geometry['channels'] == 1 else 1,
        'sample_loop_start': loop['start_frame'] if loop else 0,
        'sample_loop_end': loop['end_frame'] if loop else geometry['frames'],
        'sample_loop_xfade': loop['crossfade_frames'] if loop else 0,
        'sample_loop_on': int(loop is not None), 'sample_frames': geometry['frames']}


def release_definition(patch, SynthDefBuilder, ugens):
    with SynthDefBuilder(buffer_id=0, frequency=440, root_frequency=440, amplitude=.1,
                         pan=0, mono_gain=1, zone_gain=1) as builder:
        signal = ugens.PlayBuf.ar(channel_count=2, buffer_id=builder['buffer_id'],
            rate=ugens.BufRateScale.kr(buffer_id=builder['buffer_id']) * builder['frequency'] / builder['root_frequency'],
            loop=0, done_action=2)
        signal = ugens.Balance2.ar(left=signal[0], right=signal[1], position=builder['pan'])
        ugens.OffsetOut.ar(bus=0, source=signal * builder['amplitude'] * builder['mono_gain'] * builder['zone_gain'])
    return builder.build(name='balag_release_' + digest(patch)[:16])
