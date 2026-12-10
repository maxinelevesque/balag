"""Pure reduced preamp coefficients and scalar transfer; no DSP or public adapter.

Matched first-order emphasis surrounds a declared biased soft clip. This is a
bounded signal model, not a fitted transformer/tube circuit or hysteresis model.
Actual streaming, source23, routing and audio acceptance are separate work.
"""

import math

from .errors import BalagError

MODEL = "emphasis-preamp-v1"
BOUNDS = {
    "drive_db": (0.0, 24.0, "db", 6.0),
    "tone_db": (-12.0, 12.0, "db", 0.0),
    "tone_hz": (30.0, 10000.0, "hz", 700.0),
    "bias": (-0.5, 0.5, "dimensionless", 0.0),
    "dc_hz": (5.0, 80.0, "hz", 10.0),
    "wet": (0.0, 1.0, "dimensionless", 1.0),
    "output_gain_db": (-24.0, 12.0, "db", 0.0),
}
AUTOMATABLE = frozenset(("drive_db", "bias", "wet", "output_gain_db"))


def _number(value, label, low, high):
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise BalagError(f"{label} must be finite within {low}..{high}.")
    return float(value)


def canonical(effect, rate):
    if type(rate) is not int or not 8000 <= rate <= 96000:
        raise BalagError("Preamp output sample rate must be an integer within 8000..96000.")
    if (
        not isinstance(effect, dict)
        or set(effect) - {"id", "op", "oversample", *BOUNDS}
        or not {"id", "op"} <= effect.keys()
        or effect["op"] != "colour_preamp"
    ):
        raise BalagError("Preamp needs explicit id/op and only declared controls.")
    from .project import identifier

    identifier(effect["id"], "preamp effect ID")
    quality = effect.get("oversample", 1)
    if type(quality) is not int or quality not in (1, 2, 4):
        raise BalagError("Preamp oversample must be one of 1,2,4.")
    result = {"id": effect["id"], "op": "colour_preamp", "oversample": quality}
    for name, (low, high, _, default) in BOUNDS.items():
        result[name] = _number(effect.get(name, default), name, low, high)
    if result["tone_hz"] > 0.35 * rate:
        raise BalagError("Preamp tone_hz must be at most 0.35 of the output sample rate.")
    return result


def coefficients(effect, rate):
    """Fixed bilinear first-order sections, each [b0,b1,a1] with a0=1.

    Both matched sections use the same prewarped analogue w. Their combined
    linear transfer cancels; the declared DC highpass remains in the wet path.
    Coefficients are fixed for the whole instance, not modulated/reset per block.
    """
    p = canonical(effect, rate)
    processing = rate * p["oversample"]
    k = 2 * processing
    w = k * math.tan(math.pi * p["tone_hz"] / processing)
    a = 10 ** (p["tone_db"] / 20)
    pre = [(a * k + w) / (k + w), (w - a * k) / (k + w), (w - k) / (k + w)]
    post = [(k + w) / (a * k + w), (w - k) / (a * k + w), (w - a * k) / (a * k + w)]
    dc_w = k * math.tan(math.pi * p["dc_hz"] / processing)
    dc = [k / (k + dc_w), -k / (k + dc_w), (dc_w - k) / (dc_w + k)]
    if any(not math.isfinite(v) for row in (pre, post, dc) for v in row) or any(
        abs(row[2]) >= 1 for row in (pre, post, dc)
    ):
        raise BalagError("Preamp coefficient stability/finite bounds failed.")
    return {
        "contract": MODEL,
        "output_rate": rate,
        "processing_rate": processing,
        "pre": pre,
        "post": post,
        "dc": dc,
        "coefficient_format": "b0,b1,a1; a0=1",
        "controls": p,
        "fixed": ["tone_db", "tone_hz", "dc_hz", "oversample"],
        "automatable": sorted(AUTOMATABLE),
        "scope": "Fixed emphasis, soft clip and DC-block model; no streaming/native/audio or hardware-fit claim.",
    }


def nonlinear(value, drive_db, bias):
    """Scalar reference with zero output at zero and unit small-signal slope.

    The analytic slope calibration is part of the mechanism, not per-clip gain
    matching, peak limiting or output loudness normalization.
    """
    if type(value) not in (int, float) or not math.isfinite(value):
        raise BalagError("Preamp scalar input must be finite.")
    drive = _number(drive_db, "drive_db", *BOUNDS["drive_db"][:2])
    bias = _number(bias, "bias", *BOUNDS["bias"][:2])
    amount = 10 ** (drive / 20)
    offset = math.tanh(bias)
    return (math.tanh(amount * value + bias) - offset) / (amount * (1 - offset * offset))
