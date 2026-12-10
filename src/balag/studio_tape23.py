"""Pure idealized tape-echo controls and geometry; not a streaming renderer."""

import math

from .errors import BalagError
from .studio_preamp23 import _number

MODEL = "fractional-feedback-tape-v1"
BOUNDS = {
    "delay_seconds": (0.02, 2.0, "seconds", 0.25),
    "feedback": (0.0, 0.95, "dimensionless", 0.35),
    "damping_hz": (30.0, 10000.0, "hz", 1800.0),
    "drive_db": (0.0, 24.0, "db", 0.0),
    "wow_hz": (0.05, 2.0, "hz", 0.3),
    "wow_depth_seconds": (0.0, 0.01, "seconds", 0.0),
    "flutter_hz": (2.0, 20.0, "hz", 6.0),
    "flutter_depth_seconds": (0.0, 0.001, "seconds", 0.0),
    "phase_cycles": (0.0, 1.0, "dimensionless", 0.0),
    "wet": (0.0, 1.0, "dimensionless", 0.25),
    "output_gain_db": (-24.0, 12.0, "db", 0.0),
}
AUTOMATABLE = frozenset(("feedback", "drive_db", "wet", "output_gain_db"))


def canonical(effect, rate):
    if type(rate) is not int or not 8000 <= rate <= 96000:
        raise BalagError("Tape output sample rate must be an integer8000..96000.")
    if (
        not isinstance(effect, dict)
        or set(effect) - {"id", "op", "oversample", *BOUNDS}
        or not {"id", "op"} <= effect.keys()
        or effect["op"] != "tape_echo"
    ):
        raise BalagError("Tape echo needs explicit id/op and only declared controls.")
    from .project import identifier

    identifier(effect["id"], "tape effect ID")
    quality = effect.get("oversample", 1)
    if type(quality) is not int or quality not in (1, 2, 4):
        raise BalagError("Tape oversample must be one of1,2,4.")
    result = {"id": effect["id"], "op": "tape_echo", "oversample": quality}
    for name, (low, high, _, default) in BOUNDS.items():
        result[name] = _number(effect.get(name, default), name, low, high)
    if result["damping_hz"] > 0.35 * rate:
        raise BalagError("Tape damping_hz must be at most0.35 of output rate.")
    minimum = (
        result["delay_seconds"] - result["wow_depth_seconds"] - result["flutter_depth_seconds"]
    )
    if minimum * rate * quality < 2:
        raise BalagError("Tape minimum modulated delay must exceed two processing samples.")
    return result


def geometry(effect, rate):
    p = canonical(effect, rate)
    processing = rate * p["oversample"]
    depth = p["wow_depth_seconds"] + p["flutter_depth_seconds"]
    minimum, maximum = p["delay_seconds"] - depth, p["delay_seconds"] + depth
    return {
        "contract": MODEL,
        "output_rate": rate,
        "processing_rate": processing,
        "minimum_delay_seconds": minimum,
        "maximum_delay_seconds": maximum,
        "ring_frames": math.ceil(maximum * processing) + 2,
        "chunk_frames": min(8192, math.floor(minimum * processing) - 1),
        "damping_pole": math.exp(-2 * math.pi * p["damping_hz"] / processing),
        "maximum_feedback": 0.95,
        "read_interpolation": "linear_two_prior_samples",
        "time_origin": "project_start",
        "controls": p,
    }


def delay_frames(effect, rate, frame):
    """Scalar diagnostic, evaluated on the processing-rate project clock."""
    p = canonical(effect, rate)
    if type(frame) is not int or frame < 0:
        raise BalagError("Tape diagnostic frame must be a nonnegative integer.")
    processing = rate * p["oversample"]
    t = frame / processing
    delay = p["delay_seconds"]
    for prefix in ("wow", "flutter"):
        delay += p[prefix + "_depth_seconds"] * math.sin(
            2 * math.pi * (p[prefix + "_hz"] * t + p["phase_cycles"])
        )
    return processing * delay
