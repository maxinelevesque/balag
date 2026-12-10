"""Bounded deterministic stereo dynamics and depth stages; numeric imports lazy."""

import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
from typing import Protocol

from .errors import BalagError
from .project import number
from .runtime import limit_threads, require_memory, serial_audio_job

BLOCK_FRAMES = 8192
MAX_TRACE_ROWS = 2048


class DepthProcessor(Protocol):
    def identity(self) -> dict: ...
    def process(
        self,
        source: Path,
        output: Path,
        effect: dict,
        sample_rate: int,
        frames: int,
        *,
        detector: Path | None = None,
        trace: Path | None = None,
    ) -> dict: ...


def validate_stage(effect, rate, frames):
    from .production14 import BOUNDS, AUTOMATABLE, canonical_effects

    if type(frames) is not int or frames < 1:
        raise BalagError("Depth stages require a positive integer full-project frame count.")
    if type(rate) is not int or not 8000 <= rate <= 96000:
        raise BalagError("Depth stages require an integer8000–96000Hz rate.")
    if not isinstance(effect, dict) or effect.get("op") not in BOUNDS:
        raise BalagError("Unknown dynamics/depth stage.")
    plain = {
        k: v
        for k, v in effect.items()
        if k not in {"automation", "delay_frames", "predelay_frames"}
    }
    canonical = canonical_effects([plain], sample_rate=rate, bars=1, bar_seconds=frames / rate)[0]
    kind = canonical["op"]
    lanes = effect.get("automation", {})
    if not isinstance(lanes, dict) or lanes.keys() - AUTOMATABLE[kind]:
        raise BalagError("Unsupported dynamics/depth live field.")
    canonical["automation"] = {}
    for field, lane in lanes.items():
        if (
            not isinstance(lane, dict)
            or not isinstance(lane.get("points"), list)
            or not 1 <= len(lane["points"]) <= 64
        ):
            raise BalagError("Depth controls require1–64frame-resolved points.")
        low, high, unit, _ = BOUNDS[kind][field]
        if lane.get("unit") != unit:
            raise BalagError("Depth control lane has the wrong unit.")
        previous = -1
        for point in lane["points"]:
            frame = point.get("frame")
            if type(frame) is not int or not previous < frame <= frames:
                raise BalagError("Depth control frames must increase within the project.")
            number(point.get("value"), field, low, high)
            previous = frame
        canonical["automation"][field] = lane
    if kind == "diffuser":
        canonical["delay_frames"] = [
            [max(1, round((d + c * canonical["stereo_offset_seconds"]) * rate)) for c in range(2)]
            for d in canonical["delays_seconds"]
        ]
    if kind == "reverb":
        from .production14 import REVERB_DELAYS

        canonical["delay_frames"] = [
            max(1, round(d * canonical["room_size"] * rate)) for d in REVERB_DELAYS
        ]
        canonical["predelay_frames"] = round(canonical["predelay_seconds"] * rate)
    for name in ("delay_frames", "predelay_frames"):
        if name in effect and effect[name] != canonical.get(name):
            raise BalagError("Resolved depth delay differs from its source geometry.")
    return canonical


def values(effect, field, start, count, np):
    lane = effect["automation"].get(field)
    if lane is None:
        return np.full(count, effect[field], dtype="float64")
    return np.interp(
        np.arange(start, start + count, dtype="float64"),
        [p["frame"] for p in lane["points"]],
        [p["value"] for p in lane["points"]],
    )


