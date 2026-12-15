"""The portable envelope around versioned balag descriptors and score rows."""

from .schemas import ID, _number, _object, _tuple

VERSION = "1.0.0"
FAMILIES = {
    "mechanical": "mechanical",
    "multisample": "multisample",
    "granular": "granular",
    "sample": "sample",
    "operators": "operator",
    "excitation": "resonant",
    "spectrum": "spectral",
}


def bundle_schema():
    from .context import annotation_schema

    def array(item, maximum, minimum=0):
        return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}

    def record(**properties):
        return _object(properties, properties)

    def extensible(**properties):
        # Preserve all inherited score and source-version-specific fields.
        return {**record(**properties), "additionalProperties": True}

    def mapping(item):
        return {"type": "object", "propertyNames": ID, "additionalProperties": item}

    safe = 2**53 - 1

    def integer(a, b):
        return _number(a, b, integer=True)

    number = {"type": "number"}
    text = {"type": "string", "minLength": 1}
    sha = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
    q = _tuple(integer(-safe, safe), integer(1, safe))
    duration = _tuple(integer(1, safe), integer(1, safe))
    knot = record(
        at_q=q, seconds_per_quarter=_number(0.2, 2), seconds={"type": "number", "minimum": 0}
    )
    project = record(
        title={"type": "string"},
        tempo=_number(30, 300),
        bars=integer(1, 256),
        beats_per_bar=integer(1, 12),
        seed=integer(0, 2**31 - 1),
        sample_rate=integer(8000, 96000),
        master_gain_db=_number(-60, 12),
    )
    project["properties"]["master_gain_automation"] = array(
        _tuple(_number(1, 257), _number(-60, 12)), 64, 1
    )
    patch = extensible(
        id=ID, family={"enum": ["graph", *FAMILIES.values()]}, envelope={"type": "object"}
    )
    patch["properties"].update(
        modulators=mapping({"type": "object"}), parameters=mapping({"type": "object"})
    )
    for field, family in {"nodes": "graph", **FAMILIES}.items():
        patch.setdefault("allOf", []).append(
            {
                "if": {"properties": {"family": {"const": family}}},
                "then": {
                    "required": [field],
                    "properties": {
                        field: ID
                        if field == "sample"
                        else {"type": "array"}
                        if field in ("operators", "nodes")
                        else {"type": "object"}
                    },
                },
            }
        )
    track = extensible(id=ID, instrument=ID, gain_db=number, pan=_number(-1, 1))
    attack = extensible(
        id=text,
        note_ids=array(text, 100000, 1),
        onset_seconds=number,
        end_seconds=number,
        frequency=number,
        amplitude=number,
        updates={"type": "array"},
        pitch_segments={"type": "array"},
    )
    track["properties"]["voices"] = array(extensible(attack=attack), 100000)
    event = extensible(
        id=text,
        track=ID,
        instrument=ID,
        at_q=q,
        duration_q=duration,
        timing_offset_q=q,
        gate=duration,
        frequency_hz=number,
        touch=_number(0, 1),
        bar=integer(1, 256),
        beat=number,
        duration_beats=number,
        frequency=number,
        amplitude=number,
        pan=_number(-1, 1),
        seed=integer(0, 2**31 - 1),
    )
    event["properties"].update(
        score_at_q=q,
        performed_at_q=q,
        score_gate_q=duration,
        performed_gate_q=duration,
        glide_q=q,
        parameters=mapping(number),
        attack_expected={"type": "boolean"},
    )
    asset = {
        "oneOf": [
            record(status={"const": "unbound"}),
            record(
                status={"const": "bound"},
                sha256=sha,
                url={"type": "string", "pattern": "^assets/[0-9a-f]{64}$"},
            ),
        ]
    }
    return record(
        format={"const": "balag-web-bundle"},
        bundle_version={"const": VERSION},
        schema_version=integer(1, 23),
        content_hash=sha,
        project=project,
        time=record(
            interpolation={"const": "linear_seconds_per_quarter"},
            bar_start_q=array(q, 257, 2),
            knots=array(knot, 256, 2),
        ),
        instruments=mapping(patch),
        tracks=array(track, 32, 1),
        buses=array(extensible(id=ID), 8),
        master_effects=array(extensible(op=text), 8),
        events=array(event, 100000),
        sections=annotation_schema()["properties"]["sections"],
        assets=mapping(asset),
    )
