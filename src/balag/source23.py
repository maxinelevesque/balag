"""Explicit source23 studio processing with owned material and bounded history."""

from copy import deepcopy

from .errors import BalagError

OPS = frozenset(("colour_preamp", "tape_echo", "spectral_band", "convolve_ir"))
MAX_SECONDS = 600
ENABLED = True


def enabled():
    return ENABLED


def definition(op):
    if op == "colour_preamp":
        from . import studio_preamp23 as model
    elif op == "tape_echo":
        from . import studio_tape23 as model
    elif op == "spectral_band":
        from . import studio_band23 as model
    elif op == "convolve_ir":
        from . import studio_ir23 as model
    else:
        raise BalagError("Unknown studio processor.")
    return model


def effect_schema(op="colour_preamp"):
    model = definition(op)
    BOUNDS, AUTOMATABLE = model.BOUNDS, model.AUTOMATABLE
    from .schemas import ID, _object as obj, _number as n, _tuple

    props = {
        "id": ID,
        "op": {"const": op},
        "oversample": {"enum": list(getattr(model, "QUALITIES", (1, 2, 4))), "type": "integer"},
    }
    if op == "spectral_band":
        props["sidechain_track"] = ID
    if op == "convolve_ir":
        props.update(
            ir_id=ID, ir_rate_policy={"enum": ["strict", "causal_sinc"], "default": "strict"}
        )
    props.update({name: n(a, b, default=d) for name, (a, b, _, d) in BOUNDS.items()})
    props["automation"] = obj(
        {
            name: {
                "type": "array",
                "minItems": 1,
                "maxItems": 64,
                "items": _tuple(n(1, 257), n(BOUNDS[name][0], BOUNDS[name][1])),
            }
            for name in AUTOMATABLE
        }
    )
    return obj(props, ("id", "op", "ir_id") if op == "convolve_ir" else ("id", "op"))


def document(name):
    from .source22 import document as previous

    if name not in ("project-v23", "arrangement-v23", "instrument-v23"):
        raise BalagError("Unknown studio source23 document.")
    value = deepcopy(previous(name.replace("-v23", "-v22")))
    if name == "project-v23":
        value["properties"]["schema_version"]["const"] = 23
        for effects in (
            value["properties"]["master_effects"],
            value["properties"]["buses"]["items"]["properties"]["effects"],
        ):
            effects["items"]["oneOf"].extend(effect_schema(op) for op in sorted(OPS))
    elif name == "arrangement-v23":
        value["properties"]["tracks"]["items"]["properties"]["effects"]["items"]["oneOf"].extend(
            effect_schema(op) for op in sorted(OPS)
        )
    value.update(
        {
            "$id": "urn:balag:schema:" + name.replace("-v23", ":23"),
            "title": "balag " + name.replace("-v23", " v23"),
            "$comment": "Explicit source23 studio processing; source1–22 retain their semantics.",
        }
    )
    return value


def canonical_effect(
    effect, *, sample_rate, bars, bar_seconds, musical_time=None, beats_per_bar=None
):
    if not enabled():
        raise BalagError("Studio source23 is disabled in this runtime.")
    if not isinstance(effect, dict):
        raise BalagError("Studio effect must be an explicit table.")
    model = definition(effect.get("op"))
    BOUNDS, AUTOMATABLE = model.BOUNDS, model.AUTOMATABLE
    value = model.canonical({k: v for k, v in effect.items() if k != "automation"}, sample_rate)
    duration = (
        musical_time.seconds_at(musical_time.length)
        if musical_time is not None
        else bars * bar_seconds
    )
    if not 0 < duration <= MAX_SECONDS:
        raise BalagError("Studio processing bounds complete history to600seconds.")
    lanes = effect.get("automation", {})
    if not isinstance(lanes, dict) or lanes.keys() - AUTOMATABLE:
        raise BalagError("Studio geometry is fixed; unsupported live target.")
    from .automation8 import compile_lane

    if "automation" in effect:
        value["automation"] = {}
        for field, points in lanes.items():
            low, high, unit, _ = BOUNDS[field]
            lane = compile_lane(
                points,
                bars=bars,
                bar_seconds=bar_seconds,
                sample_rate=sample_rate,
                low=low,
                high=high,
                unit=unit,
                musical_time=musical_time,
                beats_per_bar=beats_per_bar,
            )
            value["automation"][field] = [[p["bar"], p["value"]] for p in lane["points"]]
    return value


