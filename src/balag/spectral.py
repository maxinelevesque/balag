"""Direct, bounded constant-Q analysis; importing this module is lightweight.

This is a bank of variable-length complex projections, not an interpolated
STFT. Numeric modules are obtained only through analysis's RAM/thread guard.
"""

import math
from numbers import Integral, Real

from .analysis import MAX_AUDIO_FRAMES, _audio_modules
from .errors import BalagError
from .runtime import serial_audio_job

_MAX_RATE = 384_000
_ANALYSIS_RATE = 16_000
_MAX_SECONDS = 300
_MAX_FRAMES = 2048
_MAX_BINS = 384
_MAX_KERNEL = 65_536
_MAX_TERMS = 250_000_000
_BLOCK = 65_536


def _integer(value, name, upper):
    if isinstance(value, bool) or not isinstance(value, Integral) or not 1 <= value <= upper:
        raise BalagError(f"{name} must be an integer in 1..{upper}.")
    return int(value)


def _downsample_channel(audio, channel, down, np, signal):
    """Integer polyphase decimation with globally aligned blocks and FIR halos.

    SciPy's default resample_poly FIR has half-length 10 * down for up=1.
    A 32 * down halo keeps artificial block edges outside that support. Every
    block origin is a multiple of down, preserving the global sampling phase.
    Only one channel's <=300-second, <=16 kHz float64 result is held at a time.
    """
    if down == 1:
        return audio[:, channel]
    frames = len(audio)
    result = np.empty((frames + down - 1) // down, dtype=np.float64)
    step = (_BLOCK // down) * down
    halo = 32 * down
    for start in range(0, frames, step):
        end = min(start + step, frames)
        left, right = max(0, start - halo), min(frames, end + halo)
        block = audio[left:right, channel].astype(np.float64)
        filtered = signal.resample_poly(block, 1, down, padtype="constant")
        count = (end - start + down - 1) // down
        offset = (start - left) // down
        result[start // down : start // down + count] = filtered[offset : offset + count]
    return result


@serial_audio_job
def constant_q(
    audio, sample_rate, *, max_frames=512, fmin=32.70319566, bins_per_octave=12, octaves=8
):
    """Return ``(frequencies, times, power, metadata)`` for real mono/stereo audio.

    ``audio`` must be a real numeric NumPy array, shaped (samples,) or
    (samples, 1|2). Frequencies are Hz, times are seconds from the input origin,
    and float64 power has shape (frequency bins, time frames). Metadata contains
    only JSON values. No waveform channel mixing occurs: powers are averaged.

    For each frequency f, Q = 1 / (2**(1/bins_per_octave) - 1), and the Hann
    kernel has exactly ceil(Q * analysis_rate / f) samples. Its envelope peaks
    at the reported integer sample center, including for even kernel lengths.
    The complex coefficient is normalized by 2 / sum(window), so an isolated,
    interior on-bin real sinusoid of peak amplitude A gives approximately A**2.
    This is amplitude-squared, not a PSD or additive/Parseval energy estimate.

    Sample rates are integers in 1..384000 Hz. Integer-factor anti-aliased
    decimation first brings rates above 16 kHz to <=16 kHz; channels and blocks
    are processed serially. Inputs need >=8 samples both before and after
    decimation, <=300 seconds, and <=analysis.MAX_AUDIO_FRAMES original samples.
    Finite real samples up to magnitude 1e150 are supported; silence is zero.

    Bounds: 1..2048 frames, 1..96 bins/octave, 1..12 integer octaves, <=384
    requested bins, <=65536 samples/kernel, <=250 million sample/channel/frame
    projection terms. Over-budget requests raise BalagError. Working arrays
    excluding the caller's input stay below 64 MiB, with no full-song CQT or
    kernel bank. High bins are omitted to keep the Hann main lobe below Nyquist
    and at least eight samples per kernel. No low kernels are shortened.
    """
    sample_rate = _integer(sample_rate, "sample_rate", _MAX_RATE)
    max_frames = _integer(max_frames, "max_frames", _MAX_FRAMES)
    bins_per_octave = _integer(bins_per_octave, "bins_per_octave", 96)
    octaves = _integer(octaves, "octaves", 12)
    requested_bins = bins_per_octave * octaves
    if requested_bins > _MAX_BINS:
        raise BalagError(f"CQT permits at most {_MAX_BINS} requested frequency bins.")
    if isinstance(fmin, bool) or not isinstance(fmin, Real):
        raise BalagError("fmin must be a finite positive frequency in Hz.")
    try:
        fmin = float(fmin)
    except (ValueError, OverflowError) as exc:
        raise BalagError("fmin must be a finite positive frequency in Hz.") from exc
    if not math.isfinite(fmin) or fmin <= 0:
        raise BalagError("fmin must be a finite positive frequency in Hz.")
    down = math.ceil(sample_rate / _ANALYSIS_RATE)
    rate = sample_rate / down
    q = 1 / math.expm1(math.log(2) / bins_per_octave)
    if fmin < q * rate / _MAX_KERNEL:
        raise BalagError(
            f"Lowest CQT kernel exceeds {_MAX_KERNEL} samples; increase fmin "
            "or reduce bins_per_octave."
        )
    # A Hann main lobe extends about 2*rate/N on either side of its center.
    # N >= Q*rate/f, so this conservative margin also covers integer rounding.
    upper = min(rate / 2 / (1 + 2 / q), q * rate / 8)
    frequency_values = [
        fmin * 2 ** (index / bins_per_octave)
        for index in range(requested_bins)
        if fmin * 2 ** (index / bins_per_octave) <= upper
    ]
    if not frequency_values:
        raise BalagError("No CQT bins fit below the guarded Nyquist limit; lower fmin.")
    lengths = [math.ceil(q * rate / frequency) for frequency in frequency_values]
    if max(lengths) > _MAX_KERNEL:
        raise BalagError(
            f"Lowest CQT kernel exceeds {_MAX_KERNEL} samples; increase fmin "
            "or reduce bins_per_octave."
        )

    np, _, signal = _audio_modules()
    # Requiring an array avoids an unbounded full-input array-like conversion.
    if not isinstance(audio, np.ndarray) or audio.dtype.kind not in "fiu":
        raise BalagError("CQT audio must be a real numeric NumPy array.")
    if audio.ndim == 1:
        audio = audio[:, None]
    if audio.ndim != 2 or audio.shape[1] not in (1, 2):
        raise BalagError("CQT accepts (samples,), (samples, 1) or (samples, 2) audio.")
    frames, channels = audio.shape
    if not 8 <= frames <= MAX_AUDIO_FRAMES or frames / sample_rate > _MAX_SECONDS:
        raise BalagError(
            f"CQT needs 8..{MAX_AUDIO_FRAMES} input samples and at most "
            f"{_MAX_SECONDS} seconds; use a shorter bar range."
        )
    analysis_frames = (frames + down - 1) // down
    if analysis_frames < 8:
        raise BalagError("CQT needs at least eight samples after downsampling.")
    count = min(max_frames, analysis_frames)
    terms = sum(lengths) * count * channels
    if terms > _MAX_TERMS:
        raise BalagError(
            "CQT projection budget exceeded; reduce max_frames, octaves or "
            "bins_per_octave, or increase fmin."
        )
    peak = 0.0
    for start in range(0, frames, _BLOCK):
        with np.errstate(over="ignore", invalid="ignore"):
            block = audio[start : start + _BLOCK].astype(np.float64)
        if not np.isfinite(block).all():
            raise BalagError("CQT audio contains NaN or infinity.")
        peak = max(peak, float(np.abs(block).max()))
    del block
    if peak > 1e150:
        raise BalagError("CQT audio magnitude exceeds 1e150; scale the audio first.")

    frequencies = np.asarray(frequency_values, dtype=np.float64)
    if count == 1:
        centers = np.array([(analysis_frames - 1) // 2], dtype=np.int64)
    else:
        centers = np.arange(count, dtype=np.int64) * (analysis_frames - 1) // (count - 1)
    times = centers * down / sample_rate
    power = np.zeros((len(lengths), count), dtype=np.float64)
    edge_counts = [
        int(
            np.count_nonzero(
                (centers < length // 2) | (centers + length - length // 2 > analysis_frames)
            )
        )
        for length in lengths
    ]
    metadata = {
        "method": "Direct constant-Q transform with variable-length centered Hann complex kernels",
        "sample_rate": sample_rate,
        "analysis_sample_rate": rate,
        "resampling": "scipy.signal.resample_poly integer decimation, serial channels/blocks"
        if down > 1
        else "none",
        "downsample_factor": down,
        "input_frames": frames,
        "analysis_frames": analysis_frames,
        "duration_seconds": frames / sample_rate,
        "channels": channels,
        "channel_aggregation": "mean of per-channel amplitude-squared power",
        "power_units": "input amplitude squared; approximately peak sine amplitude squared",
        "normalization": "abs(2 * sum(audio * Hann * exp(-2j*pi*f*offset/rate)) / sum(Hann))**2",
        "q": q,
        "fmin_hz": fmin,
        "bins_per_octave": bins_per_octave,
        "requested_octaves": octaves,
        "requested_bins": requested_bins,
        "bins": len(lengths),
        "nyquist_hz": rate / 2,
        "frequency_ceiling_hz": upper,
        "nyquist_limited": len(lengths) < requested_bins,
        "window": "Hann: (1 + cos(2*pi*offset/length))/2, offset = index - length//2",
        "window_samples": lengths,
        "window_seconds": [length / rate for length in lengths],
        "frame_count": count,
        "max_frames": max_frames,
        "frame_center_samples": centers.tolist(),
        "frames_thinned": count < analysis_frames,
        "edge_padding": "zero outside the audio; full-window normalization retained at edges",
        "edge_padded_frames_per_bin": edge_counts,
        "projection_terms": terms,
        "silent": peak == 0,
        "limitations": [
            "Sparse time samples can miss brief events between frames; not time-averaged cells.",
            "Low-frequency windows smear time; neighboring Hann bins overlap and leak.",
            "Zero-padded edges attenuate power; windows longer than the clip have no interior.",
            "High bins need a Hann main-lobe Nyquist margin and >=8 samples; sidelobes still leak.",
            "Integer-factor downsampling limits bandwidth and its FIR can alter near-cutoff levels.",
            "Amplitude-squared is not power/Hz or additive band energy; no pitch/key inference.",
        ],
    }
    if peak == 0:
        return frequencies, times, power, metadata

    for channel in range(channels):
        samples = _downsample_channel(audio, channel, down, np, signal)
        for row, (frequency, length) in enumerate(zip(frequency_values, lengths)):
            offsets = np.arange(length, dtype=np.float64) - length // 2
            window = (1 + np.cos(2 * math.pi * offsets / length)) / 2
            kernel = np.exp((-2j * math.pi * frequency / rate) * offsets)
            kernel *= window * (2 / float(window.sum()))
            for column, center in enumerate(centers):
                start = int(center) - length // 2
                left, right = max(0, start), min(analysis_frames, start + length)
                coefficient = np.dot(kernel[left - start : right - start], samples[left:right])
                power[row, column] += (coefficient.real**2 + coefficient.imag**2) / channels
        del samples
    return frequencies, times, power, metadata
