"""Guarded continuous MP3 encoding from saved chunk PCM; no full master tensor."""

import hashlib
import os
from pathlib import Path
import stat
import subprocess
import threading

from . import jobs
from .errors import BalagError
from .spatial_media import mp3_info
from .spatial_field_wave import header


def pcm_blocks(bundle, value, role):
    """Declared stereo gain PCM in exact original frame order, with no padding."""
    if role not in ("stereo", "binaural"):
        raise BalagError("Sequence audition role must be stereo or binaural.")
    bundle = Path(bundle)
    for row in value["work"]["chunks"]:
        first, last = row["output_frames"]
        frames = last - first
        prefix = header(frames, 2, channel_mask=3)
        path = bundle / "chunks" / row["key"] / (role + "-gain.wav")
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as source:
            before = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size != len(prefix) + frames * 8
            ):
                raise BalagError("Sequence audition input must be a bounded unlinked regular WAV.")
            if source.read(len(prefix)) != prefix:
                raise BalagError(
                    "Sequence source gain WAV differs from its canonical stereo geometry."
                )
            remaining = frames * 8
            while remaining:
                raw = source.read(min(65536 * 8, remaining))
                if not raw:
                    raise BalagError("Truncated sequence audition source PCM.")
                remaining -= len(raw)
                yield raw
            if source.read(1):
                raise BalagError("Sequence audition source has unexpected trailing bytes.")
            after = os.fstat(source.fileno())
            if any(
                getattr(before, k) != getattr(after, k)
                for k in ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
            ):
                raise BalagError("Sequence audition source changed while streaming.")


def pcm_identity(bundle, value, role):
    hashed = hashlib.sha256()
    size = 0
    for block in pcm_blocks(bundle, value, role):
        hashed.update(block)
        size += len(block)
    if size != value["work"]["frames"] * 8:
        raise BalagError("Continuous sequence PCM length differs from its original interval.")
    return {
        "bytes": size,
        "sha256": hashed.hexdigest(),
        "frames": size // 8,
        "sample_rate": 48000,
        "channels": 2,
        "format": "IEEE-float32-little-endian",
    }


def encode(bundle, value, role, output):
    from .spatial_binaural import _guard

    _guard()
    from .runtime import audio_job, executable

    output = Path(output)
    if output.exists() or output.is_symlink():
        raise BalagError("Sequence MP3 encoding requires a new output file.")
    failures = []
    observed = {}
    ffmpeg = Path(executable("ffmpeg"))
    with audio_job(), (output.with_suffix(".encoder.log")).open("xb") as log:
        command = [
            "nice",
            "-n",
            "10",
            str(ffmpeg),
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-threads",
            "1",
            "-f",
            "f32le",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-i",
            "pipe:0",
            "-filter_threads",
            "1",
            "-map_metadata",
            "-1",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            "-f",
            "mp3",
            str(output),
        ]
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log
        )

        def feed():
            hashed = hashlib.sha256()
            size = 0
            try:
                for block in pcm_blocks(bundle, value, role):
                    process.stdin.write(block)
                    hashed.update(block)
                    size += len(block)
                process.stdin.close()
                observed.update(bytes=size, sha256=hashed.hexdigest())
            except BaseException as error:
                failures.append(error)
                try:
                    process.stdin.close()
                except OSError:
                    pass

        thread = threading.Thread(target=feed, name="balag-sequence-PCM", daemon=True)
        thread.start()
        try:
            try:
                status = process.wait(timeout=300)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise BalagError("Continuous sequence MP3 encoding timed out.") from None
            thread.join(timeout=5)
            if thread.is_alive() or failures or status != 0:
                raise BalagError(
                    "Continuous sequence MP3 encoding or PCM feed failed; incomplete attempt retained."
                )
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            thread.join(timeout=5)
        expected = pcm_identity(bundle, value, role)
        if observed != {k: expected[k] for k in ("bytes", "sha256")}:
            raise BalagError("Continuous encoder input differs from the verified saved PCM.")
    return {
        "contract": "spatial-field-sequence-audition-v1",
        "role": role,
        "source_pcm": expected,
        "gain_db": value["source"]["audition_gain_db"][
            "stereo_diagnostic" if role == "stereo" else role
        ],
        "codec": mp3_info(output, frames=value["work"]["frames"]),
        "encoder": {
            "ffmpeg": jobs._hash_file(ffmpeg, maximum=128 * 1024**2),
            "policy": "single-continuous-raw-PCM-libmp3lame-192k-no-extra-gain-v1",
        },
        "scope": "Fixed reference ears/stereo from concatenated saved gain PCM, not lossy-chunk joining, live tracking or Atmos.",
    }
