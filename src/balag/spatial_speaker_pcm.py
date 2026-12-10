"""Canonical bounded PCM24 delivery headers and passive byte/statistics inspection."""

from contextlib import contextmanager
import hashlib
import math
import os
from pathlib import Path
import stat
import struct

from .errors import BalagError

MAX_FRAMES = 1440000
MAX_BYTES = 128 * 1024**2
SCALE = 8388608


def header(frames, channels):
    if (
        type(frames) is not int
        or not 1 <= frames <= MAX_FRAMES
        or type(channels) is not int
        or channels not in (1, 12)
    ):
        raise BalagError("Speaker delivery PCM requires1or12channels and1..1440000frames at48kHz.")
    size = frames * channels * 3
    return (
        b"RIFF"
        + struct.pack("<I", 36 + size + size % 2)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, channels, 48000, 48000 * channels * 3, channels * 3, 24)
        + b"data"
        + struct.pack("<I", size)
    )


def sample_bytes(value):
    """Single owned-control sample; ties-to-even, no clipping/dither/normalization."""
    if type(value) not in (int, float) or not math.isfinite(value) or not -1 <= value < 1:
        raise BalagError("PCM24 input must be a finite sample in[-1,1).")
    integer = round(value * SCALE)
    if not -SCALE <= integer < SCALE:
        raise BalagError("PCM24 rounding would clip.")
    return integer.to_bytes(3, "little", signed=True)


@contextmanager
def reader(path, frames, channels):
    path = Path(path)
    prefix = header(frames, channels)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(descriptor)
        size = frames * channels * 3
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size != len(prefix) + size + size % 2
            or stream.read(len(prefix)) != prefix
        ):
            raise BalagError("Speaker PCM differs from its canonical PCM24 header/geometry.")
        yield stream
        stream.seek(len(prefix) + size)
        if size % 2 and stream.read(1) != b"\0" or stream.read(1):
            raise BalagError("Speaker PCM has invalid padding/trailer.")
        fields = ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        for after in (os.fstat(descriptor), os.stat(path, follow_symlinks=False)):
            if any(getattr(before, k) != getattr(after, k) for k in fields):
                raise BalagError("Speaker PCM changed while reading.")


def inspect(path, frames, channels):
    prefix = header(frames, channels)
    hashed, pcm = hashlib.sha256(prefix), hashlib.sha256()
    with reader(path, frames, channels) as stream:
        remaining = frames * channels * 3
        while remaining:
            block = stream.read(min(1024**2, remaining))
            if not block:
                raise BalagError("Truncated speaker PCM.")
            remaining -= len(block)
            pcm.update(block)
            hashed.update(block)
        if frames * channels * 3 % 2:
            hashed.update(b"\0")
    return {
        "bytes": len(prefix) + frames * channels * 3 + (frames * channels * 3) % 2,
        "sha256": hashed.hexdigest(),
        "pcm_sha256": pcm.hexdigest(),
        "frames": frames,
        "channels": channels,
        "sample_rate": 48000,
        "bits_per_sample": 24,
        "format": "WAVE_FORMAT_PCM-signed24-little-endian",
    }
