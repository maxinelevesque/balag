"""Backend-neutral operator instruments, typed controls and explicit PM routing."""

import copy

from .errors import BalagError

CONTRACT = "operator-instrument-v1"
ALGORITHMS = ("chain", "pairs", "parallel", "fork", "branch", "custom")


def add_schemas(result):
    from .schemas import ID, _number as n, _object as obj

    reference = {"type": "string", "pattern": r"^\$param:[a-z][a-z0-9_-]{0,47}$"}

    def control(low, high):
        return {"oneOf": [n(low, high), reference]}

    op = obj(
        {
            "id": ID,
            "envelope": ID,
            "level": control(0, 1),
            "tuning": {
                "oneOf": [
                    obj(
                        {"mode": {"const": "ratio"}, "value": control(0.0625, 32)},
                        ["mode", "value"],
                    ),
                    obj(
                        {"mode": {"const": "fixed"}, "value": control(0.1, 20000)},
                        ["mode", "value"],
                    ),
                ]
            },
            "detune_cents": control(-100, 100),
            "feedback_radians": control(0, 2),
            "touch": obj({"floor": n(0, 1), "curve": n(0.125, 8)}),
            "key_scale": obj(
                {
                    "breakpoint_midi": n(0, 127),
                    "low_db_per_octave": n(-24, 0),
                    "high_db_per_octave": n(-24, 0),
                },
                ["breakpoint_midi"],
            ),
        },
        ["id", "envelope", "level", "tuning"],
    )
    named = obj(
        {
            "algorithm": {"enum": ["chain", "pairs", "fork", "branch"]},
            "index_radians": control(0, 16),
        },
        ["algorithm", "index_radians"],
    )
    parallel = obj({"algorithm": {"const": "parallel"}}, ["algorithm"])
    custom = obj(
        {
            "algorithm": {"const": "custom"},
            "links": {
                "type": "array",
                "maxItems": 30,
                "items": obj(
                    {"source": ID, "target": ID, "index_radians": control(0, 16)},
                    ["source", "target", "index_radians"],
                ),
            },
            "carriers": {
                "type": "array",
                "minItems": 1,
                "maxItems": 6,
                "items": obj({"operator": ID, "gain": n(0.0001, 1)}, ["operator", "gain"]),
            },
        },
        ["algorithm", "links", "carriers"],
    )
    patch = copy.deepcopy(result["instrument-v9"]["oneOf"][0])
    for key in ("nodes", "output"):
        patch["properties"].pop(key)
    patch["required"] = ["id", "envelope", "operators", "routing"]
    patch["properties"].update(
        operators={"type": "array", "minItems": 1, "maxItems": 6, "items": op},
        routing={"oneOf": [named, parallel, custom]},
        quality=obj({"oversample": {"type": "integer", "enum": [1, 2, 4]}}),
    )
    params = patch["properties"]["parameters"]
    params["maxProperties"] = 64
    params["additionalProperties"]["properties"]["unit"]["enum"] += ["radians", "cents"]
    config = copy.deepcopy(result["project-v9"])
    config["properties"]["schema_version"]["const"] = 10
    arrangement = copy.deepcopy(result["arrangement-v9"])
    track = arrangement["properties"]["tracks"]["items"]["properties"]
    for name in ("parameters", "parameter_automation", "continuous_parameters"):
        track[name]["maxProperties"] = 64
    result.update(
        {
            "project-v10": config,
            "arrangement-v10": arrangement,
            "instrument-v10": {"oneOf": [*copy.deepcopy(result["instrument-v9"]["oneOf"]), patch]},
        }
    )