class _ReductionTrace:
    def __init__(self, frames, rate, np):
        self.np = np
        self.frames, self.rate = frames, rate
        self.width = max(math.ceil(rate / 100), math.ceil(frames / MAX_TRACE_ROWS))
        bins = math.ceil(frames / self.width)
        self.minimum = np.full(bins, np.inf)
        self.maximum = np.full(bins, -np.inf)
        self.total = np.zeros(bins)
        self.count = np.zeros(bins, dtype="int64")

    def add(self, start, reduction):
        np = self.np
        indices = np.arange(start, start + len(reduction)) // self.width
        np.minimum.at(self.minimum, indices, reduction)
        np.maximum.at(self.maximum, indices, reduction)
        np.add.at(self.total, indices, reduction)
        np.add.at(self.count, indices, 1)

    def result(self):
        if not self.np.all(self.count > 0):
            raise BalagError("Gain-reduction trace is incomplete.")
        return {
            "contract": "gain-reduction-trace-v1",
            "sample_rate": self.rate,
            "frames": self.frames,
            "window_frames": self.width,
            "columns": ["start_frame", "frames", "minimum_db", "mean_db", "maximum_db"],
            "rows": [
                [
                    i * self.width,
                    int(n),
                    float(self.minimum[i]),
                    float(self.total[i] / n),
                    float(self.maximum[i]),
                ]
                for i, n in enumerate(self.count)
            ],
            "includes_makeup": False,
            "includes_wet_blend": False,
            "minimum_db": float(self.minimum.min()),
            "maximum_db": float(self.maximum.max()),
            "mean_db": float(self.total.sum() / self.frames),
        }


def _compress(block, detector, effect, start, state, rate, trace, np):
    count = len(block)
    peak = np.max(np.abs(detector), axis=1)
    attack = np.exp(-1 / (values(effect, "attack_seconds", start, count, np) * rate))
    release = np.exp(-1 / (values(effect, "release_seconds", start, count, np) * rate))
    envelope = np.empty(count)
    previous = state["envelope"]
    for i, target in enumerate(peak):
        coefficient = attack[i] if target > previous else release[i]
        previous = float(target + coefficient * (previous - target))
        envelope[i] = previous
    state["envelope"] = previous
    over = 20 * np.log10(np.maximum(envelope, 1e-8)) - values(
        effect, "threshold_dbfs", start, count, np
    )
    slope = 1 / values(effect, "ratio", start, count, np) - 1
    knee = values(effect, "knee_db", start, count, np)
    reduction = slope * np.maximum(over, 0)
    soft = (knee > 0) & (over > -knee / 2) & (over < knee / 2)
    reduction[soft] = slope[soft] * (over[soft] + knee[soft] / 2) ** 2 / (2 * knee[soft])
    gain = 10 ** ((reduction + values(effect, "makeup_gain_db", start, count, np)) / 20)
    wet = values(effect, "wet", start, count, np)
    trace.add(start, reduction)
    return block * ((1 - wet) + wet * gain)[:, None]


def _lookup(indices, channel, start, block, history, np):
    result = np.zeros(len(indices), dtype="float64")
    previous = (indices >= 0) & (indices < start)
    current = indices >= start
    result[previous] = history[indices[previous] % len(history), channel]
    result[current] = block[indices[current] - start, channel]
    return result


def _chorus(block, effect, start, state, rate, np):
    positions = np.arange(start, start + len(block))
    wet_signal = np.zeros_like(block)
    for voice in range(effect["voices"]):
        for channel in range(2):
            phase = (
                2
                * np.pi
                * (
                    effect["rate_hz"] * positions / rate
                    + voice / effect["voices"]
                    + channel * effect["stereo_phase_cycles"]
                )
            )
            delay = rate * (effect["delay_seconds"] + effect["depth_seconds"] * np.sin(phase))
            wanted = positions - delay
            left = np.floor(wanted).astype("int64")
            fraction = wanted - left
            a = _lookup(left, channel, start, block, state["history"], np)
            b = _lookup(left + 1, channel, start, block, state["history"], np)
            wet_signal[:, channel] += (a + (b - a) * fraction) / effect["voices"]
    retained = min(len(block), len(state["history"]))
    state["history"][positions[-retained:] % len(state["history"])] = block[-retained:]
    wet = values(effect, "wet", start, len(block), np)
    gain = 10 ** (values(effect, "output_gain_db", start, len(block), np) / 20)
    return (block * (1 - wet[:, None]) + wet_signal * wet[:, None]) * gain[:, None]


