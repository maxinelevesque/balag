"""Serial worker-only continuous surround encoding from saved field coefficients."""

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import threading
import uuid

from . import jobs
from .authoring import _directory
from .errors import BalagError
from .project import digest
from .spatial_field_export import write_json
from .spatial_field_wave import header
from .spatial_surround import plan as make_plan, MAX_FRAMES

BLOCK = 65536


class PCMReport:
    """Fixed read-order binary64 reductions over the actual float32 codec stream."""

    def __init__(self):
        self.frames, self.sha = 0, hashlib.sha256()
        self.totals, self.peaks = [[] for _ in range(6)], [0.0] * 6

    def add(self, raw):
        if not raw or len(raw) % 24 or len(raw) > BLOCK * 24:
            raise BalagError("Surround PCM blocks require bounded complete six-channel frames.")
        columns = list(zip(*struct.iter_unpack("<6f", raw)))
        if any(not math.isfinite(x) for column in columns for x in column):
            raise BalagError("Surround PCM contains nonfinite samples.")
        for i, column in enumerate(columns):
            self.totals[i].append(math.fsum(x * x for x in column))
            self.peaks[i] = max(self.peaks[i], max(abs(x) for x in column))
        self.frames += len(raw) // 24
        if self.frames > MAX_FRAMES + 4096:
            raise BalagError("Surround PCM exceeds its bounded source/codec padding interval.")
        self.sha.update(raw)

    def result(self):
        if self.frames == 0 or max(self.peaks) >= 10 ** (-1 / 20) or self.peaks[3] != 0:
            raise BalagError(
                "Surround PCM needs nonempty safe-headroom samples and exactly silent LFE."
            )
        return {
            "frames": self.frames,
            "bytes": self.frames * 24,
            "channels": 6,
            "sample_rate": 48000,
            "format": "IEEE-float32-little-endian",
            "sha256": self.sha.hexdigest(),
            "channel_sample_peak": self.peaks[:],
            "channel_rms": [math.sqrt(math.fsum(t) / self.frames) for t in self.totals],
            "statistics": "binary64-products-math-fsum-ordered-stream-blocks-v1",
        }


def pcm_blocks(directory, value):
    from .spatial_binaural import _guard

    _guard()
    import numpy as np

    root = Path(directory)
    matrix = value["matrix_6_by_acn"]
    for segment in value["source"]["segments"]:
        first, last = segment["output_frames"]
        prefix = header(last - first, 4, channel_mask=0)
        path = root / segment["file"]
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(fd)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size != len(prefix) + (last - first) * 16
                or source.read(len(prefix)) != prefix
            ):
                raise BalagError(
                    "Surround field input differs from its canonical original-frame WAV."
                )
            hashed = hashlib.sha256(prefix)
            for start in range(first, last, BLOCK):
                count = min(BLOCK, last - start)
                raw = source.read(count * 16)
                if len(raw) != count * 16:
                    raise BalagError("Truncated surround field input.")
                hashed.update(raw)
                fields = np.frombuffer(raw, dtype="<f4").reshape(count, 4).astype(np.float64)
                if not np.isfinite(fields).all():
                    raise BalagError("Surround source contains nonfinite field coefficients.")
                output = np.empty((count, 6), dtype="<f4")
                for channel, weights in enumerate(matrix):
                    # Explicit four-product left fold: no BLAS or fused matrix kernel.
                    column = fields[:, 0] * weights[0]
                    for k in range(1, 4):
                        column += fields[:, k] * weights[k]
                    output[:, channel] = column
                output[:, 3] = 0.0
                if not np.isfinite(output).all() or float(np.max(np.abs(output))) >= 10 ** (
                    -1 / 20
                ):
                    raise BalagError("Declared surround gain exceeds the actual-1dBFS bound.")
                yield output.tobytes()
            fields = ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
            if (
                source.read(1)
                or hashed.hexdigest() != segment["file_identity"]["sha256"]
                or before.st_size != segment["file_identity"]["bytes"]
            ):
                raise BalagError("Surround field input bytes differ from the source-bound plan.")
            for after in (os.fstat(fd), os.stat(path, follow_symlinks=False)):
                if any(getattr(before, key) != getattr(after, key) for key in fields):
                    raise BalagError("Surround field input changed during encoding.")


