"""Exact performed-note planning for opt-in ordinary source15.

A plan has independent written/performed gates and explicit held-voice attacks.
Timing jitter is deterministic at1/65536quarter resolution; touch at1e-6.
Pitch glides interpolate semitones linearly between resolved wall-time landmarks.
This engine-neutral module does not render or mutate source.
"""

from dataclasses import asdict, dataclass, replace
from fractions import Fraction as F

from .authoring import _plain
from .errors import BalagError
from .motifs import rational, _id, _pitch, _pair
from .musical_time import MusicalTime
from .notation import parse
from .project import digest, interpolate
from .schemas import DRAFT, _object, _number
from .music_schema import ID, TRACK, Q, PITCH

TICKS = 65536
MAX_NOTES = 16384
MAX_SEGMENTS = 512


def schema():
    note = _object(
        {
            "id": ID,
            "pitch": PITCH,
            "at_q": Q,
            "duration_q": Q,
            "touch": _number(0, 1),
            "gain_db": _number(-60, 12),
            "timing_offset_q": Q,
            "gate_scale_q": Q,
        },
        ("id", "pitch", "at_q", "duration_q"),
    )
    point = _object({"at_q": Q, "offset_q": Q}, ("at_q", "offset_q"))
    human = _object(
        {
            "timing_q": Q,
            "touch": _number(0, 0.25),
            "correlation_q": Q,
            "seed": _number(0, 2**31 - 1, integer=True),
        }
    )
    phrase = _object(
        {
            "id": ID,
            "at_q": Q,
            "length_q": Q,
            "connection": {"enum": ["retrigger", "held"]},
            "warp": {"type": "array", "minItems": 2, "maxItems": 64, "items": point},
            "gate_scale_q": Q,
            "glide_q": Q,
            "humanize": human,
            "touch_curve": {"type": "array", "minItems": 2, "maxItems": 64,
                "items": _object({"at_q": Q, "multiplier": _number(0, 2)},
                                 ("at_q", "multiplier"))},
        },
        ("id", "at_q", "length_q"),
    )
    track = _object(
        {
            "id": TRACK,
            "notes": {"type": "array", "maxItems": MAX_NOTES, "items": note},
            "phrases": {"type": "array", "maxItems": 256, "items": phrase},
        },
        ("id",),
    )
    return {
        "$schema": DRAFT,
        **_object(
            {
                "schema_version": {"type": "integer", "const": 1},
                "tempo_map": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 256,
                    "items": _object({"at_q": Q, "bpm": _number(30, 300)}, ("at_q", "bpm")),
                },
                "tracks": {"type": "array", "minItems": 1, "maxItems": 32, "items": track},
            },
            ("schema_version", "tracks"),
        ),
    }


@dataclass(frozen=True)
class PerformedNote:
    id: str
    track: str
    instrument: str
    phrase: str | None
    score_at: F
    score_gate: F
    at: F
    gate: F
    onset_seconds: float
    end_seconds: float
    frequency: float
    midi: int | None
    amplitude: float
    pan: float
    touch: float
    seed: int
    parameters: dict
    connection: str
    glide: F
    touch_clipped: bool
    attack_expected: bool = True


@dataclass(frozen=True)
class PitchSegment:
    seconds: float
    target_midi: float


@dataclass(frozen=True)
class VoiceUpdate:
    seconds: float
    amplitude: float
    touch: float
    parameters: dict


@dataclass(frozen=True)
class VoiceAttack:
    id: str
    track: str
    instrument: str
    note_ids: tuple[str, ...]
    onset_seconds: float
    end_seconds: float
    frequency: float
    midi: int | None
    amplitude: float
    pan: float
    touch: float
    seed: int
    parameters: dict
    pitch_segments: tuple[PitchSegment, ...]
    updates: tuple[VoiceUpdate, ...]


