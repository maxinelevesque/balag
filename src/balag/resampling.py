"""Source-bound own render -> promoted mono material; explicit serial worker only."""

import hashlib
import os
from pathlib import Path
import tempfile

from . import assets, jobs
from .authoring import _directory, _publish_new
from .bounded_io import read_json
from .errors import BalagError
from .project import digest, number
from .runtime import audio_job, executable, limit_threads, require_memory, run_audio

CONTRACT = "owned-render-resample-v1"


def resample(source, destination, *, root_frequency_hz, bars=None, solo=None, sample_rate=24000):
    """Retain durable render work on failure; reuse only verified exact-source work."""
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise BalagError("Own resampling is worker-only; use the authorized serial audio worker.")
    root_frequency_hz = float(number(root_frequency_hz, "declared sample root frequency", 20, 20000))
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise BalagError("Resampled material rate must be an integer8000–96000Hz.")
    destination = _directory(Path(destination).absolute())
    cache = destination / ".balag-cache/resampling"
    cache.mkdir(parents=True, exist_ok=True)
    _directory(cache)
    with tempfile.TemporaryDirectory(prefix=".capture-", dir=cache) as temporary:
        capture = Path(temporary)
        jobs.create_job(source, capture / "job", bars=bars, solo=solo, stems=True)
        request = jobs._request(capture / "job")
        seconds = request["geometry"]["frames"] / request["geometry"]["sample_rate"]
        from .granular13 import MAX_SAMPLE_BYTES, MAX_SAMPLE_SECONDS

        frames = round(seconds * sample_rate)
        if seconds > MAX_SAMPLE_SECONDS or frames * 4 + 4096 > MAX_SAMPLE_BYTES:
            raise BalagError("Own resampling selection exceeds granular material time/byte bounds.")
        require_memory()
        limit_threads()
        from .job_worker import runtime_identity, execute

        with audio_job():
            runtime = runtime_identity()
            intent = {
                "contract": CONTRACT,
                "job_id": request["job_id"],
                "runtime": runtime,
                "conversion_implementation": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "sample_rate": sample_rate,
                "frames": frames,
                "root_frequency_hz": root_frequency_hz,
                "conversion": "Stereo arithmetic mean -> soxr precision28 -> mono float32 WAV; no normalization",
            }
            key = digest(intent)
            output = cache / key
            if output.is_symlink():
                raise BalagError("Own resampling cache must be a regular directory.")
            if not output.exists():
                # This captured source/job survives any subsequent render failure.
                _publish_new(capture, output)
            if jobs._request(output / "job") != request:
                raise BalagError("Retained own material job differs from its source-bound request.")
            receipt_path = output / "receipt.json"
            if receipt_path.exists():
                receipt = read_json(receipt_path, jobs.MAX_METADATA)
                _verify(output, destination, receipt, intent, key)
                return {**receipt, "directory": str(output), "reused": True}
            # execute owns a process-safe lock and verifies runtime equality before
            # reuse. Completed raw nodes/stages remain after a handled interruption.
            result = execute(output / "job", stop_after="render")
            if result["runtime"] != runtime:
                raise BalagError("Own resampling runtime changed during execution.")
            state = jobs.status(output / "job")
            render_stage = state["verified_stages"]["render"]
            inventory = {row["name"]: row for row in jobs.artifacts(output / "job")["artifacts"]}
            canonical = output / "job" / inventory["mix.wav"]["path"]
            pending = output / "mono.pending.wav"
            try:
                run_audio([
                    executable("ffmpeg"), "-v", "error", "-nostdin", "-y", "-threads", "1",
                    "-i", str(canonical), "-af",
                    "pan=mono|c0=0.5*c0+0.5*c1,aresample=" + str(sample_rate) + ":resampler=soxr:precision=28",
                    "-map_metadata", "-1", "-c:a", "pcm_f32le", str(pending),
                ])
                import soundfile as sf
                import numpy as np

                geometry = sf.info(pending)
                if (geometry.channels, geometry.samplerate, geometry.frames, geometry.subtype) != (1, sample_rate, frames, "FLOAT"):
                    raise BalagError("Own material conversion produced unexpected geometry.")
                peak, sum_squares, measured_frames = 0.0, 0.0, 0
                for block in sf.blocks(pending, blocksize=65536):
                    if not np.isfinite(block).all():
                        raise BalagError("Own material contains non-finite audio.")
                    peak = max(peak,float(np.max(np.abs(block))))
                    sum_squares += float(np.sum(block.astype("float64")**2))
                    measured_frames += len(block)
                material = jobs._hash_file(pending, maximum=MAX_SAMPLE_BYTES)
                frozen = output / "mono.wav"
                if frozen.exists():
                    if jobs._hash_file(frozen, maximum=MAX_SAMPLE_BYTES) != material:
                        raise BalagError("Retained own material changed during recovery.")
                else:
                    _publish_new(pending, frozen)
            finally:
                pending.unlink(missing_ok=True)
            lineage = {
                "contract": CONTRACT, "resampling_id": key, "source_id": request["source_id"],
                "source_job_id": request["job_id"], "render_receipt_id": render_stage["receipt_id"],
                "canonical_sha256": inventory["mix.wav"]["sha256"], "runtime": runtime,
                "selection": request["selection"], "root_frequency_hz": root_frequency_hz,
                "material": {**material, "sample_rate": sample_rate, "frames": frames, "channels": 1,
                    "sample_peak_linear":peak,"rms_linear":(sum_squares/measured_frames)**.5},
                "conversion": intent["conversion"],
            }
            record = assets.import_sample(destination, frozen, provenance=lineage)
            from .job_transport import export_job
            from .render_journal import _atomic_json

            capsule = export_job(output / "job", output / "checkpoint.tar.gz")
            receipt = {
                "contract": CONTRACT, "resampling_id": key, "intent": intent, "lineage": lineage,
                "sample_id": record["id"], "sample_sha256": record["sha256"], "checkpoint": capsule,
                "policy": "Own frozen source/promoted samples only; reference checks precede cache/render; no paid API",
            }
            receipt["receipt_id"] = digest(receipt)
            _verify(output, destination, receipt, intent, key)
            descriptor = os.open(output, os.O_RDONLY | os.O_DIRECTORY)
            try:
                _atomic_json(descriptor, "receipt.json", receipt, jobs.MAX_METADATA)
            finally:
                os.close(descriptor)
            return {**receipt, "directory": str(output), "reused": False}


