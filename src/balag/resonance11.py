"""Source-v11 excitation/body instruments and literal modal body processors."""

import copy

from .errors import BalagError

CONTRACT = "resonant-instrument-v1"


def add_schemas(result):
    from .schemas import ID, _number as n, _object as obj

    ref = {"type": "string", "pattern": r"^\$param:[a-z][a-z0-9_-]{0,47}$"}

    def control(low, high):
        return {"oneOf": [n(low, high), ref]}

    def modal(*, processor=False):
        value = n if processor else control
        props = {
            "kind": {"const": "modal"},
            "tuning_ratio": value(0.0625, 16),
            "decay_scale": value(0.125, 8),
            "gain": value(0, 1),
            "modes": {
                "type": "array",
                "minItems": 1,
                "maxItems": 16,
                "items": obj(
                    {"ratio": n(0.0625, 32), "level": n(0, 1), "decay_seconds": n(0.02, 16)},
                    ["ratio", "level", "decay_seconds"],
                ),
            },
        }
        required = ["kind", "modes"]
        if processor:
            props.update(id=ID, wet=n(0, 1))
            required.append("id")
        return obj(props, required)

    excitation = []
    for kind in ("impulse", "noise", "sample"):
        props = {"kind": {"const": kind}, "level": control(0, 1), "touch_curve": n(0.125, 8)}
        required = ["kind", "level"]
        if kind != "impulse":
            props.update(seconds=control(0.0001, 0.1), cutoff_hz=control(20, 20000))
            required.append("seconds")
        if kind == "sample":
            props["sample"] = ID
            required.append("sample")
        excitation.append(obj(props, required))
    pluck = obj(
        {
            "kind": {"const": "pluck"},
            "tuning_ratio": control(0.0625, 16),
            "decay_seconds": control(0.05, 32),
            "damping": control(0, 0.95),
            "gain": control(0, 1),
        },
        ["kind", "decay_seconds", "damping"],
    )
    physical = copy.deepcopy(result["instrument-v10"]["oneOf"][-1])
    physical["required"] = ["id", "envelope", "excitation", "resonator"]
    for key in ("operators", "routing"):
        physical["properties"].pop(key)
    physical["properties"].update(
        excitation={"oneOf": excitation}, resonator={"oneOf": [modal(), pluck]}
    )
    bodies = copy.deepcopy(result["instrument-v10"]["oneOf"]) + [physical]
    for body in bodies:
        body["properties"]["body_processors"] = {
            "type": "array",
            "minItems": 1,
            "maxItems": 2,
            "items": modal(processor=True),
        }
        body["properties"]["quality"] = obj({"oversample": {"type": "integer", "enum": [1, 2, 4]}})
    project = copy.deepcopy(result["project-v10"])
    project["properties"]["schema_version"]["const"] = 11
    result.update(
        {
            "project-v11": project,
            "arrangement-v11": copy.deepcopy(result["arrangement-v10"]),
            "instrument-v11": {"oneOf": bodies},
        }
    )


def validate_modes(body):
    if not 0 < sum(mode["level"] for mode in body["modes"]) <= 1 + 1e-12:
        raise BalagError("Modal weights must have a positive sum no greater than one.")


def validate_instrument(data, label, *, _used_parameters=()):
    from .schemas import validate
    from .expression9 import validate_instrument as expressive
    from .operators10 import validate_instrument as operators
    from .instrument_controls import validate_controls, finish_controls

    validate(data, "instrument-v11", label)
    if type(data.get("quality", {}).get("oversample", 1)) is not int:
        raise BalagError("Instrument oversample must be the integer1,2or4.")
    ids = set()
    for processor in data.get("body_processors", []):
        if processor["id"] in ids:
            raise BalagError("Body processor IDs must be unique.")
        ids.add(processor["id"])
        validate_modes(processor)
    base = copy.deepcopy(data)
    base.pop("body_processors", None)
    if "excitation" not in data:
        if "operators" in data:
            return operators(base, label, _used_parameters=_used_parameters)
        base.pop("quality", None)
        return expressive(base, label, _used_parameters=_used_parameters)

    def validate_body(body, label, used):
        used, reference = validate_controls(body, label, used)
        excitation, model = body["excitation"], body["resonator"]
        reference(excitation["level"], "dimensionless", 0, 1, "excitation level")
        if excitation["kind"] != "impulse":
            reference(excitation["seconds"], "seconds", 0.0001, 0.1, "excitation duration")
            reference(excitation.get("cutoff_hz", 10000), "hz", 20, 20000, "excitation cutoff")
        reference(model.get("tuning_ratio", 1), "dimensionless", 0.0625, 16, "body tuning")
        reference(model.get("gain", 0.5), "dimensionless", 0, 1, "body gain")
        if model["kind"] == "modal":
            validate_modes(model)
            reference(model.get("decay_scale", 1), "dimensionless", 0.125, 8, "mode decay scale")
        else:
            reference(model["decay_seconds"], "seconds", 0.05, 32, "string decay")
            reference(model["damping"], "dimensionless", 0, 0.95, "string damping")
        finish_controls(body, used)

    expressive(
        base,
        label,
        schema_name="instrument-v11",
        base_validator=validate_body,
        _used_parameters=_used_parameters,
    )


def onset_parameters(patch):
    value = patch.get("excitation", {}).get("seconds")
    return {value.removeprefix("$param:")} if isinstance(value, str) else set()


def specs(patch):
    model = patch.get("resonator")
    return {
        "contract": CONTRACT,
        "excitation": copy.deepcopy(patch.get("excitation")),
        "resonator": copy.deepcopy(model),
        "body_processors": copy.deepcopy(patch.get("body_processors", [])),
        "quality": {"oversample": patch.get("quality", {}).get("oversample", 1)},
        "mode_decay": "seconds to60dB for isolated ideal mode; global envelope/finite project still owns lifetime",
        "mode_guard": "frequencies above0.45processing sample rate muted; internal frequency clamped for stability",
        "pluck_guard": "delay tuning bounded20Hz–0.25processing sample rate; actual damping-dependent pitch requires measurement",
        "sample_policy": "immutable promoted mono samples only; references excluded before cache/job use",
        "processor_controls": "literal modal banks, applied in source order before overall amplitude",
        "excitation_controls": "burst duration captured at onset; level/cutoff/tuning/damping may vary live",
    }
