"""Source-v12 spectral instruments and typed per-voice shaping processors."""

import copy
from .errors import BalagError

CONTRACT = "spectral-instrument-v1"
TABLE_SIZE = 2048
MIP_LIMITS = (64, 32, 16, 8, 4, 2, 1)


def add_schemas(result):
    from .schemas import ID, _number as n, _object as obj

    ref = {"type": "string", "pattern": r"^\$param:[a-z][a-z0-9_-]{0,47}$"}

    def control(low, high):
        return {"oneOf": [n(low, high), ref]}

    partial = obj(
        {"harmonic": n(1, 64, integer=True), "level": n(-1, 1), "phase_cycles": n(0, 1)},
        ["harmonic", "level"],
    )
    recipe = obj(
        {"partials": {"type": "array", "minItems": 1, "maxItems": 64, "items": partial}},
        ["partials"],
    )
    shared = {"tuning_ratio": control(0.0625, 16), "gain": control(0, 1)}
    spectral = {
        "oneOf": [
            obj(
                {
                    "kind": {"const": "wavetable"},
                    "frames": {"type": "array", "minItems": 1, "maxItems": 8, "items": ID},
                    "position": control(0, 1),
                    **shared,
                },
                ["kind", "frames"],
            ),
            obj(
                {
                    "kind": {"const": "additive"},
                    "partials": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 64,
                        "items": obj(
                            {
                                "ratio": n(0.0625, 64),
                                "level": control(-1, 1),
                                "phase_cycles": n(0, 1),
                            },
                            ["ratio", "level"],
                        ),
                    },
                    **shared,
                },
                ["kind", "partials"],
            ),
        ]
    }
    body = copy.deepcopy(result["instrument-v11"]["oneOf"][-1])
    for key in ("excitation", "resonator"):
        body["properties"].pop(key)
    body["required"] = ["id", "envelope", "spectrum"]
    body["properties"].update(
        spectrum=spectral,
        wavetables={
            "type": "object",
            "minProperties": 1,
            "maxProperties": 8,
            "propertyNames": ID,
            "additionalProperties": recipe,
        },
    )
    processors = []
    for kind in ("tanh", "fold", "lowpass", "highpass"):
        props = {"id": ID, "kind": {"const": kind}, "gain": control(0, 1), "wet": control(0, 1)}
        required = ["id", "kind"]
        if kind in ("tanh", "fold"):
            props.update(drive=control(0.25, 32), bias=control(-1, 1), dc_block={"type": "boolean"})
        else:
            props.update(frequency=control(20, 20000), rq=control(0.05, 1))
            required.append("frequency")
        processors.append(obj(props, required))
    bodies = copy.deepcopy(result["instrument-v11"]["oneOf"]) + [body]
    for item in bodies:
        item["properties"]["wave_processors"] = {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "items": {"oneOf": processors},
        }
    project = copy.deepcopy(result["project-v11"])
    project["properties"]["schema_version"]["const"] = 12
    result.update(
        {
            "project-v12": project,
            "arrangement-v12": copy.deepcopy(result["arrangement-v11"]),
            "instrument-v12": {"oneOf": bodies},
        }
    )


def canonical_recipe(recipe):
    return {
        "partials": [
            {
                "harmonic": p["harmonic"],
                "level": float(p["level"]),
                "phase_cycles": float(p.get("phase_cycles", 0)),
            }
            for p in sorted(recipe["partials"], key=lambda p: p["harmonic"])
        ]
    }


def recipe_id(recipe):
    from .project import digest

    return digest(
        {
            "contract": "declarative-periodic-spectrum-v1",
            "table_size": TABLE_SIZE,
            "mip_harmonics": MIP_LIMITS,
            "recipe": canonical_recipe(recipe),
        }
    )


def validate_recipe(recipe):
    from .project import fields, number

    fields(recipe, {"partials"}, {"partials"}, "wavetable recipe")
    partials = recipe["partials"]
    if not isinstance(partials, list) or not 1 <= len(partials) <= 64:
        raise BalagError("A wavetable recipe needs1–64partials.")
    for partial in partials:
        fields(
            partial,
            {"harmonic", "level", "phase_cycles"},
            {"harmonic", "level"},
            "wavetable partial",
        )
        number(partial["harmonic"], "harmonic", 1, 64)
        number(partial["level"], "partial level", -1, 1)
        number(partial.get("phase_cycles", 0), "partial phase", 0, 1)
    ids = [p["harmonic"] for p in partials]
    if any(type(n) is not int for n in ids) or len(set(ids)) != len(ids):
        raise BalagError("Wavetable harmonic numbers must be unique integers.")
    if not 0 < sum(abs(p["level"]) for p in partials) <= 1 + 1e-12:
        raise BalagError("Wavetable absolute partial weights must sum to more than0and at most1.")