def _motion(block, effect, start, state, rate, np):
    positions = np.arange(start, start + len(block))
    wave = np.sin(2 * np.pi * (effect["rate_hz"] * positions / rate + effect["phase_cycles"]))
    pan = np.clip(
        values(effect, "position", start, len(block), np)
        + values(effect, "depth", start, len(block), np) * wave,
        -1,
        1,
    )
    angle = (pan + 1) * (np.pi / 4)
    gain = np.column_stack((np.cos(angle), np.sin(angle))) * math.sqrt(2)
    wet = values(effect, "wet", start, len(block), np)
    return block * ((1 - wet[:, None]) + wet[:, None] * gain)


def _diffuse(block, effect, start, state, rate, np):
    response = block.copy()
    g = effect["coefficient"]
    from .kernels import diffuse

    for pair in state["lines"]:
        stage = np.empty_like(response)
        for channel, line in enumerate(pair):
            diffuse(response, stage, channel, start, line, g, np)  # Exact reference loop in kernels.c.
        response = stage
    wet = values(effect, "wet", start, len(block), np)
    gain = 10 ** (values(effect, "output_gain_db", start, len(block), np) / 20)
    return (block * (1 - wet[:, None]) + response * wet[:, None]) * gain[:, None]


def _reverb(block, effect, start, state, rate, np):
    from .kernels import reverb

    response = np.empty_like(block)
    # Exact reference per-sample loop in kernels.c (predelay, four damped lines, H/2 mixing).
    state["damped"] = reverb(block, response, start, state["lines"], state["feedback"], state["damped"],
                             state["damping"], state["predelay"], np)
    wet = values(effect, "wet", start, len(block), np)
    gain = 10 ** (values(effect, "output_gain_db", start, len(block), np) / 20)
    return (block * (1 - wet[:, None]) + response * wet[:, None]) * gain[:, None]


def _spatial_state(effect, rate, np):
    kind = effect["op"]
    if kind == "chorus":
        return {
            "history": np.zeros(
                (math.ceil((effect["delay_seconds"] + effect["depth_seconds"]) * rate) + 2, 2)
            )
        }
    if kind == "diffuser":
        return {"lines": [[np.zeros(n) for n in pair] for pair in effect["delay_frames"]]}
    if kind == "reverb":
        return {
            "lines": [np.zeros(n) for n in effect["delay_frames"]],
            "feedback": [
                math.exp(-math.log(1000) * (n / rate) / effect["decay_seconds"])
                for n in effect["delay_frames"]
            ],
            "damped": (0, 0, 0, 0),
            "damping": math.exp(-2 * math.pi * effect["damping_hz"] / rate),
            "predelay": np.zeros((effect["predelay_frames"], 2)),
        }
    return {}


SPATIAL = {"chorus": _chorus, "stereo_motion": _motion, "diffuser": _diffuse, "reverb": _reverb}


