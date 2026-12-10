"""Explicit beat-coordinate feedforward delay; pure binding, guarded streaming DSP.

This is used only when a resolved musical-time map is passed. Legacy delays keep
their original rounded fixed-frame implementation. No audio libraries at import.
"""
import math

from .errors import BalagError
from .musical_time import MusicalTime

CONTRACT = 'beat-coordinate-delay-v1'
POLICY = {'contract': CONTRACT, 'read_mode': 'output_beat_minus_tap_distance',
          'interpolation': 'linear_sample', 'before_project': 'silence',
          'controls_at': 'output_frame', 'normalization': 'none',
          'boundary_tolerance_quarters': 1e-12}


def bind(timeline, sample_rate):
    if not isinstance(timeline, MusicalTime):
        raise BalagError('Beat delay needs a resolved MusicalTime map.')
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise BalagError('Beat delay sample rate must be integer8000..96000.')
    # Validate even callers constructing the frozen dataclass directly.
    MusicalTime.from_resolved(timeline.resolved())
    return {**POLICY, 'time_map': timeline.resolved(), 'sample_rate': sample_rate,
            'project_frames': round(timeline.duration * sample_rate)}


def validate(binding, sample_rate, tempo, frames):
    expected = set(POLICY) | {'time_map', 'sample_rate', 'project_frames'}
    if (not isinstance(binding, dict) or set(binding) != expected
            or any(binding[k] != v for k, v in POLICY.items())
            or type(binding['sample_rate']) is not int or binding['sample_rate'] != sample_rate
            or type(binding['project_frames']) is not int or binding['project_frames'] != frames):
        raise BalagError('Beat-delay binding/policy/rate/project frames disagree.')
    timeline = MusicalTime.from_resolved(binding['time_map'])
    if timeline.tempo != tempo or round(timeline.duration * sample_rate) != frames:
        raise BalagError('Beat-delay time map disagrees with the resolved project geometry.')
    return timeline


def read_seconds(timeline, output_seconds, distance_quarters):
    """Scalar reference: no source before beat0, and no independent frame rounding."""
    if type(distance_quarters) not in (int, float) or not math.isfinite(distance_quarters) or not 0 < distance_quarters <= 64:
        raise BalagError('Beat-delay distance must be finite and positive up to64quarters.')
    beat = timeline.beat_at(output_seconds) - distance_quarters
    return None if beat < -1e-12 else timeline.seconds_at(max(0, beat))


def _beats(timeline, seconds, np):
    if timeline.constant:
        return seconds * timeline.tempo / 60
    indices = np.searchsorted(timeline.seconds, seconds, side='right') - 1
    indices = np.clip(indices, 0, len(timeline.seconds) - 2)
    knots = np.asarray(timeline.beats)
    rates = np.asarray(timeline.spq)
    starts = np.asarray(timeline.seconds)
    elapsed = np.clip(seconds - starts[indices], 0, starts[indices + 1] - starts[indices])
    slope = (rates[indices + 1] - rates[indices]) / (knots[indices + 1] - knots[indices])
    value = knots[indices] + 2 * elapsed / (rates[indices] + np.sqrt(rates[indices] ** 2 + 2 * slope * elapsed))
    tail = seconds >= timeline.duration
    value[tail] = timeline.length + (seconds[tail] - timeline.duration) / timeline.spq[-1]
    return value


def _seconds(timeline, beats, np):
    if timeline.constant:
        return beats * 60 / timeline.tempo
    indices = np.searchsorted(timeline.beats, beats, side='right') - 1
    indices = np.clip(indices, 0, len(timeline.beats) - 2)
    knots = np.asarray(timeline.beats)
    rates = np.asarray(timeline.spq)
    starts = np.asarray(timeline.seconds)
    delta = beats - knots[indices]
    slope = (rates[indices + 1] - rates[indices]) / (knots[indices + 1] - knots[indices])
    value = starts[indices] + rates[indices] * delta + 0.5 * slope * delta * delta
    tail = beats >= timeline.length
    value[tail] = timeline.duration + (beats[tail] - timeline.length) * timeline.spq[-1]
    return value


def stage(source, output, effect, sample_rate, frames, final, np, sf):
    """Bounded random-access reads from the complete immutable upstream stage.

    Musical time is monotone: one output block pulls one contiguous span per tap.
    BPM limits bound the read span to about10blocks. No whole-song array or long
    delay ring is allocated. Crops must still be taken after full-stage rendering.
    """
    from .effects_dynamic import BLOCK_FRAMES, _values
    timeline = MusicalTime.from_resolved(effect['beat_delay']['time_map'])
    with sf.SoundFile(source) as reader:
        if (reader.samplerate, reader.channels, len(reader)) != (sample_rate, 2, frames):
            raise BalagError('Beat delay needs a complete fixed-length stereo upstream stage.')
        with sf.SoundFile(output, mode='w', samplerate=sample_rate, channels=2,
                          format='WAV', subtype='FLOAT' if final else 'DOUBLE') as writer:
            for start in range(0, frames, BLOCK_FRAMES):
                count = min(BLOCK_FRAMES, frames - start)
                reader.seek(start)
                dry = reader.read(count, dtype='float64', always_2d=True)
                if len(dry) != count:
                    raise BalagError('Beat-delay upstream ended before declared geometry.')
                wet = _values(effect, 'wet', start, count, np)
                decay = _values(effect, 'decay', start, count, np)
                result = dry * (1 - wet[:, None])
                beats = _beats(timeline, (start + np.arange(count, dtype='float64')) / sample_rate, np)
                for tap in range(1, effect['taps'] + 1):
                    wanted = beats - tap * effect['time_beats']
                    valid = wanted >= -1e-12
                    if not np.any(valid):
                        continue
                    positions = _seconds(timeline, np.maximum(wanted[valid], 0), np) * sample_rate
                    # Numerical roots can land a few ulps outside an exact frame.
                    positions = np.clip(positions, 0, frames - 1)
                    left = np.floor(positions).astype('int64')
                    right = np.minimum(left + 1, frames - 1)
                    first, stop = int(left[0]), int(right[-1]) + 1
                    if stop - first > 10 * count + 4:
                        raise BalagError('Beat-delay pull span exceeds the declared tempo bound.')
                    reader.seek(first)
                    material = reader.read(stop - first, dtype='float64', always_2d=True)
                    if len(material) != stop - first:
                        raise BalagError('Beat-delay read span is incomplete.')
                    fraction = positions - left
                    delayed = material[left - first] * (1 - fraction[:, None]) + material[right - first] * fraction[:, None]
                    coefficient = (wet * decay ** (tap - 1))[valid]
                    result[valid] += delayed * coefficient[:, None]
                writer.write(result)
