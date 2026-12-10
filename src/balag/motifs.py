"""Bounded exact-time motif transformations; authoring only, no audio imports.

Time is quarter notes as [numerator, denominator]. Pitches are source note names
or x for an unpitched strike. Inversion is chromatic about a declared MIDI axis;
it is not scale-aware reharmonization. Results preserve explicit note/voice IDs,
except repetition which adds a deterministic copy suffix and reports lineage.
"""

from dataclasses import dataclass, replace
from fractions import Fraction
import math
import re

from .errors import BalagError
from .notation import midi

MAX_NOTES = 4096
MAX_QUARTERS = 4096
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}\Z")


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise BalagError(
            "Motif IDs need 1..48 letters/digits/underscore/hyphen, starting with a letter."
        )
    return value


def rational(value):
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(type(n) is not int for n in value)
        or abs(value[0]) > 2**31
        or not 1 <= value[1] <= 65536
    ):
        raise BalagError(
            "Exact quarter notes require [numerator, positive denominator] within bounds."
        )
    return Fraction(*value)


def _pitch(value):
    if value == "x":
        return None
    if not isinstance(value, str):
        raise BalagError("Motif pitch needs a note name such as D4, or x.")
    return midi(value)


def _name(value):
    if value is None:
        return "x"
    return ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")[value % 12] + str(
        value // 12 - 1
    )


def _pair(value):
    return [value.numerator, value.denominator]


@dataclass(frozen=True)
class Note:
    id: str
    voice: str
    pitch: int | None
    onset: Fraction
    duration: Fraction
    touch: float


@dataclass(frozen=True)
class Motif:
    id: str
    length: Fraction
    notes: tuple[Note, ...]


def _validate(motif):
    _id(motif.id)
    if not 0 < motif.length <= MAX_QUARTERS or not 1 <= len(motif.notes) <= MAX_NOTES:
        raise BalagError("Motifs require positive length up to4096quarters and1..4096notes.")
    seen = set()
    voices = {}
    for note in motif.notes:
        _id(note.id)
        _id(note.voice)
        if note.id in seen:
            raise BalagError("Motif note IDs must be unique.")
        seen.add(note.id)
        if note.pitch is not None and not 0 <= note.pitch <= 127:
            raise BalagError(
                "Transformation leaves MIDI range0..127; no silent pitch clipping is applied."
            )
        if note.onset < 0 or note.duration <= 0 or note.onset + note.duration > motif.length:
            raise BalagError(
                "A transformed note falls outside its motif or has a nonpositive gate."
            )
        if (
            note.onset.denominator > 65536
            or note.duration.denominator > 65536
            or motif.length.denominator > 65536
        ):
            raise BalagError("Exact transformed subdivisions exceed denominator65536.")
        voices.setdefault(note.voice, []).append(note)
    for notes in voices.values():
        ordered = sorted(notes, key=lambda n: (n.onset, n.id))
        if any(a.onset + a.duration > b.onset for a, b in zip(ordered, ordered[1:])):
            raise BalagError("One motif voice overlaps itself; name independent voices explicitly.")
    return motif


def read_motif(value):
    if not isinstance(value, dict) or set(value) != {"schema_version", "id", "length_q", "notes"}:
        raise BalagError("Motif v1 requires only schema_version,id,length_q,notes.")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise BalagError("Unsupported motif schema_version; use1.")
    rows = value["notes"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_NOTES:
        raise BalagError("Motif notes require a bounded nonempty array.")
    notes = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) - {"id", "voice", "pitch", "onset_q", "duration_q", "touch"}
            or not {"id", "voice", "pitch", "onset_q", "duration_q"} <= set(row)
        ):
            raise BalagError(
                "Each motif note needs id,voice,pitch,onset_q,duration_q and optional touch."
            )
        touch = row.get("touch", 1)
        if type(touch) not in (int, float) or not math.isfinite(touch) or not 0 <= touch <= 1:
            raise BalagError("Motif touch must be finite in0..1.")
        notes.append(
            Note(
                _id(row["id"]),
                _id(row["voice"]),
                _pitch(row["pitch"]),
                rational(row["onset_q"]),
                rational(row["duration_q"]),
                float(touch),
            )
        )
    return _validate(Motif(_id(value["id"]), rational(value["length_q"]), tuple(notes)))


def describe(motif):
    return {
        "schema_version": 1,
        "id": motif.id,
        "length_q": _pair(motif.length),
        "notes": [
            {
                "id": n.id,
                "voice": n.voice,
                "pitch": _name(n.pitch),
                "onset_q": _pair(n.onset),
                "duration_q": _pair(n.duration),
                "touch": n.touch,
            }
            for n in motif.notes
        ],
    }