def pipe_process(command, log, *, producer=None, cwd=None):
    """One codec process, bounded PCM blocks, with explicit timeout and thread cleanup."""
    report, failures = PCMReport(), []
    with Path(log).open("xb") as errors:
        errors.write(b"BALAG_SURROUND_CODEC_LOG_V1\n")
        errors.flush()
        process = subprocess.Popen(
            ["nice", "-n", "10", *command],
            stdin=subprocess.PIPE if producer is not None else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL if producer is not None else subprocess.PIPE,
            stderr=errors,
            cwd=cwd,
        )

        def transfer():
            try:
                if producer is not None:
                    for raw in producer:
                        report.add(raw)
                        process.stdin.write(raw)
                    process.stdin.close()
                else:
                    while raw := process.stdout.read(BLOCK * 24):
                        report.add(raw)
                    process.stdout.close()
            except BaseException as error:
                failures.append(error)
                if producer is not None:
                    try:
                        process.stdin.close()
                    except OSError:
                        pass
                if process.poll() is None:
                    process.kill()
            finally:
                close = getattr(producer, "close", None)
                if close is not None:
                    try:
                        close()
                    except BaseException as error:
                        failures.append(error)

        thread = threading.Thread(target=transfer, name="balag-surround-PCM", daemon=True)
        thread.start()
        try:
            try:
                status = process.wait(timeout=1200)
            except subprocess.TimeoutExpired:
                raise BalagError("Surround codec timed out; incomplete attempt retained.") from None
            thread.join(timeout=10)
            if thread.is_alive() or failures or status != 0:
                raise BalagError("Surround codec/PCM transfer failed; incomplete attempt retained.")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
            thread.join(timeout=10)
    if Path(log).stat().st_size > 1024**2:
        raise BalagError("Surround codec log exceeded its bound.")
    return report.result()


def encode(directory, value, codec, output):
    return encode_pcm(value, codec, output, pcm_blocks(directory, value))


def encode_pcm(value, codec, output, producer):
    """The same guarded codec route for bound music and separately labelled owned probes."""
    from .spatial_binaural import _guard

    _guard()
    from .runtime import executable
    from .spatial_surround_media import inspect

    ffmpeg = str(Path(executable("ffmpeg")).resolve(strict=True))
    command = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "warning",
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-cpuflags",
        "0",
        "-f",
        "lavfi",
        "-i",
        "color=c=0x182a38:s=320x180:r=10",
        "-f",
        "f32le",
        "-ar",
        "48000",
        "-ch_layout",
        "5.1(side)",
        "-i",
        "pipe:0",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-t",
        format(value["geometry"]["frames"] / 48000, ".12f"),
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-threads:v",
        "1",
        "-x264-params",
        "asm=0",
        "-pix_fmt",
        "yuv420p",
    ]
    if codec == "aac":
        command += ["-af", "channelmap=map=0|1|2|3|4|5:channel_layout=5.1"]
    command += [
        "-c:a",
        codec,
        "-b:a",
        str(value["codecs"][codec]["bitrate"]),
        "-ar",
        "48000",
        "-map_metadata",
        "-1",
        "-movflags",
        "+faststart",
        output.name,
    ]
    native = pipe_process(
        command, output.with_suffix(".encode.log"), producer=producer, cwd=output.parent
    )
    if native["frames"] != value["geometry"]["frames"]:
        raise BalagError("Surround encoder did not consume the complete original-frame stream.")
    container = inspect(
        output, codec, native["frames"], maximum=value["budget"]["maximum_derivative_bytes"]
    )
    decoded = pipe_process(
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-v",
            "warning",
            "-threads",
            "1",
            "-cpuflags",
            "0",
            "-i",
            output.name,
            "-map",
            "0:a:0",
            "-c:a",
            "pcm_f32le",
            "-f",
            "f32le",
            "pipe:1",
        ],
        output.with_suffix(".decode.log"),
        cwd=output.parent,
    )
    if abs(decoded["frames"] - native["frames"]) > 4096:
        raise BalagError("Decoded surround duration differs from the source beyond codec padding.")
    from .runtime import run_audio

    measured = run_audio(
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-cpuflags",
            "0",
            "-i",
            str(output),
            "-map",
            "0:a:0",
            "-af",
            "loudnorm=I=-23:TP=-1:LRA=7:print_format=json",
            "-f",
            "null",
            "-",
        ],
        timeout=1200,
    )
    raw = measured.stderr
    if len(raw.encode()) > 1024**2:
        raise BalagError("Surround level report exceeded its bound.")
    meter = json.loads(raw[raw.rfind("{") : raw.rfind("}") + 1])
    # Retain the complete measured JSON without temporary paths or FFmpeg's
    # environment-dependent banner, so complete exports can replay exactly.
    output.with_suffix(".levels.log").write_text(json.dumps(meter, sort_keys=True) + "\n")
    levels = {k: float(meter[k]) for k in ("input_i", "input_tp", "input_lra")}
    if any(not math.isfinite(x) for x in levels.values()) or levels["input_tp"] >= -1:
        raise BalagError("Decoded surround true peak/level report is invalid or exceeds-1dBTP.")
    return {"native_pcm": native, "container": container, "decoded_pcm": decoded, "levels": levels}


