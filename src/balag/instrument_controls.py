"""Shared typed instrument controls; no DSP or numerical imports."""

from .errors import BalagError


def validate_controls(base, label, used):
    from .project import fields, identifier, number

    parameters = base.get("parameters", {})
    if type(base.get("quality", {}).get("oversample", 1)) is not int:
        raise BalagError("Instrument oversample must be the integer1,2or4.")
    used = set(used)
    for name, spec in parameters.items():
        identifier(name, "operator parameter")
        fields(spec, {"min", "max", "default", "unit"}, {"min", "max", "default", "unit"}, name)
        for key in ("min", "max", "default"):
            number(spec[key], name + "." + key, -96000, 96000)
        if not spec["min"] <= spec["default"] <= spec["max"] or (
            spec["unit"] in ("hz", "seconds") and spec["min"] <= 0
        ):
            raise BalagError("Parameter defaults/ranges/positive units are inconsistent.")

    def reference(value, unit, low, high, context):
        if isinstance(value, str):
            name = value.removeprefix("$param:")
            spec = parameters.get(name)
            if (
                not value.startswith("$param:")
                or spec is None
                or spec["unit"] != unit
                or not low <= spec["min"] <= spec["max"] <= high
            ):
                raise BalagError(context + ": parameter reference has wrong unit, range or ID.")
            used.add(name)
            return spec["max"]
        return number(value, context, low, high)

    # The expression layer has resolved any reusable amplitude definition. It
    # passes a harmless literal surrogate for segmented amplitude validation.
    env = base["envelope"]
    for field, unit, low, high in [
        ("attack", "seconds", 0.0001, 5),
        ("decay", "seconds", 0.001, 8),
        ("sustain", "dimensionless", 0, 1),
        ("release", "seconds", 0.001, 16),
    ]:
        if field in env:
            reference(env[field], unit, low, high, "amplitude " + field)
    return used, reference


def finish_controls(base, used):
    from .project import number

    parameters = base.get("parameters", {})
    if parameters.keys() - used:
        raise BalagError(
            "Unused operator parameters: " + ", ".join(sorted(parameters.keys() - used))
        )
    from .automation8 import onset_only_parameters

    captured = onset_only_parameters(base)
    seen, targets = set(), set()
    for route in base.get("modulations", []):
        target = route["target"]
        if (
            route["id"] in seen
            or target in targets
            or target not in parameters
            or target in captured
        ):
            raise BalagError("Legacy sine routes require unique IDs/eligible targets.")
        seen.add(route["id"])
        targets.add(target)
        number(
            route["depth"],
            "legacy modulation depth",
            0,
            parameters[target]["max"] - parameters[target]["min"],
        )
