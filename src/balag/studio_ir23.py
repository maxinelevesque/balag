"""Pure owned-IR controls and bounded conversion/convolution geometry; no DSP."""

import math

from .errors import BalagError
from .studio_preamp23 import _number

MODEL = "owned-overlap-add-ir-v1"
QUALITIES = (1,)
BOUNDS = {
    "ir_gain_db": (-24.0, 24.0, "db", 0.0),
    "wet": (0.0, 1.0, "dimensionless", 1.0),
    "output_gain_db": (-24.0, 12.0, "db", 0.0),
}
AUTOMATABLE = frozenset(BOUNDS)
MAX_IRS = 16
MAX_SECONDS = 2
MAX_CONVERTED_BYTES = 64 * 1024**2
MAX_RATE_FACTOR = 1024
BLOCK_FRAMES = 8192
MAX_FFT_FRAMES = 262144


def canonical(effect, rate):
    if type(rate) is not int or not 8000 <= rate <= 96000:
        raise BalagError("IR output rate must be an integer8000..96000.")
    if (
        not isinstance(effect, dict)
        or set(effect) - {"id", "op", "ir_id", "ir_rate_policy", "oversample", *BOUNDS}
        or not {"id", "op", "ir_id"} <= effect.keys()
        or effect["op"] != "convolve_ir"
    ):
        raise BalagError("Convolution needs explicit id/op/owned ir_id and only declared controls.")
    from .project import identifier

    identifier(effect["id"], "IR effect ID")
    identifier(effect["ir_id"], "owned IR ID")
    quality = effect.get("oversample", 1)
    if type(quality) is not int or quality != 1:
        raise BalagError("Convolution quality is exactly integer1.")
    policy = effect.get("ir_rate_policy", "strict")
    if policy not in ("strict", "causal_sinc"):
        raise BalagError("IR rate policy must be strict or causal_sinc.")
    p = {
        "id": effect["id"],
        "op": "convolve_ir",
        "ir_id": effect["ir_id"],
        "ir_rate_policy": policy,
        "oversample": 1,
    }
    for name, (low, high, _, default) in BOUNDS.items():
        p[name] = _number(effect.get(name, default), name, low, high)
    return p


def geometry(effect, rate, ir):
    p = canonical(effect, rate)
    if not isinstance(ir, dict) or set(ir) != {"frames", "sample_rate", "channels"}:
        raise BalagError("IR geometry needs exactly frames/sample_rate/channels.")
    frames, source_rate, channels = ir["frames"], ir["sample_rate"], ir["channels"]
    if type(source_rate) is not int or not 8000 <= source_rate <= 192000:
        raise BalagError("IR source rate must be integer8000..192000.")
    if type(channels) is not int or channels not in (1, 2):
        raise BalagError("IR must be mono or corresponding-channel stereo.")
    if type(frames) is not int or not 1 <= frames <= MAX_SECONDS * source_rate:
        raise BalagError("IR needs positive duration at most2seconds.")
    divisor = math.gcd(rate, source_rate)
    up, down = rate // divisor, source_rate // divisor
    if rate != source_rate and p["ir_rate_policy"] == "strict":
        raise BalagError(
            "Strict IR rate differs from project; explicitly choose causal_sinc or convert owned material first."
        )
    if max(up, down) > MAX_RATE_FACTOR:
        raise BalagError(
            "IR rational conversion exceeds1024rate factor; use a supported owned conversion first."
        )
    factor = max(up, down)
    taps = 1 if up == down == 1 else 32 * factor + 1
    converted = ((frames - 1) * up + taps - 1) // down + 1
    latency = [0, 1] if taps == 1 else [16 * factor, down]
    fft = 1 << (BLOCK_FRAMES + converted - 2).bit_length()
    if fft > MAX_FFT_FRAMES:
        raise BalagError("IR overlap-add transform exceeds262144frames.")
    return {
        "contract": MODEL,
        "output_rate": rate,
        "source_geometry": dict(ir),
        "converted_frames": converted,
        "converted_stereo_double_bytes": converted * 2 * 8,
        "up": up,
        "down": down,
        "fir_taps": taps,
        "fir_window": ["kaiser", 8.6],
        "group_delay_output_frames": latency,
        "ir_density_factor": [down, up],
        "rate_policy": p["ir_rate_policy"],
        "block_frames": BLOCK_FRAMES,
        "fft_frames": fft,
        "channels": "mono_to_two_independent_or_stereo_corresponding_channels",
        "tail_policy": "full_convolution_history_then_project_endpoint",
        "controls": p,
    }


def coefficients(effect, rate):
    """Pure unresolved source recipe; owned material is bound before rendering."""
    p = canonical(effect, rate)
    return {
        "contract": MODEL,
        "output_rate": rate,
        "processing_rate": rate,
        "controls": p,
        "asset_binding": "owned-ir-material-v1-required-before-processing",
        "fixed": ["ir_id", "ir_rate_policy", "oversample"],
        "automatable": sorted(AUTOMATABLE),
    }
