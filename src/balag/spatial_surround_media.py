"""Bounded passive MP4 descriptor checks; these do not decode compressed audio."""

import hashlib
import os
from pathlib import Path
import stat
import struct

from .errors import BalagError

MAX_MOOV = 2 * 1024**2


def boxes(raw, first=0):
    result = []
    while first < len(raw):
        if len(result) >= 4096 or first + 8 > len(raw):
            raise BalagError("Invalid or excessive MP4 boxes.")
        size, kind = struct.unpack_from(">I4s", raw, first)
        header = 8
        if size == 1:
            if first + 16 > len(raw):
                raise BalagError("Truncated extended MP4 box.")
            size, header = struct.unpack_from(">Q", raw, first + 8)[0], 16
        if size < header or first + size > len(raw):
            raise BalagError("MP4 box exceeds its container.")
        result.append((kind, raw[first + header : first + size]))
        first += size
    return result


def one(raw, kind):
    rows = [body for key, body in boxes(raw) if key == kind]
    if len(rows) != 1:
        raise BalagError("MP4 requires one declared " + kind.decode("ascii") + " box.")
    return rows[0]


def descriptors(moov, codec, frames):
    tracks = []
    for kind, track in boxes(moov):
        if kind != b"trak":
            continue
        mdia = one(track, b"mdia")
        handler, timing = one(mdia, b"hdlr"), one(mdia, b"mdhd")
        if len(handler) < 12 or len(timing) < 24:
            raise BalagError("Truncated MP4 track descriptor.")
        role = handler[8:12]
        if role not in (b"soun", b"vide") or timing[0] not in (0, 1):
            raise BalagError("Unsupported MP4 track or timing version.")
        if timing[0] == 0:
            rate, duration = struct.unpack_from(">II", timing, 12)
        else:
            if len(timing) < 36:
                raise BalagError("Truncated MP4 version1 timing.")
            rate, duration = struct.unpack_from(">IQ", timing, 20)
        stbl = one(one(mdia, b"minf"), b"stbl")
        stsd = one(stbl, b"stsd")
        if len(stsd) < 8 or stsd[:4] != bytes(4) or struct.unpack_from(">I", stsd, 4)[0] != 1:
            raise BalagError("MP4 needs one unencrypted sample description per track.")
        entries = boxes(stsd, 8)
        if len(entries) != 1:
            raise BalagError("MP4 sample description count differs.")
        encoding, body = entries[0]
        if role == b"soun":
            if (
                encoding != {"eac3": b"ec-3", "aac": b"mp4a"}[codec]
                or len(body) < 28
                or body[8:16] != bytes(8)
                or struct.unpack_from(">H", body, 16)[0] != 6
                or struct.unpack_from(">I", body, 24)[0] != 48000 << 16
                or rate != 48000
                or abs(duration - frames) > 4096
            ):
                raise BalagError(
                    "MP4 audio descriptor differs from six-channel48kHz codec/duration."
                )
            config = one(body[28:], b"dec3" if codec == "eac3" else b"esds")
            if not 4 <= len(config) <= 65536:
                raise BalagError("Missing bounded MP4 codec configuration.")
        elif encoding != b"avc1" or rate <= 0 or abs(duration / rate - frames / 48000) > 0.2:
            raise BalagError("MP4 movie requires one duration-matched H.264 track.")
        tracks.append(
            {
                "role": role.decode(),
                "sample_entry": encoding.decode(),
                "timescale": rate,
                "duration_units": duration,
            }
        )
    if len(tracks) != 2 or {r["role"] for r in tracks} != {"soun", "vide"}:
        raise BalagError("Surround MP4 requires exactly one audio and one video track.")
    return tracks


def inspect(path, codec, frames, *, maximum):
    if codec not in ("eac3", "aac") or type(frames) is not int or not 1 <= frames <= 28800000:
        raise BalagError("Invalid surround MP4 codec/frame declaration.")
    descriptor = os.open(Path(path), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or not 0 < before.st_size <= maximum
        ):
            raise BalagError("Surround MP4 must be a bounded unlinked regular file.")
        offset, top, moov = 0, [], None
        while offset < before.st_size:
            raw = os.pread(descriptor, 16, offset)
            if len(raw) < 8 or len(top) >= 16:
                raise BalagError("Invalid bounded MP4 top-level inventory.")
            size, kind = struct.unpack_from(">I4s", raw)
            header = 8
            if size == 1:
                if len(raw) < 16:
                    raise BalagError("Truncated extended MP4 header.")
                size, header = struct.unpack_from(">Q", raw, 8)[0], 16
            if size < header or offset + size > before.st_size:
                raise BalagError("MP4 top-level box exceeds the file.")
            top.append(kind)
            if kind == b"moov":
                if moov is not None or not 0 < size - header <= MAX_MOOV:
                    raise BalagError("Repeated or oversized MP4 movie metadata.")
                moov = os.pread(descriptor, size - header, offset + header)
            offset += size
        if (
            top.count(b"ftyp") != 1
            or top.count(b"mdat") != 1
            or moov is None
            or any(k not in (b"ftyp", b"moov", b"free", b"mdat") for k in top)
            or top.index(b"moov") > top.index(b"mdat")
        ):
            raise BalagError("Surround MP4 requires a closed fast-start movie/media inventory.")
        tracks = descriptors(moov, codec, frames)
        hashed = hashlib.file_digest(source, "sha256").hexdigest()
        fields = ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        for after in (os.fstat(descriptor), os.stat(path, follow_symlinks=False)):
            if any(getattr(before, k) != getattr(after, k) for k in fields):
                raise BalagError("Surround MP4 changed during inspection.")
    return {
        "bytes": before.st_size,
        "sha256": hashed,
        "codec": codec,
        "channels": 6,
        "sample_rate": 48000,
        "tracks": tracks,
        "scope": "Bound actual MP4 bytes/descriptors; compressed samples are not decoded by this inspection.",
    }
