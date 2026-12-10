"""Canonical bounded multichannel float WAV headers/inspection; no audio loading."""

import os
import hashlib
from pathlib import Path
import struct

from .errors import BalagError
from .spatial_media import FLOAT_GUID, wave_info


def header(frames, channels, *, channel_mask):
    if (type(frames) is not int or not 1 <= frames <= 1440000
            or type(channels) is not int or not 1 <= channels <= 16
            or type(channel_mask) is not int or channel_mask not in (0, 3)
            or channel_mask == 3 and channels != 2):
        raise BalagError('Field WAV requires1..16channels, at most30seconds/48kHz, and an explicit unassigned or stereo mask.')
    size = frames * channels * 4
    fmt = struct.pack('<HHIIHHHHI', 65534, channels, 48000, 48000 * channels * 4,
                      channels * 4, 32, 22, 32, channel_mask) + FLOAT_GUID
    chunks = b'fmt ' + struct.pack('<I', len(fmt)) + fmt + b'fact' + struct.pack('<II', 4, frames)
    chunks += b'data' + struct.pack('<I', size)
    return b'RIFF' + struct.pack('<I', 4 + len(chunks) + size) + b'WAVE' + chunks


def inspect(path, frames, channels, *, channel_mask):
    expected = header(frames, channels, channel_mask=channel_mask)
    path = Path(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as stream:
        before = os.fstat(descriptor)
        prefix = os.pread(descriptor, len(expected), 0)
        if prefix != expected:
            raise BalagError('Field WAV differs from its canonical explicit channel/frame header.')
        info = wave_info(path, sample_rate=48000, frames=frames, channels=channels)
        # Bind the exact header we validated to the PCM bytes hashed below;
        # coarse filesystem timestamps alone cannot prove that binding.
        hashed = hashlib.sha256(expected)
        stream.seek(len(expected))
        remaining = frames * channels * 4
        while remaining:
            block = stream.read(min(1024**2, remaining))
            if not block:
                raise BalagError('Field WAV changed during its channel/header inspection.')
            hashed.update(block)
            remaining -= len(block)
        actual = hashed.hexdigest()
        after = os.fstat(descriptor)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if stream.read(1) or actual != info['sha256'] or any(getattr(before,k) != getattr(after,k) for k in fields):
            raise BalagError('Field WAV changed during its channel/header inspection.')
    return {**info,
            'channel_mask': channel_mask, 'format': 'WAVEFORMATEXTENSIBLE-IEEE-float32-little-endian',
            'scope': 'Geometry and byte/PCM hashes only; finite audio and channel semantics require the bound export receipt.'}