@dataclass(frozen=True)
class TrackPerformance:
    track_id: str
    source_id: str
    document_id: str
    duration_seconds: float
    notes: tuple[PerformedNote, ...]
    attacks: tuple[VoiceAttack, ...]
    musical_time: MusicalTime

    @property
    def identity(self):
        return digest(_plain_values(asdict(self)))

    @property
    def execution_identity(self):
        # Whole-project/document labels are not audible inputs to this raw track.
        return digest(_plain_values({k: v for k, v in asdict(self).items()
                                     if k not in ('source_id', 'document_id')}))

    def describe(self):
        return {
            "version": "track-performance-plan-v1",
            "plan_id": self.identity,
            **_plain_values(asdict(self)),
            "scope": "Exact source/performed timing and voice-attack plan; no audio or hearing claim.",
        }


def _plain_values(value):
    if isinstance(value, F):
        return _pair(value)
    if isinstance(value, dict):
        return {k: _plain_values(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_values(v) for v in value]
    return value


def _notes(project, track, declared):
    if declared is not None:
        result = []
        for note in declared:
            _id(note["id"])
            at = rational(note["at_q"])
            gate = rational(note["duration_q"])
            result.append(
                {
                    **note,
                    "at": at,
                    "gate": gate,
                    "pitch_number": _pitch(note["pitch"]),
                    "ref": f"track:{track['id']}/note:{note['id']}",
                }
            )
        return result
    result = []
    beats = project.config["beats_per_bar"]
    for region in track["regions"]:
        for bar in range(region["bars"][0], region["bars"][1] + 1):
            for index, hit in enumerate(parse(project.patterns[region["pattern"]])):
                if len(result) >= MAX_NOTES:
                    raise BalagError("Legacy region expansion exceeds16384performed notes.")
                result.append(
                    {
                        "id": (f"track:{track['id']}/bar:{bar}/hit:{index}"
                               if project.config['schema_version'] >= 15 else f"r{bar}h{index}"),
                        "at": (bar - 1) * beats + hit.offset * beats,
                        "gate": hit.length * beats,
                        "pitch_number": _pitch(hit.token),
                        "pattern": region['pattern'],
                        "pitch": hit.token,
                        "touch": getattr(hit, "touch", region.get("touch", track.get("touch", 1))),
                        "gain_db": region.get("gain_db", 0),
                        "ref": f"track:{track['id']}/bar:{bar}/hit:{index}",
                    }
                )
    if project.config['schema_version'] >= 15 and track.get('notes'):
        literal = _notes(project, track, track['notes'])
        if len(result) + len(literal) > MAX_NOTES:
            raise BalagError('Region and literal material exceeds16384performed notes.')
        result.extend(literal)
    return result


def _phrases(declared, length):
    result = []
    seen = set()
    for raw in declared:
        _id(raw["id"])
        if raw["id"] in seen:
            raise BalagError("Phrase IDs must be unique per voice.")
        seen.add(raw["id"])
        at = rational(raw["at_q"])
        span = rational(raw["length_q"])
        if at < 0 or span <= 0 or at + span > length:
            raise BalagError("Phrase bounds must lie inside the score.")
        scale = rational(raw.get("gate_scale_q", [1, 1]))
        glide = rational(raw.get("glide_q", [0, 1]))
        if not 0 < scale <= 4 or not 0 <= glide <= 4:
            raise BalagError("Gate scale requires0..4positive and glide0..4quarters.")
        connection = raw.get("connection", "retrigger")
        if connection == "held" and scale != 1:
            raise BalagError(
                "Held phrases retain one gate; gate scaling would contradict continuous connection."
            )
        if connection != "held" and glide:
            raise BalagError("Glide requires an explicitly held phrase.")
        warp = []
        previous = None
        for point in raw.get("warp", []):
            x = rational(point["at_q"])
            offset = rational(point["offset_q"])
            if not 0 <= x <= span or (
                previous is not None
                and (x <= previous[0] or x + offset <= previous[0] + previous[1])
            ):
                raise BalagError(
                    "Phrase warps must be strictly monotone in both score and performed time."
                )
            previous = (x, offset)
            warp.append(previous)
        if warp and (warp[0] != (0, 0) or warp[-1] != (span, 0)):
            raise BalagError("Phrase warp endpoints must start/end with zero offset.")
        touch_points = []
        for point in raw.get("touch_curve", []):
            x = rational(point['at_q'])
            if not 0 <= x <= span or touch_points and x <= touch_points[-1][0]:
                raise BalagError('Phrase touch-curve coordinates must increase within the phrase.')
            touch_points.append((x, point['multiplier']))
        if touch_points and (touch_points[0][0] != 0 or touch_points[-1][0] != span):
            raise BalagError('Phrase touch curves require explicit start/end anchors.')
        human = raw.get("humanize", {})
        amplitude = rational(human.get("timing_q", [0, 1]))
        rho = rational(human.get("correlation_q", [0, 1]))
        if not 0 <= amplitude <= F(1, 4) or not 0 <= rho <= 1:
            raise BalagError("Human timing is0..1/4quarter, correlation0..1.")
        ticks = int(amplitude * TICKS)
        if amplitude and not ticks:
            raise BalagError("Nonzero timing variation is below1/65536quarter resolution.")
        result.append(
            {
                **raw,
                "at": at,
                "length": span,
                "scale": scale,
                "glide": glide,
                "connection": connection,
                "warp_points": warp,
                "touch_points": touch_points,
                "timing_ticks": ticks,
                "rho": rho,
                "touch_ticks": round(human.get("touch", 0) * 1000000),
                "human_seed": human.get("seed", 0),
            }
        )
    result.sort(key=lambda p: p["at"])
    if any(a["at"] + a["length"] > b["at"] for a, b in zip(result, result[1:])):
        raise BalagError("Independent phrase ranges may not overlap within one track.")
    return result


def _warp(phrase, beat):
    if phrase is None or not phrase["warp_points"]:
        return beat
    x = beat - phrase["at"]
    points = phrase["warp_points"]
    if x <= 0 or x >= phrase["length"]:
        return beat
    for (left, a), (right, b) in zip(points, points[1:]):
        if left <= x <= right:
            return beat + a + (b - a) * (x - left) / (right - left)
    raise BalagError("Warp position is not covered by its declared endpoints.")


def _touch_multiplier(phrase, beat):
    """Onset-sampled intensity contour in exact written phrase coordinates."""
    points = phrase['touch_points']
    if not points:
        return 1
    position = beat - phrase['at']
    for (left, a), (right, b) in zip(points, points[1:]):
        if left <= position <= right:
            return a + float((position - left) / (right - left)) * (b - a)
    raise BalagError('Note position is outside the phrase touch-curve anchors.')


def _innovation(project, track, phrase, note, kind, limit):
    if not limit:
        return 0
    value = int(
        digest(
            [
                "performed-human-v1",
                project.config["seed"],
                track,
                phrase["id"],
                phrase["human_seed"],
                note,
                kind,
            ]
        )[:16],
        16,
    )
    return value % (2 * limit + 1) - limit


def _correlate(innovation, previous, rho):
    return innovation if previous is None else round(rho * previous + (1 - rho) * innovation)


def compile_performance(project, document):
    """Resolve selected literal notes/all base regions into closed performed plans.

    Every base track is explicit. Omitted notes reuse its ordinary material;
    explicit [] mutes a track in this lower-level planning interface. Source15's
    adapter reads additive literal notes/regions and never supplies that override.
    """
    from jsonschema import Draft202012Validator

    _plain(document, allow_none=True)
    error = next(Draft202012Validator(schema()).iter_errors(document), None)
    if error:
        raise BalagError("Performance plan: " + error.message[:500])
    length = F(project.config["bars"] * project.config["beats_per_bar"])
    timeline = MusicalTime.create(project.config["tempo"], length, document.get("tempo_map"))
    by_id = {t["id"]: t for t in project.tracks}
    declared = {t["id"]: t for t in document["tracks"]}
    if len(declared) != len(document["tracks"]) or set(declared) != set(by_id):
        raise BalagError(
            "Performance planning requires every base track exactly once; use explicit empty notes to mute."
        )
    output = {}
    total = 0
    for track_id, track in by_id.items():
        spec = declared[track_id]
        source = _notes(project, track, spec.get("notes"))
        total += len(source)
        if total > MAX_NOTES:
            raise BalagError("Performance planning exceeds16384notes.")
        source.sort(key=lambda n: (n["at"], n["id"]))
        if len({n["id"] for n in source}) != len(source):
            raise BalagError("Performance notes require unique IDs per voice.")
        phrases = _phrases(spec.get("phrases", []), length)
        states = {}
        notes = []
        for raw in source:
            at, gate = raw["at"], raw["gate"]
            if at < 0 or at >= length or gate <= 0 or at + gate > length:
                raise BalagError("Written note onsets/gates must fit the declared score.")
            phrase = next((p for p in phrases if p["at"] <= at < p["at"] + p["length"]), None)
            offset = rational(raw.get("timing_offset_q", [0, 1]))
            scale = rational(raw.get("gate_scale_q", [1, 1]))
            if not -4 <= offset <= 4 or not 0 < scale <= 4:
                raise BalagError(
                    "Per-note timing offset is-4..4quarters and gate scale positive up to4."
                )
            touch = raw.get("touch", track.get("touch", 1))
            clipped = False
            jitter = 0
            if phrase:
                state = states.setdefault(phrase["id"], {"timing": None, "touch": None})
                for kind, limit in [
                    ("timing", phrase["timing_ticks"]),
                    ("touch", phrase["touch_ticks"]),
                ]:
                    value = _correlate(
                        _innovation(project, track_id, phrase, raw["id"], kind, limit),
                        state[kind],
                        phrase["rho"],
                    )
                    state[kind] = value
                jitter = F(state["timing"], TICKS)
                adjusted = touch * _touch_multiplier(phrase, at) + state["touch"] / 1000000
                touch = max(0, min(1, adjusted))
                clipped = touch != adjusted
            warped = _warp(phrase, at)
            end = _warp(phrase, at + gate)
            performed = warped + offset + jitter
            performed_gate = (end - warped) * scale * (phrase["scale"] if phrase else 1)
            if (
                performed < 0
                or performed >= length
                or performed_gate <= 0
                or performed + performed_gate > 8192
            ):
                raise BalagError(
                    "Performance moves a note outside supported time; no clamping or dropped note is implicit."
                )
            parameters = {
                name: p["default"]
                for name, p in project.instruments[track["instrument"]]
                .get("parameters", {})
                .items()
            }
            parameters.update(track.get("parameters", {}))
            coordinate = float(performed / project.config["beats_per_bar"] + 1)
            for name, lane in track.get("parameter_automation", {}).items():
                parameters[name] = interpolate(lane, coordinate)
            gain = track.get("gain_db", -12) + raw.get("gain_db", 0)
            if track.get("gain_automation"):
                gain += interpolate(track["gain_automation"], coordinate)
            if not -120 <= gain <= 36:
                raise BalagError("Combined performed gain exceeds the supported-120..36dB range.")
            pitch = raw["pitch_number"]
            frequency = (
                track.get("frequency", 110) if pitch is None else 440 * 2 ** ((pitch - 69) / 12)
            )
            connection = phrase["connection"] if phrase else "retrigger"
            if connection == "held" and (pitch is None or scale != 1):
                raise BalagError("Held phrases need pitched notes with unit gate scaling.")
            notes.append(
                PerformedNote(
                    raw["ref"],
                    track_id,
                    track["instrument"],
                    phrase["id"] if phrase else None,
                    at,
                    gate,
                    performed,
                    performed_gate,
                    timeline.seconds_at(performed),
                    timeline.seconds_at(performed + performed_gate),
                    frequency,
                    pitch,
                    10 ** (gain / 20),
                    track.get("pan", 0),
                    round(touch, 6),
                    int(digest([project.config["seed"], raw["ref"]])[:7], 16),
                    parameters,
                    connection,
                    phrase["glide"] if phrase else F(0),
                    clipped,
                )
            )
        # Preserve ordering across whole simultaneous-onset groups, not merely
        # the final row of a chord. Timing cannot silently reorder source attacks.
        from itertools import groupby

        previous_max = None
        for _, group in groupby(notes, key=lambda n: n.score_at):
            simultaneous = list(group)
            if previous_max is not None and min(n.at for n in simultaneous) <= previous_max:
                raise BalagError(
                    "Performed timing reorders notes; reduce jitter/offset or use independent voices."
                )
            previous_max = max(n.at for n in simultaneous)
        attacks = []
        consumed = set()
        for index, note in enumerate(notes):
            if index in consumed:
                continue
            group = [(index, note)]
            if note.connection == "held":
                group = [(i, n) for i, n in enumerate(notes) if n.phrase == note.phrase]
                if len(group) > 256:
                    raise BalagError("Held phrases support at most256pitch landmarks.")
                for (_, a), (_, b) in zip(group, group[1:]):
                    if a.score_at + a.score_gate != b.score_at:
                        raise BalagError(
                            "Held phrases cannot silently fill written gaps or resolve overlapping score notes."
                        )
            segments = []
            updates = []
            current = note.midi
            cursor = note.onset_seconds
            for position, (i, n) in enumerate(group):
                consumed.add(i)
                if position:
                    if n.onset_seconds < cursor:
                        raise BalagError(
                            "Pitch glides overlap; shorten the glide or widen note spacing."
                        )
                    segments.append(PitchSegment(n.onset_seconds - cursor, float(current)))
                    glide_end = n.at + n.glide
                    if glide_end > n.at + n.gate:
                        raise BalagError("Glide cannot exceed its performed note span.")
                    duration = timeline.seconds_at(glide_end) - n.onset_seconds
                    segments.append(PitchSegment(duration, float(n.midi)))
                    current = n.midi
                    cursor = n.onset_seconds + duration
                    updates.append(VoiceUpdate(n.onset_seconds, n.amplitude, n.touch, n.parameters))
                    notes[i] = replace(n, attack_expected=False)
                if position < len(group) - 1:
                    next_note = group[position + 1][1]
                    notes[i] = replace(
                        notes[i], gate=next_note.at - n.at, end_seconds=next_note.onset_seconds
                    )
            if len(segments) > MAX_SEGMENTS:
                raise BalagError("Held pitch contour exceeds512segments.")
            last = group[-1][1]
            attacks.append(
                VoiceAttack(
                    note.id,
                    track_id,
                    note.instrument,
                    tuple(n.id for _, n in group),
                    note.onset_seconds,
                    last.end_seconds,
                    note.frequency,
                    note.midi,
                    note.amplitude,
                    note.pan,
                    note.touch,
                    note.seed,
                    note.parameters,
                    tuple(segments),
                    tuple(updates),
                )
            )
        output[track_id] = TrackPerformance(
            track_id,
            project.identity,
            digest(document),
            timeline.duration,
            tuple(notes),
            tuple(attacks),
            timeline,
        )
    return output


def validate_connections(patch, attacks):
    """Neutral held/captured-input constraints shared by loader and backend."""
    from .automation8 import onset_only_parameters

    from .expression9 import gated
    captured = onset_only_parameters(patch)
    frequency_dependencies = {'$frequency': True}
    pitch_captured = False
    for node in patch.get('nodes', []):
        dependent = any(isinstance(v, str) and frequency_dependencies.get(v, False)
                        for k, v in node.items() if k not in ('id', 'op'))
        frequency_dependencies[node['id']] = dependent
        pitch_captured |= dependent and node['op'] == 'pitch_envelope'

    for attack in attacks:
        if len(attack.pitch_segments) > MAX_SEGMENTS:
            raise BalagError("Pitch contour exceeds its bounded segment count.")
        if len(attack.note_ids) > 1 and not gated(patch):
            raise BalagError("A genuinely held voice requires a note-gated amplitude envelope.")
        if pitch_captured and any(s.target_midi != attack.midi for s in attack.pitch_segments):
            raise BalagError('Held retuning cannot change an onset-captured pitch-envelope graph; retrigger explicitly.')
        for update in attack.updates:
            if any(update.parameters.get(k) != attack.parameters.get(k) for k in captured):
                raise BalagError(
                    "Held voice changes an onset-captured envelope/pitch parameter; retrigger explicitly instead."
                )
