"""Bounded explicit voicing alternatives, never an opaque composition decision."""

from .errors import BalagError
from .motifs import _pitch, _name
from .project import digest
from .schemas import _object, _tuple, _number, DRAFT
from .music_schema import ID, PITCH

SEARCH_LIMIT = 50000


def schema():
    voices = {
        "type": "array",
        "minItems": 1,
        "maxItems": 6,
        "items": _object(
            {
                "id": ID,
                "range": _tuple(_number(0, 127, integer=True), _number(0, 127, integer=True)),
            },
            ("id", "range"),
        ),
    }
    pitches = {
        "type": "array",
        "minItems": 1,
        "maxItems": 12,
        "uniqueItems": True,
        "items": _number(0, 11, integer=True),
    }
    return {
        "$schema": DRAFT,
        **_object(
            {
                "schema_version": {"type": "integer", "const": 1},
                "voices": voices,
                "previous": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 6,
                    "propertyNames": ID,
                    "additionalProperties": PITCH,
                },
                "pitch_classes": pitches,
                "required_pitch_classes": pitches,
                "fixed": {
                    "type": "object",
                    "maxProperties": 6,
                    "propertyNames": ID,
                    "additionalProperties": PITCH,
                },
                "min_spacing": _number(0, 36, integer=True),
                "max_spacing": _number(0, 48, integer=True),
                "max_motion": _number(0, 48, integer=True),
                "allow_crossing": {"type": "boolean"},
                "limit": _number(1, 16, integer=True),
            },
            (
                "schema_version",
                "voices",
                "previous",
                "pitch_classes",
                "min_spacing",
                "max_spacing",
                "max_motion",
                "allow_crossing",
            ),
        ),
    }


def alternatives(problem):
    from jsonschema import Draft202012Validator
    from .authoring import _plain

    _plain(problem, allow_none=True)
    error = next(Draft202012Validator(schema()).iter_errors(problem), None)
    if error:
        raise BalagError("Voice-leading input: " + error.message[:400])
    voices = problem["voices"]
    ids = [v["id"] for v in voices]
    fixed = problem.get("fixed", {})
    if len(set(ids)) != len(ids) or set(problem["previous"]) != set(ids) or set(fixed) - set(ids):
        raise BalagError(
            "Voices require unique IDs, exact previous pitches and known fixed voices."
        )
    previous = {k: _pitch(v) for k, v in problem["previous"].items()}
    fixed = {k: _pitch(v) for k, v in fixed.items()}
    if any(v is None for v in (*previous.values(), *fixed.values())):
        raise BalagError("Voicing pitches cannot be unpitched x.")
    pcs = set(problem["pitch_classes"])
    required = set(problem.get("required_pitch_classes", []))
    if required - pcs or problem["min_spacing"] > problem["max_spacing"]:
        raise BalagError("Required pitch classes and spacing bounds are contradictory.")
    candidates = []
    for voice in voices:
        low, high = voice["range"]
        identifier = voice["id"]
        if low > high or high - low > 48:
            raise BalagError("Use ascending voice registers no wider than48semitones.")
        values = [
            n
            for n in range(low, high + 1)
            if n % 12 in pcs
            and abs(n - previous[identifier]) <= problem["max_motion"]
            and (identifier not in fixed or n == fixed[identifier])
        ]
        if len(values) > 16:
            raise BalagError(
                "More than16candidates for a voice; narrow its register, motion or pitch classes explicitly."
            )
        candidates.append(values)
    best = []
    examined = 0
    stopped = False
    limit = problem.get("limit", 8)

    def visit(partial):
        nonlocal examined, stopped
        if examined >= SEARCH_LIMIT:
            stopped = True
            return
        examined += 1
        index = len(partial)
        if index == len(ids):
            if not required <= {n % 12 for n in partial}:
                return
            score = sum(abs(n - previous[k]) for k, n in zip(ids, partial))
            best.append((score, tuple(partial)))
            best.sort()
            del best[limit:]
            return
        for n in candidates[index]:
            if partial:
                spacing = n - partial[-1]
                if not problem["allow_crossing"] and spacing < 0:
                    continue
                if not problem["min_spacing"] <= abs(spacing) <= problem["max_spacing"]:
                    continue
            visit(partial + [n])
            if stopped:
                return

    visit([])
    choices = []
    for score, notes in best:
        choices.append(
            {
                "pitches": {k: _name(n) for k, n in zip(ids, notes)},
                "motion_semitones": {k: n - previous[k] for k, n in zip(ids, notes)},
                "total_motion_semitones": score,
                "common_voices": [k for k, n in zip(ids, notes) if previous[k] == n],
            }
        )
    return {
        "version": "voiceleading-v1",
        "input_id": digest(problem),
        "choices": choices,
        "search_complete": not stopped,
        "states_examined": examined,
        "search_limit": SEARCH_LIMIT,
        "selected": None,
        "unresolved": (
            "Search bound reached; returned choices rank only examined states."
            if stopped
            else "No voicing satisfies these explicit constraints."
            if not choices
            else None
        ),
        "ranking": "Minimum total chromatic voice motion, then lexicographic MIDI pitches in declared voice order. No inferred chord, preference or automatic selection.",
        "spacing_scope": "Adjacent voices in declared order; crossing allowed only when explicit. No counterpoint/parallel-fifth or perceptual-quality judgment.",
    }