def _verify(output, destination, receipt, intent, key):
    if (
        receipt.get("contract") != CONTRACT or receipt.get("resampling_id") != key
        or receipt.get("intent") != intent
        or receipt.get("receipt_id") != digest({k: v for k, v in receipt.items() if k != "receipt_id"})
    ):
        raise BalagError("Own material receipt differs from its exact intent/identity.")
    state = jobs.status(output / "job")
    stage = state["verified_stages"].get("render")
    record = assets.load_asset(destination, receipt["sample_id"])
    material = jobs._hash_file(output / "mono.wav")
    lineage = receipt["lineage"]
    if (
        not stage or stage["runtime"] != intent["runtime"]
        or stage["receipt_id"] != lineage["render_receipt_id"]
        or lineage["source_job_id"] != state["job_id"]
        or lineage["source_id"] != state["source_id"]
        or material["sha256"] != receipt["sample_sha256"]
        or record["sha256"] != receipt["sample_sha256"]
        or record["provenance"]["details"] != lineage
        or any(material[k] != lineage["material"][k] for k in material)
    ):
        raise BalagError("Own material bytes/source/render lineage failed verification.")
    if (output / "checkpoint.tar.gz").exists():
        capsule = jobs._hash_file(output / "checkpoint.tar.gz")
        if any(capsule[k] != receipt["checkpoint"][k] for k in capsule):
            raise BalagError("Own material source checkpoint changed.")
    elif (output / "receipt.json").exists():
        raise BalagError("Own material source checkpoint is missing.")
