"""Bounded canonical ADM BWF byte wrapping/inspection; no numerical audio work."""

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import stat
import struct

from .authoring import _directory
from .errors import BalagError
from .spatial_adm_metadata import metadata, MAX_FRAMES
from .spatial_speaker_pcm import reader

MAX_BYTES = 128 * 1024**2


def origination(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value
    ):
        raise BalagError("ADM BWF requires an explicit origination UTC YYYY-MM-DDTHH:MM:SSZ.")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as error:
        raise BalagError("ADM BWF origination UTC is not a valid calendar time.") from error
    return value


def bext(created_utc, source_plan_id):
    origination(created_utc)
    if not isinstance(source_plan_id, str) or not re.fullmatch("[a-f0-9]{64}", source_plan_id):
        raise BalagError("ADM BWF requires its full source speaker plan SHA256 identity.")
    body = b"balag static speaker ADM candidate".ljust(256, b"\0")
    body += b"balag".ljust(32, b"\0") + source_plan_id[:32].encode("ascii")
    body += created_utc[:10].encode("ascii") + created_utc[11:19].encode("ascii")
    # Programme timecode starts at0. Original source frames stay in the receipt.
    body += struct.pack("<QH", 0, 2) + bytes(64)
    body += struct.pack("<5h", *(0x7FFF for _ in range(5))) + bytes(180)
    assert len(body) == 602
    return body + b"A=PCM,F=48000,W=24,T=balag unchanged 12-channel speaker essence\r\n"


def chunk(name, body):
    if not isinstance(name, bytes) or len(name) != 4 or not isinstance(body, bytes):
        raise BalagError("BWF chunk requires a four-byte ID and bounded bytes.")
    if len(body) > 128 * 1024:
        raise BalagError("BWF metadata chunk exceeds128KiB.")
    return name + struct.pack("<I", len(body)) + body + bytes(len(body) % 2)


def prefix(frames, created_utc, source_plan_id):
    if type(frames) is not int or not 1 <= frames <= MAX_FRAMES:
        raise BalagError("Short ADM BWF supports1..1440000integer48kHzframes.")
    sections = {
        "fmt ": struct.pack("<HHIIHH", 1, 12, 48000, 48000 * 36, 36, 24),
        "bext": bext(created_utc, source_plan_id),
        **metadata(frames),
    }
    body = b"".join(chunk(name.encode("ascii"), data) for name, data in sections.items())
    size = 4 + len(body) + 8 + frames * 36
    if size + 8 > MAX_BYTES:
        raise BalagError("Short ADM BWF exceeds its128MiBbound; RF64 is not enabled.")
    return (
        b"RIFF"
        + struct.pack("<I", size)
        + b"WAVE"
        + body
        + b"data"
        + struct.pack("<I", frames * 36)
    )


def inspect(path, frames, created_utc, source_plan_id):
    expected = prefix(frames, created_utc, source_plan_id)
    path = Path(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size != len(expected) + frames * 36
            or stream.read(len(expected)) != expected
        ):
            raise BalagError("ADM BWF differs from its canonical metadata/PCM geometry.")
        entire, pcm = hashlib.sha256(expected), hashlib.sha256()
        remaining = frames * 36
        while remaining:
            block = stream.read(min(remaining, 1024**2))
            if not block:
                raise BalagError("Truncated ADM BWF PCM essence.")
            remaining -= len(block)
            entire.update(block)
            pcm.update(block)
        if stream.read(1):
            raise BalagError("ADM BWF has an unexpected trailer.")
        fields = ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
        for after in (os.fstat(descriptor), os.stat(path, follow_symlinks=False)):
            if any(getattr(before, k) != getattr(after, k) for k in fields):
                raise BalagError("ADM BWF changed during inspection.")
    return {
        "bytes": len(expected) + frames * 36,
        "sha256": entire.hexdigest(),
        "pcm_sha256": pcm.hexdigest(),
        "pcm_offset": len(expected),
        "frames": frames,
        "sample_rate": 48000,
        "channels": 12,
        "bits_per_sample": 24,
        "format": "RIFF-BWF-format1-PCM24-static-ADM-candidate-v1",
    }


def copy_master(source, output, *, frames, created_utc, source_plan_id, expected_pcm_sha256):
    from .spatial_binaural import _guard

    _guard()  # Before paths or data reads, including this byte-only wrapper.
    if not isinstance(expected_pcm_sha256, str) or not re.fullmatch(
        "[a-f0-9]{64}", expected_pcm_sha256
    ):
        raise BalagError("ADM wrapping requires an externally bound source PCM SHA256.")
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise BalagError("ADM wrapper requires a new output file.")
    expected = prefix(frames, created_utc, source_plan_id)
    with reader(source, frames, 12) as stream, output.open("xb") as target:
        target.write(expected)
        remaining = frames * 36
        pcm = hashlib.sha256()
        while remaining:
            block = stream.read(min(remaining, 1024**2))
            if not block:
                raise BalagError("Truncated source speaker PCM during ADM wrapping.")
            target.write(block)
            pcm.update(block)
            remaining -= len(block)
        target.flush()
        os.fsync(target.fileno())
    if pcm.hexdigest() != expected_pcm_sha256:
        raise BalagError("Source PCM differs from its externally bound identity; partial retained.")
    return inspect(output, frames, created_utc, source_plan_id)
