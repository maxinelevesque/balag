"""Versioned musical authoring contracts, separate from renderer source versions."""

from .schemas import DRAFT, _object, _tuple, _number

ID = {
    "type": "string",
    "pattern": "^[A-Za-z][A-Za-z0-9_-]{0,47}$",
    "maxLength": 48,
    "not": {"pattern": "[^A-Za-z0-9_-]"},
}
TRACK = {
    "type": "string",
    "pattern": "^[a-z][a-z0-9_-]{0,47}$",
    "maxLength": 48,
    "not": {"pattern": "[^a-z0-9_-]"},
}
Q = _tuple(_number(-(2**31), 2**31, integer=True), _number(1, 65536, integer=True))
PITCH = {"type": "string", "pattern": "^(x|[A-Ga-g][#b]?-?[0-9])$"}


def operation_schema():
    simple = {
        "transpose": ("semitones", _number(-127, 127, integer=True)),
        "invert": ("axis", _number(0, 127, integer=True)),
        "scale_time": ("factor_q", Q),
        "displace": ("offset_q", Q),
        "repeat": ("count", _number(1, 64, integer=True)),
        "substitute": (
            "pitches",
            {
                "type": "object",
                "minProperties": 1,
                "maxProperties": 4096,
                "propertyNames": ID,
                "additionalProperties": PITCH,
            },
        ),
    }
    choices = [
        _object({"op": {"const": name}, key: value}, ("op", key))
        for name, (key, value) in simple.items()
    ]
    choices.append(_object({"op": {"const": "retrograde"}}, ("op",)))
    choices.append(
        _object(
            {
                "op": {"const": "ornament"},
                "note": ID,
                "ids": {"type": "array", "minItems": 1, "maxItems": 64, "items": ID},
                "pitches": {"type": "array", "minItems": 1, "maxItems": 64, "items": PITCH},
                "durations_q": {"type": "array", "minItems": 1, "maxItems": 64, "items": Q},
            },
            ("op", "note", "ids", "pitches", "durations_q"),
        )
    )
    return {"oneOf": choices}


def motif_schema():
    note = _object(
        {
            "id": ID,
            "voice": ID,
            "pitch": PITCH,
            "onset_q": Q,
            "duration_q": Q,
            "touch": _number(0, 1),
        },
        ("id", "voice", "pitch", "onset_q", "duration_q"),
    )
    return {
        "$schema": DRAFT,
        **_object(
            {
                "schema_version": {"type": "integer", "const": 1},
                "id": ID,
                "length_q": Q,
                "notes": {"type": "array", "minItems": 1, "maxItems": 4096, "items": note},
            },
            ("schema_version", "id", "length_q", "notes"),
        ),
    }


def selection_schema():
    return _object(
        {
            "bars": _tuple(_number(1, 256, integer=True), _number(1, 256, integer=True)),
            "tracks": {
                "type": "array",
                "minItems": 1,
                "maxItems": 32,
                "uniqueItems": True,
                "items": TRACK,
            },
        },
        ("bars",),
    )


def music_schema():
    placement = _object(
        {
            "id": ID,
            "motif": ID,
            "at_q": Q,
            "voices": {
                "type": "object",
                "minProperties": 1,
                "maxProperties": 32,
                "propertyNames": ID,
                "additionalProperties": TRACK,
            },
            "operations": {"type": "array", "maxItems": 64, "items": operation_schema()},
            "field": ID,
        },
        ("id", "motif", "at_q", "voices"),
    )
    return {
        "$schema": DRAFT,
        **_object(
            {
                "schema_version": {"type": "integer", "const": 1},
                "id": ID,
                "config": _object(
                    {
                        "title": {"type": "string", "maxLength": 1024},
                        "bars": _number(1, 256, integer=True),
                        "tempo": _number(30, 300),
                        "seed": _number(0, 2**31 - 1, integer=True),
                    }
                ),
                "mode": {"enum": ["replace", "overlay", "patch"]},
                "motifs": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 64,
                    "propertyNames": ID,
                    "additionalProperties": motif_schema(),
                },
                "fields": {
                    "type": "object",
                    "maxProperties": 128,
                    "propertyNames": ID,
                    "additionalProperties": {
                        "type": "object",
                        "minProperties": 1,
                        "maxProperties": 32,
                        "propertyNames": ID,
                        "additionalProperties": PITCH,
                    },
                },
                "placements": {"type": "array", "minItems": 1, "maxItems": 256, "items": placement},
                "replace": {"type": "array", "maxItems": 128, "items": selection_schema()},
                "protect": {"type": "array", "maxItems": 128, "items": selection_schema()},
                "annotations": {"type": "object"},
            },
            ("schema_version", "id", "mode", "motifs", "placements"),
        ),
    }


def validate(value, kind):
    # Reuse the installed schema validator; no numerical/audio imports.
    from jsonschema import Draft202012Validator
    from .errors import BalagError

    spec = {
        "motif": motif_schema,
        "music": music_schema,
        "operations": lambda: {"type": "array", "maxItems": 64, "items": operation_schema()},
    }[kind]()
    error = next(Draft202012Validator(spec).iter_errors(value), None)
    if error:
        path = ".".join(str(x) for x in error.absolute_path) or "root"
        raise BalagError(f"{kind} schema at {path}: {error.message[:500]}")
