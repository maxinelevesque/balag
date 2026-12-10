"""Bounded source-v13 own-sample granular voices; no engine/numerical imports."""

import copy

from .errors import BalagError

CONTRACT = "granular-instrument-v1"
MAX_SAMPLE_BYTES = 32 * 1024 * 1024
MAX_SAMPLE_SECONDS = 120
BOUNDS = {
    "density_hz": (0.5, 120, "hz", 12),
    "duration_seconds": (0.005, 1, "seconds", 0.1),
    "position": (0, 1, "dimensionless", 0),
    "scan_cycles_per_second": (-2, 2, "dimensionless", 0),
    "position_spread": (0, 1, "dimensionless", 0),
    "pitch_ratio": (0.25, 4, "dimensionless", 1),
    "pitch_spread_semitones": (0, 12, "semitones", 0),
    "gain": (0, 1, "dimensionless", 0.5),
    "pan_spread": (0, 1, "dimensionless", 0),
}


def add_schemas(result):
    from .schemas import ID, _number as n, _object as obj

    ref = {"type": "string", "pattern": r"^\$param:[a-z][a-z0-9_-]{0,47}$"}
    props = {
        key: {"oneOf": [n(low, high), ref]} for key, (low, high, _, _) in BOUNDS.items()
    }
    props.update(
        sample=ID,
        root_frequency_hz=n(20, 20000),
        envelope={"const": "hann"},
        interpolation={"enum": ["linear", "cubic"]},
        output_channels={"type": "integer", "enum": [1, 2]},
        max_grains=n(8, 128, integer=True),
        seed=n(0, 2147483647, integer=True),
    )
    body = copy.deepcopy(result["instrument-v12"]["oneOf"][-1])
    for key in ("spectrum", "wavetables"):
        body["properties"].pop(key)
    body["required"] = ["id", "envelope", "granular"]
    body["properties"]["granular"] = obj(
        props, ["sample", "root_frequency_hz", "envelope", "max_grains", "seed"]
    )
    project = copy.deepcopy(result["project-v12"])
    project["properties"]["schema_version"]["const"] = 13
    result.update(
        {
            "project-v13": project,
            "arrangement-v13": copy.deepcopy(result["arrangement-v12"]),
            "instrument-v13": {"oneOf": copy.deepcopy(result["instrument-v12"]["oneOf"]) + [body]},
        }
    )


def validate_instrument(data, label, *, _used_parameters=()):
    from .schemas import validate
    from .instrument_controls import validate_controls
    from .waveforms12 import validate_instrument as waveform
    from .expression9 import gated, amplitude_envelope

    validate(data, "instrument-v13", label)
    if "granular" not in data:
        return waveform(data, label, _used_parameters=_used_parameters)
    if amplitude_envelope(data) is None or not gated(data):
        raise BalagError("Granular voices require a note-gated amplitude envelope.")
    spec = data["granular"]
    if type(spec["max_grains"]) is not int or type(spec["seed"]) is not int or type(spec.get("output_channels", 1)) is not int:
        raise BalagError("Granular capacity, seed and output channels must be integers.")
    used, reference = validate_controls(data, label, set(_used_parameters))
    maxima = {}
    for key, (low, high, unit, default) in BOUNDS.items():
        maxima[key] = reference(spec.get(key, default), unit, low, high, "granular " + key)
    if maxima["density_hz"] * maxima["duration_seconds"] + 2 > spec["max_grains"]:
        raise BalagError("Worst-case grain density × duration requires two spare grain slots.")
    if spec.get("output_channels", 1) == 1 and maxima["pan_spread"] != 0:
        raise BalagError("Per-grain pan spread requires declared stereo output.")
    # Reuse v12 expression and ordered processor validation. The internal unity
    # spectral surrogate never enters source, rendering or cache identities.
    surrogate = copy.deepcopy(data)
    surrogate.pop("granular")
    surrogate["spectrum"] = {"kind": "additive", "partials": [{"ratio": 1, "level": 1}]}
    waveform(surrogate, label, _used_parameters=used)


def specs(patch):
    spec = patch["granular"]
    values = {key: spec.get(key, default) for key, (_, _, _, default) in BOUNDS.items()}
    return {
        "contract": CONTRACT,
        "sample": spec["sample"],
        "root_frequency_hz": spec["root_frequency_hz"],
        "controls": values,
        "envelope": spec["envelope"],
        "interpolation": spec.get("interpolation", "cubic"),
        "output_channels": spec.get("output_channels", 1),
        "max_grains": spec["max_grains"],
        "seed": spec["seed"],
        "clock": "Regular audio-rate note-local impulses; sample-offset aligned note onset; phase retained on density changes; controls/gate sampled at declared control quantum",
        "position": "Note-local integrated scan plus position and seeded offset; wrap normalized position/sample reads",
        "gate_tail": "Gate-off stops new grains; existing grains finish under finite global release/project budget",
        "random": "Independent actual-grain-counter hash streams bound to patch/per-event seeds; no hidden random generator",
        "sample_policy": "Immutable promoted mono own/local material; references and derivatives excluded before cache/job use",
        "limits": {"sample_bytes": MAX_SAMPLE_BYTES, "sample_seconds": MAX_SAMPLE_SECONDS, "minimum_frames": 4, "maximum_sample_rate": 384000},
        "quality": {"oversample": patch.get("quality", {}).get("oversample", 1)},
        "counter_period_grains": 1048573,
        "playback_ratio_guard": [1 / 64, 64],
        "alias_scope": "Linear/cubic playback interpolation is not an anti-alias guarantee",
    }