def resolve_effect(
    effect, *, sample_rate, bars, bar_seconds, musical_time=None, beats_per_bar=None
):
    from .automation8 import compile_lane

    value = canonical_effect(
        effect,
        sample_rate=sample_rate,
        bars=bars,
        bar_seconds=bar_seconds,
        musical_time=musical_time,
        beats_per_bar=beats_per_bar,
    )
    model = definition(value["op"])
    BOUNDS = model.BOUNDS
    item = deepcopy(value)
    item["automation"] = {
        name: compile_lane(
            points,
            bars=bars,
            bar_seconds=bar_seconds,
            sample_rate=sample_rate,
            low=BOUNDS[name][0],
            high=BOUNDS[name][1],
            unit=BOUNDS[name][2],
            musical_time=musical_time,
            beats_per_bar=beats_per_bar,
        )
        for name, points in value.get("automation", {}).items()
    }
    metadata = model.geometry if value["op"] == "tape_echo" else model.coefficients
    item["studio"] = metadata({k: v for k, v in value.items() if k != "automation"}, sample_rate)
    item["studio"].update(
        tail_policy="continue_full_history_then_truncate_at_project_end",
        wet_mix="untouched_output_rate_dry_plus_processed_wet_then_explicit_output_gain",
        resampling="wet_only_soxr_precision28_double_wav_exact_integer_rate_factor_no_normalization",
    )
    if value["op"] == "convolve_ir":
        item["studio"]["resampling"] = (
            "IR_only_explicit_strict_or_causal_kaiser_polyphase_with_density_factor"
        )
    return item


def materialize(project, effect):
    """Bind one IR before cache hashing; keep its path outside the public packet."""
    if effect.get("op") != "convolve_ir":
        return effect, None
    from .ir_assets23 import bind

    descriptor, path = bind(
        project, {k: v for k, v in effect.items() if k not in ("automation", "studio")}
    )
    value = deepcopy(effect)
    value["studio"]["material"] = descriptor
    return value, path


def bind_score(project, value):
    from .ir_assets23 import ir_ids, project_bindings

    if not ir_ids(project):
        return value
    project_bindings(project)

    def walk(node):
        if isinstance(node, dict):
            if node.get("op") == "convolve_ir" and "studio" in node:
                return materialize(project, node)[0]
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(value)


def validate_stage(effect, rate, frames):
    """Validate the resolved processor boundary before importing any DSP stack."""
    if not enabled():
        raise BalagError("Studio processing requires supported source23.")
    if type(rate) is not int or not 8000 <= rate <= 96000:
        raise BalagError("Studio stage rate must be an integer8000..96000.")
    if type(frames) is not int or not 1 <= frames <= MAX_SECONDS * rate:
        raise BalagError("Studio stages need positive frame count within600seconds.")
    if not isinstance(effect, dict):
        raise BalagError("Resolved studio stage must be a table.")
    model = definition(effect.get("op"))
    BOUNDS, AUTOMATABLE = model.BOUNDS, model.AUTOMATABLE
    if set(effect) - {
        "id",
        "op",
        "oversample",
        "automation",
        "studio",
        *({"sidechain_track"} if effect.get("op") == "spectral_band" else set()),
        *({"ir_id", "ir_rate_policy"} if effect.get("op") == "convolve_ir" else set()),
        *BOUNDS,
    }:
        raise BalagError("Unknown resolved studio stage fields.")
    value = model.canonical(
        {k: v for k, v in effect.items() if k not in ("automation", "studio")}, rate
    )
    expected = resolve_effect(value, sample_rate=rate, bars=1, bar_seconds=frames / rate)
    if effect["op"] == "convolve_ir":
        from .ir_assets23 import validate_descriptor

        studio = effect.get("studio")
        if not isinstance(studio, dict):
            raise BalagError("Convolution requires a bound owned IR descriptor.")
        expected["studio"]["material"] = validate_descriptor(studio.get("material"), value, rate)
    if effect.get("studio") != expected["studio"]:
        raise BalagError("Studio coefficient/rate/recipe binding differs from its controls.")
    lanes = effect.get("automation", {})
    if not isinstance(lanes, dict) or lanes.keys() - AUTOMATABLE:
        raise BalagError("Unsupported resolved studio control.")
    for field, lane in lanes.items():
        if (
            not isinstance(lane, dict)
            or not isinstance(lane.get("points"), list)
            or not 1 <= len(lane["points"]) <= 64
        ):
            raise BalagError("Studio controls require1..64resolved points.")
        if (
            lane.get("unit") != BOUNDS[field][2]
            or lane.get("interpolation") != "linear_native_units"
        ):
            raise BalagError("Studio lane unit/interpolation differs from its contract.")
        if (
            set(lane)
            != {
                "points",
                "unit",
                "interpolation",
                "endpoint_policy",
                "time_origin",
                "evaluation",
                "overrides",
            }
            or lane.get("endpoint_policy") != "hold"
            or lane.get("time_origin") != "project_start"
            or lane.get("evaluation") != "continuous"
            or lane.get("overrides") != "static_value"
        ):
            raise BalagError("Studio lane timing/endpoint policy differs from its contract.")
        previous = -1
        from .studio_preamp23 import _number

        for point in lane["points"]:
            if not isinstance(point, dict) or set(point) != {"bar", "frame", "value"}:
                raise BalagError("Unknown resolved studio lane point.")
            frame = point.get("frame")
            if type(frame) is not int or not previous < frame <= frames:
                raise BalagError("Studio lane frames must increase within complete history.")
            _number(point.get("bar"), "studio lane bar", 1, 257)
            _number(point.get("value"), field, *BOUNDS[field][:2])
            previous = frame
    value.update(studio=deepcopy(expected["studio"]), automation=deepcopy(lanes))
    return value