def render(directory, selected, output):
    # Refuse before importing DSP, reading sources, creating paths or touching a provider.
    from .spatial_binaural import _guard

    _guard()
    from .runtime import audio_job, executable
    from .spatial_surround_export import inspect_export, read_export, identity

    with audio_job():
        value = make_plan(directory, selected)
        output = Path(os.path.abspath(output))
        _directory(output.parent)
        source = _directory(directory)
        if source.is_relative_to(output) or output.is_relative_to(source):
            raise BalagError("Surround output and source must be disjoint.")
        if output.exists() or output.is_symlink():
            _, old = read_export(output)
            if old != value:
                raise BalagError(
                    "Existing surround export binds different source, profile or implementation."
                )
            return {"execution": "not_started_complete_export", "export": inspect_export(output)}
        attempt = output.parent / (".surround-incomplete-" + uuid.uuid4().hex[:12])
        attempt.mkdir()
        write_json(attempt / "plan.json", value)
        try:
            results = {}
            for codec in value["codecs"]:
                results[codec] = encode(
                    source, value, codec, attempt / ("music-5.1-" + codec + ".mp4")
                )
            if results["eac3"]["native_pcm"] != results["aac"]["native_pcm"]:
                raise BalagError("The two surround encoders consumed different PCM.")
            for src, dst in (
                ("binaural.mp3", "reference-binaural.mp3"),
                ("ATTRIBUTION.txt", "ATTRIBUTION.txt"),
            ):
                shutil.copyfile(source / src, attempt / dst)
            if make_plan(source, selected) != value:
                raise BalagError("Surround source changed before publication.")
            from .spatial_surround_export import FILES

            record = {
                "contract": "spatial-surround-export-v1",
                "plan_id": value["id"],
                "implementation": identity(),
                "files": {n: jobs._hash_file(attempt / n) for n in FILES},
                "codecs": results,
                "encoder": {
                    "ffmpeg": jobs._hash_file(
                        Path(executable("ffmpeg")).resolve(strict=True), maximum=128 * 1024**2
                    )
                },
                "scope": "Actual encoded/decoded digital surround. Device recognition and head tracking unobserved; not Atmos.",
            }
            write_json(attempt / "receipt.json", {**record, "id": digest(record)})
            read_export(attempt)
            from .job_transport import _publish_new

            _publish_new(attempt, output)
        except BaseException:
            # Deliberately retain failed codec output/logs, without a success claim.
            raise
        return {"execution": "rendered", "export": inspect_export(output)}