def validate_instrument(data, label, *, _used_parameters=()):
    from .schemas import validate
    from .expression9 import validate_instrument as expressive
    from .resonance11 import validate_instrument as resonance
    from .instrument_controls import validate_controls, finish_controls

    validate(data, "instrument-v12", label)
    used, reference = validate_controls(data, label, set(_used_parameters))
    ids = set()
    for processor in data.get("wave_processors", []):
        if processor["id"] in ids:
            raise BalagError("Wave processor IDs must be unique.")
        ids.add(processor["id"])
        reference(processor.get("gain", 1), "dimensionless", 0, 1, "processor gain")
        reference(processor.get("wet", 1), "dimensionless", 0, 1, "processor wet")
        if processor["kind"] in ("tanh", "fold"):
            reference(processor.get("drive", 1), "dimensionless", 0.25, 32, "processor drive")
            reference(processor.get("bias", 0), "dimensionless", -1, 1, "processor bias")
        else:
            reference(processor["frequency"], "hz", 20, 20000, "filter frequency")
            reference(processor.get("rq", 1), "dimensionless", 0.05, 1, "filter reciprocal Q")
    base = copy.deepcopy(data)
    base.pop("wave_processors", None)
    if "spectrum" not in data:
        return resonance(base, label, _used_parameters=used)
    spectrum = data["spectrum"]
    if spectrum["kind"] == "wavetable":
        tables = data.get("wavetables", {})
        if set(spectrum["frames"]) != set(tables) or len(set(spectrum["frames"])) != len(
            spectrum["frames"]
        ):
            raise BalagError("Wavetable frames must reference all declared tables exactly once.")
        for table in tables.values():
            validate_recipe(table)
    elif "wavetables" in data:
        raise BalagError("Additive instruments do not consume wavetable recipes.")

    def validate_body(body, label, expression_used):
        consumed, ref = validate_controls(body, label, set(expression_used) | used)
        spec = body["spectrum"]
        ref(spec.get("tuning_ratio", 1), "dimensionless", 0.0625, 16, "spectral tuning")
        ref(spec.get("gain", 1), "dimensionless", 0, 1, "spectral gain")
        if spec["kind"] == "wavetable":
            ref(spec.get("position", 0), "dimensionless", 0, 1, "table position")
        else:
            maximum = 0
            for partial in spec["partials"]:
                value = partial["level"]
                ref(value, "dimensionless", -1, 1, "partial level")
                parameter = (
                    body.get("parameters", {}).get(value.removeprefix("$param:"))
                    if isinstance(value, str)
                    else None
                )
                maximum += (
                    max(abs(parameter["min"]), abs(parameter["max"])) if parameter else abs(value)
                )
            if not 0 < maximum <= 1 + 1e-12:
                raise BalagError(
                    "Additive worst-case absolute partial weights must sum to more than0and at most1."
                )
        finish_controls(body, consumed)

    expressive(
        base,
        label,
        schema_name="instrument-v12",
        base_validator=validate_body,
        _used_parameters=used,
    )


def specs(patch):
    spectrum = copy.deepcopy(patch.get("spectrum"))
    if spectrum and spectrum["kind"] == "additive":
        spectrum = {
            "kind": "additive",
            "partial_count": len(spectrum["partials"]),
            "ratio_range": [
                min(p["ratio"] for p in spectrum["partials"]),
                max(p["ratio"] for p in spectrum["partials"]),
            ],
            "tuning_ratio": spectrum.get("tuning_ratio", 1),
            "gain": spectrum.get("gain", 1),
        }
    return {
        "contract": CONTRACT,
        "spectrum": spectrum,
        "tables": {
            name: {
                "recipe_id": recipe_id(recipe),
                "partial_count": len(recipe["partials"]),
                "maximum_harmonic": max(p["harmonic"] for p in recipe["partials"]),
                "table_size": TABLE_SIZE,
                "mip_harmonics": list(MIP_LIMITS),
                "provenance": "owned_declarative_spectrum",
            }
            for name, recipe in patch.get("wavetables", {}).items()
        },
        "wave_processors": copy.deepcopy(patch.get("wave_processors", [])),
        "order": [
            "body",
            "literal_modal_processors",
            "wave_processors",
            "overall_amplitude",
            "event_gain_pan",
        ],
        "guard": "conservative phase-coherent mip crossfade; additive rolloff0.4–0.45processing rate; out-of-band fundamental muted",
        "shaping": "drive factors, bias and output gain explicit; optional20Hz DC block; no hidden AGC",
        "quality": {"oversample": patch.get("quality", {}).get("oversample", 1)},
    }
