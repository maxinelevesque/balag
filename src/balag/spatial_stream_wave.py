"""Deterministic float WAV assembly and guarded bounded audition gain."""

import struct

from .errors import BalagError


def header(frames):
    if type(frames) is not int or not 1 <= frames <= 28800000:
        raise BalagError("Invalid bounded streaming float32 frame geometry.")
    chunks = (b"fmt " + struct.pack("<IHHIIHH", 16, 3, 2, 48000, 384000, 8, 32)
              + b"fact" + struct.pack("<II", 4, frames) + b"data" + struct.pack("<I", frames * 8))
    return b"RIFF" + struct.pack("<I", 4 + len(chunks) + frames * 8) + b"WAVE" + chunks


def gain(source, output, frames, gain_db=24):
    from .spatial_binaural import _guard

    _guard()
    import numpy as np
    import soundfile as sf

    count = 0
    with sf.SoundFile(source) as original, output.open("xb") as target:
        if (original.frames, original.channels, original.samplerate) != (frames, 2, 48000):
            raise BalagError("Streaming audition source geometry differs from its declared PCM.")
        target.write(header(frames))
        for block in original.blocks(blocksize=65536, dtype="float64", always_2d=True):
            values = (block * 10 ** (gain_db / 20)).astype("<f4")
            if not np.isfinite(values).all() or np.max(np.abs(values)) >= 10 ** (-1 / 20):
                raise BalagError("Declared common audition gain lacks1dB sample headroom.")
            target.write(values.tobytes())
            count += len(values)
        if count != frames:
            raise BalagError("Streaming audition source frame count changed.")