class StreamingDepthProcessor:
    def identity(self):
        return {
            "name": "streaming-dynamics-depth-v1",
            "implementation": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "kernels": hashlib.sha256(Path(__file__).with_name("kernels.py").read_bytes()).hexdigest(),
            "controls": hashlib.sha256(
                Path(__file__).with_name("production14.py").read_bytes()
            ).hexdigest(),
            "libraries": {n: importlib.metadata.version(n) for n in ("numpy", "soundfile")},
            "block_frames": BLOCK_FRAMES,
            "detector": "linked_stereo_peak_linear_attack_release",
            "lookahead_latency_frames": 0,
            "trace_max_rows": MAX_TRACE_ROWS,
        }

    @serial_audio_job
    def process(self, source, output, effect, sample_rate, frames, *, detector=None, trace=None):
        from contextlib import ExitStack

        effect = validate_stage(effect, sample_rate, frames)
        source, output = Path(source), Path(output)
        if source.resolve() == output.resolve() or output.exists() or output.is_symlink():
            raise BalagError("Depth output must be a new file distinct from its source.")
        if bool(effect.get("sidechain_track")) != (detector is not None):
            raise BalagError("External detector audio and declared sidechain_track must agree.")
        if detector is not None and effect["op"] != "compressor":
            raise BalagError("Only compression consumes an external detector.")
        if trace is not None:
            trace = Path(trace)
            if (
                trace.exists()
                or trace.is_symlink()
                or trace.resolve() in (source.resolve(), output.resolve())
            ):
                raise BalagError("Reduction trace must use a new distinct file.")
        require_memory()
        limit_threads()
        import numpy as np
        import soundfile as sf

        state = (
            {"envelope": 0.0}
            if effect["op"] == "compressor"
            else _spatial_state(effect, sample_rate, np)
        )
        reduction = (
            _ReductionTrace(frames, sample_rate, np) if effect["op"] == "compressor" else None
        )
        output_peak = 0.0
        if trace is not None and reduction is None:
            raise BalagError("Only compression emits a gain-reduction trace.")
        with ExitStack() as stack:
            reader = stack.enter_context(sf.SoundFile(source))
            control = reader if detector is None else stack.enter_context(sf.SoundFile(detector))
            for stream in (reader, control):
                if (stream.samplerate, stream.channels, len(stream)) != (sample_rate, 2, frames):
                    raise BalagError(
                        "Depth input/detector must be complete aligned stereo project audio."
                    )
            writer = stack.enter_context(
                sf.SoundFile(
                    output,
                    mode="w",
                    samplerate=sample_rate,
                    channels=2,
                    format="WAV",
                    subtype="FLOAT",
                )
            )
            for start in range(0, frames, BLOCK_FRAMES):
                count = min(BLOCK_FRAMES, frames - start)
                block = reader.read(count, dtype="float64", always_2d=True)
                detection = (
                    block
                    if control is reader
                    else control.read(count, dtype="float64", always_2d=True)
                )
                if (
                    len(block) != count
                    or len(detection) != count
                    or not np.isfinite(block).all()
                    or not np.isfinite(detection).all()
                ):
                    raise BalagError("Depth audio is truncated or non-finite.")
                if reduction is not None:
                    result = _compress(
                        block, detection, effect, start, state, sample_rate, reduction, np
                    )
                else:
                    result = SPATIAL[effect["op"]](block, effect, start, state, sample_rate, np)
                output_peak = max(output_peak, float(np.max(np.abs(result))))
                if (
                    not np.isfinite(result).all()
                    or np.max(np.abs(result)) > np.finfo(np.float32).max
                ):
                    raise BalagError("Depth stage produced non-finite audio.")
                writer.write(result)
        if reduction is None:
            summary = {
                "effect_id": effect["id"],
                "op": effect["op"],
                "output_peak_linear": output_peak,
            }
            if effect["op"] == "reverb":
                summary.update(
                    delay_frames=effect["delay_frames"],
                    feedback_gains=state["feedback"],
                    maximum_feedback_gain=max(state["feedback"]),
                    nominal_per_line_decay_seconds=effect["decay_seconds"],
                )
            if effect["op"] == "diffuser":
                summary.update(
                    delay_frames=effect["delay_frames"], coefficient=effect["coefficient"]
                )
            return summary
        measured = reduction.result()
        if trace is not None:
            trace.write_text(
                json.dumps(
                    {**measured, "effect_id": effect["id"], "processor": self.identity()},
                    separators=(",", ":"),
                    allow_nan=False,
                )
                + "\n"
            )
        return {
            "effect_id": effect["id"],
            "minimum_reduction_db": measured["minimum_db"],
            "maximum_reduction_db": measured["maximum_db"],
            "mean_reduction_db": measured["mean_db"],
            "final_detector_envelope": state["envelope"],
            "trace_rows": len(measured["rows"]),
            "trace_window_frames": measured["window_frames"],
        }
