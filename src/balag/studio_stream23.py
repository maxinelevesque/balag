"""Bounded offline preamp processing; wet state is independent of the dry mix."""

import importlib.metadata
from contextlib import nullcontext
import math
from pathlib import Path
import subprocess
import tempfile

from .errors import BalagError
from .project import digest
from .runtime import executable, limit_threads, require_memory, run_audio, serial_audio_job
from .source23 import validate_stage

BLOCK_FRAMES = 8192


def values(effect, field, positions, np):
    lane = effect.get("automation", {}).get(field)
    if lane is None:
        return np.full(len(positions), effect[field], dtype="float64")
    return np.interp(
        positions, [p["frame"] for p in lane["points"]], [p["value"] for p in lane["points"]]
    )


class StreamingStudioProcessor:
    def __init__(self, *, block_frames=BLOCK_FRAMES):
        if type(block_frames) is not int or not 1 <= block_frames <= 65536:
            raise BalagError("Studio block size must be an integer1..65536.")
        self.block_frames = block_frames

    def identity(self):
        root = Path(__file__).parent
        return {
            "name": "streaming-studio-v1",
            "implementation": digest(Path(__file__).read_text()),
            "helpers": {
                name: digest((root / name).read_text())
                for name in (
                    "source23.py",
                    "studio_preamp23.py",
                    "studio_tape23.py",
                    "studio_tape_stream23.py",
                    "studio_band23.py",
                    "studio_band_stream23.py",
                    "studio_ir23.py",
                    "ir_assets23.py",
                    "studio_ir_stream23.py",
                )
            },
            "libraries": {
                n: importlib.metadata.version(n) for n in ("numpy", "scipy", "soundfile")
            },
            "ffmpeg": subprocess.check_output(
                [executable("ffmpeg"), "-version"], text=True, timeout=10
            ).splitlines()[0],
            "block_frames": self.block_frames,
            "precision": "float64_state_and_wet_float32_delivery",
            "resampling": "wet_only_soxr_precision28_exact_integer_rate_double_wav",
            "timeline": "complete_history_then_project_endpoint_no_realtime_latency_claim",
        }

    @serial_audio_job
    def process(
        self,
        source,
        output,
        effect,
        sample_rate,
        frames,
        *,
        detector=None,
        trace=None,
        impulse=None,
    ):
        effect = validate_stage(effect, sample_rate, frames)
        if trace is not None or detector is not None and effect["op"] != "spectral_band":
            raise BalagError(
                "Only spectral bands consume external detectors; studio stages emit no reduction trace."
            )
        if effect["op"] == "spectral_band" and ("sidechain_track" in effect) != (
            detector is not None
        ):
            raise BalagError(
                "Spectral external detector must match its explicit source declaration."
            )
        ir_bytes = None
        if (effect["op"] == "convolve_ir") != (impulse is not None):
            raise BalagError(
                "Convolution requires its separate bound IR path; other stages consume no IR."
            )
        if impulse is not None:
            from .ir_assets23 import read_bound

            ir_bytes = read_bound(impulse, effect["studio"]["material"])
        source, output = Path(source), Path(output)
        if (
            source.is_symlink()
            or source.resolve() == output.resolve()
            or output.exists()
            or output.is_symlink()
        ):
            raise BalagError("Studio input must be regular and output a new distinct file.")
        require_memory()
        limit_threads()
        import numpy as np
        import soundfile as sf
        from scipy.signal import lfilter

        kernel = None
        if effect["op"] == "tape_echo":
            from .studio_tape_stream23 import TapeKernel

            kernel = TapeKernel(effect, sample_rate, np, lfilter)
        elif effect["op"] == "spectral_band":
            from .studio_band_stream23 import BandKernel

            kernel = BandKernel(effect, sample_rate, np, lfilter)
        elif effect["op"] == "convolve_ir":
            from .studio_ir_stream23 import IRKernel

            kernel = IRKernel(effect, sample_rate, ir_bytes, np, sf)
        quality = effect["oversample"]
        processing = sample_rate * quality
        block_frames = self.block_frames
        info = sf.info(source)
        if (info.samplerate, info.channels, info.frames) != (sample_rate, 2, frames):
            raise BalagError("Studio input must be complete aligned stereo project audio.")
        for block in sf.blocks(source, blocksize=block_frames, dtype="float64", always_2d=True):
            if not np.isfinite(block).all():
                raise BalagError("Studio input contains nonfinite audio.")
        if detector is not None:
            detector = Path(detector)
            if detector.is_symlink():
                raise BalagError("Studio detector must be a regular file.")
            d = sf.info(detector)
            if (d.samplerate, d.channels, d.frames) != (sample_rate, 2, frames):
                raise BalagError("Studio detector must be complete aligned stereo project audio.")
        peak = 0.0
        bypass = 0
        written = False
        try:
            with tempfile.TemporaryDirectory(prefix="balag-studio-", dir=output.parent) as folder:
                root = Path(folder)
                up = source

                def resample(path, target, rate, count):
                    run_audio(
                        [
                            executable("ffmpeg"),
                            "-v",
                            "error",
                            "-nostdin",
                            "-y",
                            "-threads",
                            "1",
                            "-filter_threads",
                            "1",
                            "-i",
                            str(path),
                            "-map_metadata",
                            "-1",
                            "-af",
                            f"aresample={rate}:resampler=soxr:precision=28,atrim=end_sample={count},asetpts=PTS-STARTPTS",
                            "-c:a",
                            "pcm_f64le",
                            str(target),
                        ]
                    )
                    metadata = sf.info(target)
                    if (metadata.samplerate, metadata.channels, metadata.frames) != (
                        rate,
                        2,
                        count,
                    ):
                        raise BalagError("Studio resampling returned unexpected frame geometry.")

                if quality > 1:
                    up = root / "upsampled.wav"
                    resample(source, up, processing, frames * quality)
                wet_high = root / "wet-processing.wav"
                states = {name: np.zeros((1, 2), dtype="float64") for name in ("pre", "post", "dc")}

                def section(name, block):
                    nonlocal states
                    b0, b1, a1 = effect["studio"][name]
                    y, states[name] = lfilter([b0, b1], [1.0, a1], block, axis=0, zi=states[name])
                    return y

                at = 0
                with (
                    sf.SoundFile(
                        wet_high,
                        mode="w",
                        samplerate=processing,
                        channels=2,
                        format="WAV",
                        subtype="DOUBLE",
                    ) as writer,
                    (
                        sf.SoundFile(detector) if detector is not None else nullcontext(None)
                    ) as detector_reader,
                ):
                    for block in sf.blocks(
                        up,
                        blocksize=min(block_frames, kernel.chunk_frames)
                        if kernel
                        else block_frames,
                        dtype="float64",
                        always_2d=True,
                    ):
                        if not np.isfinite(block).all():
                            raise BalagError("Studio wet input contains nonfinite audio.")
                        if effect["op"] == "spectral_band":
                            detector_block = (
                                detector_reader.read(len(block), dtype="float64", always_2d=True)
                                if detector_reader is not None
                                else None
                            )
                            wet = kernel.process(block, at, detector_block)
                        elif kernel is not None:
                            wet = kernel.process(block, at)
                        else:
                            positions = (np.arange(len(block), dtype="float64") + at) / quality
                            drive = 10 ** (values(effect, "drive_db", positions, np) / 20)
                            bias = values(effect, "bias", positions, np)
                            offset = np.tanh(bias)
                            u = section("pre", block)
                            nonlinear = (
                                np.tanh(u * drive[:, None] + bias[:, None]) - offset[:, None]
                            ) / (drive * (1 - offset * offset))[:, None]
                            # Preserve the exact analytic F(0)=0 identity, without
                            # resetting any pre/de-emphasis or DC filter state.
                            nonlinear[u == 0] = 0
                            wet = section("dc", section("post", nonlinear))
                        if not np.isfinite(wet).all():
                            raise BalagError("Studio wet processing produced nonfinite audio.")
                        writer.write(wet)
                        at += len(block)
                if at != frames * quality:
                    raise BalagError("Studio wet processing lost complete history.")
                wet_file = wet_high
                if quality > 1:
                    wet_file = root / "wet-output-rate.wav"
                    resample(wet_high, wet_file, sample_rate, frames)
                at = 0
                with (
                    sf.SoundFile(source) as dry_reader,
                    sf.SoundFile(wet_file) as wet_reader,
                    sf.SoundFile(
                        output,
                        mode="x",
                        samplerate=sample_rate,
                        channels=2,
                        format="WAV",
                        subtype="FLOAT",
                    ) as writer,
                ):
                    written = True
                    while at < frames:
                        count = min(block_frames, frames - at)
                        dry = dry_reader.read(count, dtype="float64", always_2d=True)
                        wet = wet_reader.read(count, dtype="float64", always_2d=True)
                        if len(dry) != count or len(wet) != count:
                            raise BalagError("Studio dry/wet histories have different geometry.")
                        positions = np.arange(count, dtype="float64") + at
                        amount = values(effect, "wet", positions, np)
                        gain = 10 ** (values(effect, "output_gain_db", positions, np) / 20)
                        mixed = dry.copy()
                        active = amount != 0
                        if effect["op"] == "spectral_band":
                            neutral = (values(effect, "gain_db", positions, np) == 0) & (
                                values(effect, "range_db", positions, np) == 0
                            )
                            active &= ~neutral
                        if effect["op"] == "convolve_ir" and kernel.identity:
                            active &= values(effect, "ir_gain_db", positions, np) != 0
                        mixed[active] = (
                            dry[active] * (1 - amount[active, None])
                            + wet[active] * amount[active, None]
                        )
                        mixed *= gain[:, None]
                        if (
                            not np.isfinite(mixed).all()
                            or np.max(np.abs(mixed)) > np.finfo("float32").max
                        ):
                            raise BalagError(
                                "Studio output is not representable as finite float32 audio."
                            )
                        delivered = mixed.astype("float32")
                        if not np.isfinite(delivered).all():
                            raise BalagError("Studio encoded block contains nonfinite audio.")
                        writer.write(delivered)
                        peak = max(peak, float(np.max(np.abs(delivered))))
                        bypass += int(np.count_nonzero((amount == 0) & (gain == 1)))
                        at += count
                encoded = sf.info(output)
                if (encoded.samplerate, encoded.channels, encoded.frames, encoded.subtype) != (
                    sample_rate,
                    2,
                    frames,
                    "FLOAT",
                ):
                    raise BalagError("Studio encoded output has incorrect geometry.")
                for block in sf.blocks(
                    output, blocksize=block_frames, dtype="float32", always_2d=True
                ):
                    if not np.isfinite(block).all():
                        raise BalagError("Studio final encoded audio is nonfinite.")
        except BaseException:
            if written:
                output.unlink(missing_ok=True)
            raise
        if not math.isfinite(peak):
            raise BalagError("Studio final output level is nonfinite.")
        return {
            "contract": "studio-stage-summary-v1",
            "model": effect["studio"]["contract"],
            "frames": frames,
            "channels": 2,
            "sample_rate": sample_rate,
            "processing_rate": processing,
            "sample_peak": peak,
            "dry_bypass_frames": bypass,
            "coefficients": effect["studio"],
            "kernel": kernel.summary() if kernel is not None else None,
            "automation": effect["automation"],
            "state": "full_history_including_wet_zero",
            "scope": "Reduced studio signal models; no hardware-fit, universal alias or hearing claim.",
        }
