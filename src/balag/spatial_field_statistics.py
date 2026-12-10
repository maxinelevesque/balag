"""Fixed-order field measurements, separate from legacy ordinary analysis."""

from contextlib import contextmanager
import math
import os
from pathlib import Path
import stat
import struct

from .errors import BalagError
from .spatial_field_wave import header

BLOCK = 65536
POLICY = "float64-products-math-fsum-fixed65536-frame-blocks-v1"


class Moments:
    """Bounded column reductions; Python binary64 products, no BLAS kernels."""

    def __init__(self, channels):
        if type(channels) is not int or not 1 <= channels <= 16:
            raise BalagError("Field moments need 1..16 channels.")
        self.channels, self.frames = channels, 0
        self.sums = [[] for _ in range(channels)]
        self.products = {(a, b): [] for a in range(channels) for b in range(a, channels)}
        self.peaks = [0.0] * channels

    def add(self, columns):
        if len(columns) != self.channels or not columns:
            raise BalagError("Field moment columns differ from their channel count.")
        count = len(columns[0])
        if self.frames % BLOCK or not 1 <= count <= BLOCK or any(len(c) != count for c in columns):
            raise BalagError("Field moment blocks need equal bounded nonempty columns.")
        if any(type(v) not in (int, float) or not math.isfinite(v) for c in columns for v in c):
            raise BalagError("Field moments require finite binary64 values.")
        if self.frames + count > 1440000:
            raise BalagError("Field moments exceed the 30-second field WAV bound.")
        # Exactly representable float32 input products are accumulated by fsum;
        # fixed frame-zero block boundaries define the subsequent subtotal sum.
        for a, column in enumerate(columns):
            self.sums[a].append(math.fsum(column))
            self.peaks[a] = max(self.peaks[a], max(abs(v) for v in column))
        for (a, b), totals in self.products.items():
            totals.append(math.fsum(x * y for x, y in zip(columns[a], columns[b])))
        self.frames += count

    def result(self):
        if not self.frames:
            raise BalagError("Field moments require actual nonempty samples.")
        cross = [[0.0] * self.channels for _ in range(self.channels)]
        for (a, b), totals in self.products.items():
            cross[a][b] = cross[b][a] = math.fsum(totals) / self.frames
        return {
            "frames": self.frames,
            "channel_rms": [math.sqrt(cross[i][i]) for i in range(self.channels)],
            "channel_sample_peak": self.peaks[:],
            "mean_channel_products": cross,
            "method": "Frame-weighted actual float32 PCM moments; "
            + POLICY
            + "; no SPL or perceived localization inference.",
        }

    def means(self):
        if not self.frames:
            raise BalagError("Field means require actual samples.")
        return [math.fsum(v) / self.frames for v in self.sums]


@contextmanager
def _reader(path, channels):
    descriptor = os.open(Path(path), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(descriptor)
        size = len(header(1, channels, channel_mask=0))
        prefix = stream.read(size)
        if len(prefix) != size or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise BalagError("Field statistics require a regular canonical float32 WAV.")
        frames = struct.unpack_from("<I", prefix, size - 12)[0]
        expected = header(frames, channels, channel_mask=0)
        choices = (
            (expected, header(frames, channels, channel_mask=3)) if channels == 2 else (expected,)
        )
        if prefix not in choices or before.st_size != size + frames * channels * 4:
            raise BalagError("Field statistics WAV header/size differs from its declared channels.")
        yield stream, frames
        fields = ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        after = os.fstat(descriptor)
        if stream.read(1) or any(getattr(before, k) != getattr(after, k) for k in fields):
            raise BalagError("Field statistics input changed while reading.")


def _columns(stream, frames, channels):
    for first in range(0, frames, BLOCK):
        count = min(BLOCK, frames - first)
        raw = stream.read(count * channels * 4)
        if len(raw) != count * channels * 4:
            raise BalagError("Field statistics WAV truncated during reading.")
        yield list(zip(*struct.iter_unpack("<" + "f" * channels, raw)))


def _measure(path, channels):
    moments = Moments(channels)
    with _reader(path, channels) as (stream, frames):
        for columns in _columns(stream, frames, channels):
            moments.add(columns)
    return moments


def observations(path, channels):
    from .spatial_binaural import _guard

    _guard()
    return _measure(path, channels).result()


def levels(path):
    """Two-pass centred covariance avoids cancellation for DC/quiet channels."""
    from .spatial_binaural import _guard

    _guard()
    with _reader(path, 2) as (stream, frames):
        moments = Moments(2)
        for columns in _columns(stream, frames, 2):
            moments.add(columns)
        observed, means = moments.result(), moments.means()
        centered = Moments(2)
        stream.seek(len(header(frames, 2, channel_mask=0)))
        for columns in _columns(stream, frames, 2):
            centered.add([[v - mean for v in column] for column, mean in zip(columns, means)])
    covariance = centered.result()["mean_channel_products"]
    rms = math.sqrt(math.fsum(observed["mean_channel_products"][i][i] for i in (0, 1)) / 2)
    peak = max(observed["channel_sample_peak"])
    correlation = None
    if covariance[0][0] > 0 and covariance[1][1] > 0:
        correlation = max(
            -1.0, min(1.0, covariance[0][1] / math.sqrt(covariance[0][0] * covariance[1][1]))
        )

    def db(value):
        return 20 * math.log10(value) if value > 0 else None

    return {
        "rms": rms,
        "rms_dbfs": db(rms),
        "sample_peak": peak,
        "sample_peak_dbfs": db(peak),
        "crest_db": db(peak / rms) if rms else None,
        "stereo_correlation": correlation,
    }
