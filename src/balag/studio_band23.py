"""Pure resonant parallel-band coefficients and detector/gain laws; no DSP."""

import cmath
import math

from .errors import BalagError
from .studio_preamp23 import _number

MODEL = "parallel-resonant-band-v1"
QUALITIES = (1,)
BOUNDS = {
    "frequency_hz": (30.0, 10000.0, "hz", 1000.0),
    "q": (0.25, 32.0, "dimensionless", 1.0),
    "gain_db": (-12.0, 12.0, "db", 0.0),
    "range_db": (-12.0, 12.0, "db", 0.0),
    "threshold_dbfs": (-80.0, 0.0, "dbfs", -24.0),
    "transition_db": (1.0, 36.0, "db", 12.0),
    "attack_seconds": (0.001, 2.0, "seconds", 0.01),
    "release_seconds": (0.005, 5.0, "seconds", 0.15),
    "wet": (0.0, 1.0, "dimensionless", 1.0),
    "output_gain_db": (-24.0, 12.0, "db", 0.0),
}
AUTOMATABLE = frozenset(BOUNDS) - {"frequency_hz", "q"}


def canonical(effect, rate):
    if type(rate) is not int or not 8000 <= rate <= 96000:
        raise BalagError("Spectral output rate must be an integer8000..96000.")
    if (
        not isinstance(effect, dict)
        or set(effect) - {"id", "op", "oversample", "sidechain_track", *BOUNDS}
        or not {"id", "op"} <= effect.keys()
        or effect["op"] != "spectral_band"
    ):
        raise BalagError("Spectral band needs explicit id/op and only declared controls.")
    from .project import identifier

    identifier(effect["id"], "spectral band ID")
    quality = effect.get("oversample", 1)
    if type(quality) is not int or quality not in QUALITIES:
        raise BalagError("Spectral band quality is exactly integer1; no nonlinear oversampling.")
    p = {"id": effect["id"], "op": "spectral_band", "oversample": 1}
    for field, (low, high, _, default) in BOUNDS.items():
        p[field] = _number(effect.get(field, default), field, low, high)
    if p["frequency_hz"] > 0.35 * rate or p["frequency_hz"] / p["q"] > 0.35 * rate:
        raise BalagError("Spectral frequency and bandwidth must be at most0.35 of output rate.")
    if "sidechain_track" in effect:
        p["sidechain_track"] = identifier(effect["sidechain_track"], "spectral detector track")
    return p


def coefficients(effect, rate):
    p = canonical(effect, rate)
    theta = 2 * math.pi * p["frequency_hz"] / rate
    beta = math.tan(math.pi * p["frequency_hz"] / (p["q"] * rate))
    gain = 1 / (1 + beta)
    b = [1 - gain, 0.0, gain - 1]
    a = [1.0, -2 * gain * math.cos(theta), 2 * gain - 1]
    radical = cmath.sqrt(a[1] * a[1] - 4 * a[2])
    poles = [(-a[1] + radical) / 2, (-a[1] - radical) / 2]
    if any(abs(pole) >= 1 for pole in poles) or not all(math.isfinite(v) for v in b + a):
        raise BalagError("Spectral filter has invalid finite/stability geometry.")
    return {
        "contract": MODEL,
        "output_rate": rate,
        "processing_rate": rate,
        "b": b,
        "a": a,
        "poles": [[v.real, v.imag] for v in poles],
        "coefficient_format": "b0,b1,b2; a0,a1,a2; a0=1",
        "detector": "linked_stereo_peak_of_separate_fixed_bandpass_then_attack_release",
        "gain_law": "gain_db+range_db*clamp((envelope_dbfs-threshold_dbfs)/transition_db,0,1)",
        "fixed": ["frequency_hz", "q", "oversample"],
        "automatable": sorted(AUTOMATABLE),
        "controls": p,
        "scope": "Reduced parallel band signal model; streaming/source/audio acceptance separate.",
    }


def envelope_step(previous, target, attack_seconds, release_seconds, rate):
    if type(rate) is not int or not 8000 <= rate <= 96000:
        raise BalagError("Spectral envelope rate must be integer8000..96000.")
    previous = _number(previous, "previous envelope", 0, math.inf)
    target = _number(target, "target envelope", 0, math.inf)
    attack = _number(attack_seconds, "attack_seconds", *BOUNDS["attack_seconds"][:2])
    release = _number(release_seconds, "release_seconds", *BOUNDS["release_seconds"][:2])
    pole = math.exp(-1 / ((attack if target > previous else release) * rate))
    return target + pole * (previous - target)


def gain_db(envelope, *, gain, range_, threshold, transition):
    envelope = _number(envelope, "band envelope", 0, math.inf)
    gain = _number(gain, "gain_db", *BOUNDS["gain_db"][:2])
    range_ = _number(range_, "range_db", *BOUNDS["range_db"][:2])
    threshold = _number(threshold, "threshold_dbfs", *BOUNDS["threshold_dbfs"][:2])
    transition = _number(transition, "transition_db", *BOUNDS["transition_db"][:2])
    amount = max(0.0, min(1.0, (20 * math.log10(max(envelope, 1e-8)) - threshold) / transition))
    return gain + range_ * amount