def transform(value, operations):
    """Apply declared operations in order and return result plus exact identity lineage.

    displace moves notes AND motif end, retaining leading silence; negative shifts
    must not discard notes. retrograde reflects full note spans inside motif length.
    Unpitched strikes keep their pitch through inversion/transposition.
    """
    motif = read_motif(value)
    if not isinstance(operations, list) or len(operations) > 64:
        raise BalagError("Use at most64 explicit motif operations.")
    lineage = {n.id: n.id for n in motif.notes}
    for op in operations:
        allowed = {
            "transpose": "semitones",
            "invert": "axis",
            "scale_time": "factor_q",
            "displace": "offset_q",
            "repeat": "count",
            "retrograde": None,
            "substitute": "pitches",
            "ornament": "note",
        }
        if (
            not isinstance(op, dict)
            or not isinstance(op.get("op"), str)
            or op.get("op") not in allowed
        ):
            raise BalagError("Unknown motif operation.")
        kind = op["op"]
        key = allowed[kind]
        expected = (
            {"op", "note", "ids", "pitches", "durations_q"}
            if kind == "ornament"
            else ({"op", key} if key else {"op"})
        )
        if set(op) != expected:
            raise BalagError("Unknown or missing motif operation fields.")
        notes = motif.notes
        if kind in ("transpose", "invert", "repeat"):
            number = op[key]
            if type(number) is not int:
                raise BalagError("Semitones, inversion axis and repetition count require integers.")
        if kind == "transpose":
            if not -127 <= number <= 127:
                raise BalagError("Transposition requires -127..127semitones.")
            notes = tuple(
                replace(n, pitch=n.pitch + number if n.pitch is not None else None) for n in notes
            )
        elif kind == "invert":
            if not 0 <= number <= 127:
                raise BalagError("Inversion axis requires MIDI0..127.")
            notes = tuple(
                replace(n, pitch=2 * number - n.pitch if n.pitch is not None else None)
                for n in notes
            )
        elif kind == "scale_time":
            scale = rational(op[key])
            if scale <= 0:
                raise BalagError("Time scale must be positive.")
            notes = tuple(
                replace(n, onset=n.onset * scale, duration=n.duration * scale) for n in notes
            )
            motif = replace(motif, length=motif.length * scale)
        elif kind == "displace":
            shift = rational(op[key])
            notes = tuple(replace(n, onset=n.onset + shift) for n in notes)
            motif = replace(motif, length=motif.length + shift)
        elif kind == "retrograde":
            notes = tuple(replace(n, onset=motif.length - n.onset - n.duration) for n in notes)
        elif kind == "substitute":
            pitches = op[key]
            if not isinstance(pitches, dict) or not pitches or set(pitches) - lineage.keys():
                raise BalagError("Substitution requires existing explicit note IDs and pitches.")
            notes = tuple(
                replace(n, pitch=_pitch(pitches[n.id])) if n.id in pitches else n for n in notes
            )
        elif kind == "ornament":
            selected = next((n for n in notes if n.id == op["note"]), None)
            ids, pitches, durations = op["ids"], op["pitches"], op["durations_q"]
            if (
                selected is None
                or not isinstance(ids, list)
                or not isinstance(pitches, list)
                or not isinstance(durations, list)
                or not 1 <= len(ids) <= 64
                or len(ids) != len(pitches)
                or len(ids) != len(durations)
                or len(notes) - 1 + len(ids) > MAX_NOTES
            ):
                raise BalagError(
                    "Ornaments require an existing note and1..64equal-length ID/pitch/gate arrays."
                )
            gates = [rational(d) for d in durations]
            if any(d <= 0 for d in gates) or sum(gates) != selected.duration:
                raise BalagError(
                    "Ornament gates must be positive and exactly fill the replaced note."
                )
            origin = lineage[selected.id]
            lineage = {k: v for k, v in lineage.items() if k != selected.id}
            expanded = []
            onset = selected.onset
            for identifier, pitch, gate in zip(ids, pitches, gates):
                _id(identifier)
                if identifier in lineage:
                    raise BalagError("Ornament IDs collide with retained notes or each other.")
                expanded.append(
                    replace(
                        selected, id=identifier, pitch=_pitch(pitch), onset=onset, duration=gate
                    )
                )
                lineage[identifier] = origin
                onset += gate
            notes = tuple(n for n in notes if n.id != selected.id) + tuple(expanded)
        elif kind == "repeat":
            if not 1 <= number <= 64 or len(notes) * number > MAX_NOTES:
                raise BalagError("Repetition requires1..64copies within the4096note budget.")
            copies = []
            origins = {}
            for index in range(number):
                for n in notes:
                    identifier = n.id if index == 0 else n.id + "_r" + str(index + 1)
                    if identifier in origins:
                        raise BalagError(
                            "Repetition collides with an existing note ID; rename source notes."
                        )
                    copies.append(replace(n, id=identifier, onset=n.onset + index * motif.length))
                    origins[identifier] = lineage[n.id]
            notes = tuple(copies)
            lineage = origins
            motif = replace(motif, length=motif.length * number)
        motif = _validate(replace(motif, notes=notes))
    return {
        "motif": describe(motif),
        "lineage": lineage,
        "scope": "Exact source transformation, not a claim of harmonic quality or heard preference.",
    }
