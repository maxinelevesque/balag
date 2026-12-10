"""Passive bounded geometry/codec inspection for explicitly typed spatial artifacts."""

import hashlib
import os
from pathlib import Path
import stat
import struct

from .errors import BalagError

MAX_FILE = 256 * 1024**2
FLOAT_GUID = bytes.fromhex("0300000000001000800000aa00389b71")


def wave_info(path, *, sample_rate, frames, channels=2):
    if (type(sample_rate) is not int or type(frames) is not int or type(channels) is not int
            or not 1 <= channels <= 16 or not 1 <= frames <= 28800000 or sample_rate != 48000):
        raise BalagError("Unsupported declared spatial WAV geometry.")
    path = Path(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not 0 < before.st_size <= MAX_FILE:
            raise BalagError("Spatial artifact must be a bounded unlinked regular file.")
        header = os.pread(stream.fileno(), 12, 0)
        if (len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE"
                or int.from_bytes(header[4:8], "little") + 8 != before.st_size):
            raise BalagError("Spatial WAV RIFF length/header is invalid.")
        offset, geometry, data, headers = 12, None, None, 12
        for _ in range(128):
            if offset == before.st_size:
                break
            chunk = os.pread(stream.fileno(), 8, offset)
            if len(chunk) != 8:
                raise BalagError("Truncated spatial WAV chunk.")
            name, length = chunk[:4], int.from_bytes(chunk[4:], "little")
            end = offset + 8 + length
            if end + length % 2 > before.st_size:
                raise BalagError("Spatial WAV chunk exceeds the file.")
            if name == b"fmt ":
                if geometry is not None or not 16 <= length <= 1024**2:
                    raise BalagError("Invalid/repeated spatial WAV format.")
                value = os.pread(stream.fileno(), min(length, 40), offset + 8)
                code, count, rate, byte_rate, alignment, bits = struct.unpack_from("<HHIIHH", value)
                if code == 65534:
                    if (length < 40 or struct.unpack_from("<H", value, 16)[0] < 22
                            or struct.unpack_from("<H", value, 18)[0] != 32 or value[24:40] != FLOAT_GUID):
                        raise BalagError("Spatial WAV is not extensible float32.")
                elif code != 3:
                    raise BalagError("Spatial WAV must be IEEE float32.")
                if (count, rate, byte_rate, alignment, bits) != (channels, sample_rate, sample_rate * channels * 4, channels * 4, 32):
                    raise BalagError("Spatial WAV differs from its declared geometry.")
                geometry = True
            if name == b"data":
                if data is not None or length != frames * channels * 4:
                    raise BalagError("Spatial WAV data/frame count is invalid.")
                data = offset + 8, length
            else:
                headers += 8 + length + length % 2
                if headers > 1024**2:
                    raise BalagError("Spatial WAV headers exceed1MiB.")
            offset = end + length % 2
        if offset != before.st_size or geometry is None or data is None:
            raise BalagError("Incomplete spatial WAV geometry.")
        file_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(data[0])
        h, remaining = hashlib.sha256(), data[1]
        while remaining:
            block = stream.read(min(1024**2, remaining))
            if not block:
                raise BalagError("Spatial WAV changed during PCM hashing.")
            h.update(block)
            remaining -= len(block)
        fields = ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        for after in (os.fstat(stream.fileno()), os.stat(path, follow_symlinks=False)):
            if any(getattr(before, k) != getattr(after, k) for k in fields):
                raise BalagError("Spatial WAV changed during its bounded read.")
    return {"bytes": before.st_size, "sha256": file_sha, "pcm_sha256": h.hexdigest(),
            "sample_rate": sample_rate, "frames": frames, "channels": channels}


def mp3_info(path, *, frames):
    if type(frames) is not int or not 1 <= frames <= 28800000:
        raise BalagError("Unsupported declared spatial MP3 frame count.")
    path = Path(path)
    from .bounded_io import read_regular

    data = read_regular(path, min(MAX_FILE, 32 * 1024**2))
    offset, count = 0, 0
    if data[:3] == b"ID3":
        if len(data) < 10 or any(x & 128 for x in data[6:10]):
            raise BalagError("Invalid spatial MP3 ID3 length.")
        offset = 10 + sum(data[6 + i] << (7 * (3 - i)) for i in range(4))
    while offset + 4 <= len(data):
        h = int.from_bytes(data[offset:offset + 4], "big")
        if h >> 21 != 2047 or (h >> 19) & 3 != 3 or (h >> 17) & 3 != 1:
            raise BalagError("Spatial MP3 must contain MPEG1LayerIII frames.")
        bitrate = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0][(h >> 12) & 15] * 1000
        rate = [44100, 48000, 32000, 0][(h >> 10) & 3]
        if bitrate != 192000 or rate != 48000 or (h >> 6) & 3 == 3:
            raise BalagError("Spatial MP3 must be48k stereo192kbps.")
        offset += 144 * bitrate // rate + ((h >> 9) & 1)
        count += 1
    if offset != len(data) or not frames <= count * 1152 <= frames + 4608:
        raise BalagError("Spatial MP3 framing/duration differs from the declared source.")
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "sample_rate": 48000, "channels": 2, "bitrate": 192000, "codec_frames": count}