def routing(patch):
    ids = [op["id"] for op in patch["operators"]]
    if len(ids) != len(set(ids)):
        raise BalagError("Operator IDs must be unique.")
    spec = patch["routing"]
    algorithm, count = spec["algorithm"], len(ids)
    if algorithm == "custom":
        links, carriers = copy.deepcopy(spec["links"]), copy.deepcopy(spec["carriers"])
    else:
        if algorithm == "chain":
            if count < 2:
                raise BalagError(
                    "A chain needs at least two operators; use parallel for one carrier."
                )
            pairs, carrier_ids = list(zip(ids, ids[1:])), [ids[-1]]
        elif algorithm == "pairs":
            if count not in (2, 4, 6):
                raise BalagError("Pairs needs two, four or six operators.")
            pairs, carrier_ids = list(zip(ids[::2], ids[1::2])), ids[1::2]
        elif algorithm == "fork":
            if count < 2:
                raise BalagError("Fork needs a modulator and at least one carrier.")
            pairs, carrier_ids = [(ids[0], name) for name in ids[1:]], ids[1:]
        elif algorithm == "branch":
            if count != 6:
                raise BalagError("Branch needs six operators.")
            pairs = [(ids[a], ids[b]) for a, b in ((0, 1), (1, 2), (0, 3), (3, 4), (4, 5))]
            carrier_ids = [ids[2], ids[5]]
        elif algorithm == "parallel":
            pairs, carrier_ids = [], ids
        else:
            raise BalagError("Unknown operator algorithm.")
        links = [
            {"source": a, "target": b, "index_radians": spec["index_radians"]} for a, b in pairs
        ]
        carriers = [{"operator": name, "gain": 1 / len(carrier_ids)} for name in carrier_ids]
    edges, incoming = set(), {name: set() for name in ids}
    for link in links:
        pair = link["source"], link["target"]
        if any(name not in incoming for name in pair) or pair[0] == pair[1] or pair in edges:
            raise BalagError(
                "Operator links must be known unique feedforward pairs; self-feedback is separate."
            )
        edges.add(pair)
        incoming[pair[1]].add(pair[0])
    if (
        any(c["operator"] not in incoming for c in carriers)
        or len({c["operator"] for c in carriers}) != len(carriers)
        or sum(c["gain"] for c in carriers) > 1 + 1e-12
    ):
        raise BalagError("Carrier IDs must be known/unique, with total weight at most one.")
    order = []
    while len(order) < count:
        ready = [name for name in ids if name not in order and incoming[name] <= set(order)]
        if not ready:
            raise BalagError(
                "Operator phase routes must be acyclic; unsupported feedback cycles are refused."
            )
        order.extend(ready)
    # Refuse disconnected dormant operators: editing one must affect an output.
    audible = {c["operator"] for c in carriers}
    for name in reversed(order):
        if name in audible:
            audible.update(incoming[name])
    if audible != set(ids):
        raise BalagError("Every operator must reach a carrier.")
    return {
        "algorithm": algorithm,
        "evaluation_order": order,
        "links": links,
        "carriers": carriers,
        "phase_unit": "radians",
        "carrier_sum": "explicit normalized weights",
        "feedback_model": "previous_raw_output_sample; independent of output envelope/gain",
    }


def validate_instrument(data, label, *, _used_parameters=()):
    from .expression9 import validate_instrument as validate_expression
    from .expression9 import gated

    def validate_body(base, label, used):
        return _validate_body(
            base, label, used, envelopes=data.get("envelopes", {}), amplitude_gated=gated(data)
        )

    validate_expression(
        data,
        label,
        schema_name="instrument-v10",
        base_validator=validate_body,
        _used_parameters=_used_parameters,
    )


def _validate_body(base, label, used, *, envelopes, amplitude_gated):
    from .project import identifier
    from .instrument_controls import validate_controls, finish_controls

    used, reference = validate_controls(base, label, used)
    compiled = routing(base)
    incoming = {link["target"] for link in compiled["links"]}
    for op in base["operators"]:
        identifier(op["id"], "operator ID")
        envelope = envelopes.get(op["envelope"])
        if envelope is None:
            raise BalagError("Operator envelope must name a declared reusable envelope.")
        if envelope["gate"] == "note" and not amplitude_gated:
            raise BalagError("Note-gated operators need a note-gated amplitude envelope.")
        tune = op["tuning"]
        reference(
            tune["value"],
            "hz" if tune["mode"] == "fixed" else "dimensionless",
            0.1 if tune["mode"] == "fixed" else 0.0625,
            20000 if tune["mode"] == "fixed" else 32,
            "operator tuning",
        )
        reference(op["level"], "dimensionless", 0, 1, "operator level")
        reference(op.get("detune_cents", 0), "cents", -100, 100, "operator detune")
        feedback = reference(op.get("feedback_radians", 0), "radians", 0, 2, "operator feedback")
        if feedback and op["id"] in incoming:
            raise BalagError(
                "Previous-sample self-feedback requires an operator without external phase inputs."
            )
    for link in compiled["links"]:
        reference(link["index_radians"], "radians", 0, 16, "phase index")
    finish_controls(base, used)


def specs(patch):
    return {
        "contract": CONTRACT,
        "operators": copy.deepcopy(patch["operators"]),
        "routing": routing(patch),
        "quality": {"oversample": patch.get("quality", {}).get("oversample", 1)},
        "units": {
            "level": "normalized amplitude",
            "tuning_ratio": "dimensionless",
            "fixed_frequency": "hz",
            "detune": "cents",
            "phase_index": "radians",
            "feedback": "radians",
        },
        "operator_time": "independent named v9 envelopes per voice; overall amplitude owns lifetime",
        "touch_key": "per-operator output gain; separate from event gain",
        "feedback_limits": "self only on input-free operators; raw oscillator recurrence, not DX7 hardware",
    }
