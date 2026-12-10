"""Bounded ensemble energy proxies, separate from source truth and listening.

Heavy calls use the existing serial/memory guard. No numeric imports occur here
until execution; these internal features are not a complete public report yet.
"""
import math
from numbers import Integral

from .analysis import _audio_modules
from .ensemble import BANDS, FFT_SIZE, HOP, MAX_CELLS, MAX_WINDOW_SECONDS
from .errors import BalagError
from .runtime import serial_audio_job

FLOOR_POWER = 1e-10


def _db_power(value):
    return 10 * math.log10(value) if value > 0 else None


@serial_audio_job
def features(audio, rate):
    """Return dense-hop log-band mean stereo power and small measured summaries.

    Each FFT bin is normalized to window-weighted mean-square units; its
    one-sided power is averaged across channels before log-band summation. The
    analyzed window is zero-padded at its own edges. This is not pitch extraction,
    perceptual masking, loudness weighting or a continuous-source decomposition.
    """
    np, _, signal = _audio_modules()
    if (isinstance(rate, bool) or not isinstance(rate, Integral) or not 8000 <= rate <= 384000
            or not isinstance(audio, np.ndarray) or audio.dtype.kind != 'f'
            or audio.ndim not in (1, 2)):
        raise BalagError('Ensemble audio needs a real floating mono/stereo array and an integer8000..384000Hz rate.')
    rate = int(rate)
    if audio.ndim == 1:
        audio = audio[:, None]
    frames = len(audio)
    if (audio.shape[1] not in (1, 2) or not 8 <= frames <= MAX_CELLS * HOP
            or frames / rate > MAX_WINDOW_SECONDS):
        raise BalagError('Ensemble audio exceeds mono/stereo or120s/8192cell bounds.')
    square_sum = 0.0
    for start in range(0, frames, 65536):
        block = audio[start:start + 65536].astype(np.float64)
        if not np.isfinite(block).all() or float(np.max(np.abs(block))) > 1e100:
            raise BalagError('Ensemble audio must have finite bounded samples.')
        square_sum += float(np.sum(block * block))
    mean_square = square_sum / (frames * audio.shape[1])
    centers = np.arange(0, frames, HOP)
    window = signal.windows.hann(FFT_SIZE, sym=False)
    norm = FFT_SIZE * float(np.sum(window * window))
    frequencies = np.fft.rfftfreq(FFT_SIZE, 1 / rate)
    edges = np.geomspace(20, min(20000, rate / 2), BANDS + 1)
    indices = np.searchsorted(edges, frequencies, side='right') - 1
    indices[frequencies == edges[-1]] = BANDS - 1
    valid = (frequencies >= edges[0]) & (frequencies <= edges[-1])
    power = np.zeros((BANDS, len(centers)), dtype=np.float64)
    half = FFT_SIZE // 2
    for column, center in enumerate(centers):
        left, right = max(0, center - half), min(frames, center + half)
        block = np.zeros((FFT_SIZE, audio.shape[1]), dtype=np.float64)
        offset = left - (center - half)
        block[offset:offset + right - left] = audio[left:right]
        spectrum = np.fft.rfft(block * window[:, None], axis=0)
        values = (spectrum.real ** 2 + spectrum.imag ** 2).mean(axis=1) / norm
        values[1:-1] *= 2
        power[:, column] = np.bincount(indices[valid], weights=values[valid], minlength=BANDS)
    # An onset candidate is an energy rise, not a claimed note/percussion hit.
    step = max(1, round(rate * .02))
    last_power, last_onset, count = 0.0, -math.inf, 0
    rms_times, rms_values = [], []
    for first in range(0, frames, step):
        block = audio[first:first + step].astype(np.float64)
        value = float(np.mean(block * block))
        moment = first / rate
        if (value > FLOOR_POWER and value >= max(last_power * 10 ** .6, FLOOR_POWER)
                and moment - last_onset >= .04 - 1e-12):
            count += 1
            last_onset = moment
        rms_times.append(moment)
        rms_values.append(math.sqrt(value))
        last_power = value
    return {'times': centers / rate, 'band_edges_hz': edges, 'power': power,
        'rms_times': np.asarray(rms_times), 'rms_values': np.asarray(rms_values),
        'summary': {'frames': frames, 'sample_rate': rate, 'duration_seconds': frames / rate,
            'rms_dbfs': _db_power(mean_square), 'mean_square': mean_square,
            'band_power_mean': float(power.sum() / len(centers)),
            'energy_rise_candidates': count, 'energy_rise_density_hz': count / (frames / rate),
            'spectral_window_seconds': FFT_SIZE / rate, 'hop_seconds': HOP / rate,
            'limitations': ['Source targets are separate from measured spectral power.',
                'Hann windows smear nearby events; measurement edges are zero-padded.',
                '64log bands reduce frequency resolution; FFT bins may leave low bands empty.',
                '20ms6dB energy rises with40msrefractory are onset candidates, not note labels.']}}


@serial_audio_job
def overlap(left, right):
    """Level-aware simultaneous energy proxy; no perceptual masking assertion."""
    np, _, _ = _audio_modules()
    a, b = left['power'], right['power']
    if (a.shape != b.shape or not np.array_equal(left['times'], right['times'])
            or not np.array_equal(left['band_edges_hz'], right['band_edges_hz'])):
        raise BalagError('Ensemble overlap requires the exact same analysis grid.')
    sa, sb = float(np.sum(a)), float(np.sum(b))
    common = float(np.minimum(a, b).sum())
    cells = a.shape[1]
    active_a, active_b = sa / cells > FLOOR_POWER, sb / cells > FLOOR_POWER
    return {'mean_power_a': sa / cells, 'mean_power_b': sb / cells,
        'shared_power_mean': common / cells, 'shared_power_dbfs': _db_power(common / cells),
        'shared_fraction': min(1, max(0, 2 * common / (sa + sb))) if active_a or active_b else None,
        'exclusive_fraction_a': min(1, max(0, 1 - common / sa)) if active_a else None,
        'exclusive_fraction_b': min(1, max(0, 1 - common / sb)) if active_b else None,
        'above_floor_a': active_a, 'above_floor_b': active_b,
        'scope': 'Simultaneous absolute log-band power and energy fractions; not audibility, source separation or perceptual masking.'}
