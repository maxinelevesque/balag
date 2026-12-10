"""Neutral physical-key scheduling for explicit source 22 bank policies.

Keys reserve persistent coordinates for the full performance. Key release and
pedal intent remain distinct; this plan never frees/reset-steals a resonator.
Actual reciprocal shared-body execution and physical diagnostics are separate.
"""
from dataclasses import asdict, dataclass
import math

from .authoring import _plain
from .errors import BalagError
from .motifs import rational
from .performance15 import TrackPerformance, _plain_values
from .schemas import _number, _object, _tuple
from .project import digest


def schema():
    return _object({
        "mode": {"const": "mechanical_keys"},
        "damper": {"type": "array", "maxItems": 256, "items": _object({
            "at_q": _tuple(_number(0, 65536, integer=True), _number(1, 65536, integer=True)),
            "down": {"type": "boolean"}}, ("at_q", "down"))},
        "sympathetic_keys": {"type": "array", "maxItems": 32, "uniqueItems": True,
                             "items": _number(28, 95, integer=True)},
    }, ("mode",))


@dataclass(frozen=True)
class KeyUpdate:
    at_q: tuple
    seconds: float
    key: int
    strike: int
    touch: float
    key_down: bool
    pedal_down: bool
    struck_note_id: str | None


@dataclass(frozen=True)
class KeybedPlan:
    original: TrackPerformance
    policy: dict
    keys: tuple
    updates: tuple[KeyUpdate, ...]

    @property
    def execution_identity(self):
        return digest({"performed": self.original.execution_identity,
                       "policy": self.policy, "keys": self.keys,
                       "updates": [asdict(row) for row in self.updates]})

    def describe(self):
        return {"contract": "mechanical-keybed-plan-v1", "execution_id": self.execution_identity,
                "track_id": self.original.track_id, "source_id": self.original.source_id,
                "policy": self.policy, "keys": list(self.keys),
                "updates": [asdict(row) for row in self.updates],
                "planned_server_nodes": 1 if self.keys else 0,
                "reserved_physical_keys": len(self.keys),
                "strikes": sum(row.struck_note_id is not None for row in self.updates),
                "state_lifetime_seconds": [0, self.original.duration_seconds],
                "scope": "Planned key/strike/pedal intent only; model coordinate counts require its resolved topology. No actual node, mechanical damping, coupled-body or sound claim."}


def compile_keybed(plan, policy):
    from jsonschema import Draft202012Validator
    _plain(policy)
    if (not isinstance(plan, TrackPerformance)
            or next(Draft202012Validator(schema()).iter_errors(policy), None)):
        raise BalagError("Invalid mechanical keybed performance/policy.")
    if not 0 <= len(plan.notes) <= 4096:
        raise BalagError("Mechanical keybed supports0..4096performed notes.")
    events = {}
    seen = set()
    keyset = set()
    attacks = set()

    def event(at):
        return events.setdefault(at, {"on": [], "off": [], "pedal": None})

    for note in plan.notes:
        if (note.id in seen or note.track != plan.track_id or type(note.midi) is not int
                or not 28 <= note.midi <= 95 or note.connection != "retrigger" or note.glide != 0
                or not 0 <= note.at < note.at + note.gate <= plan.musical_time.length
                or not 0 <= note.onset_seconds < note.end_seconds <= plan.duration_seconds
                or abs(note.onset_seconds - plan.musical_time.seconds_at(note.at)) > 1e-10
                or abs(note.end_seconds - plan.musical_time.seconds_at(note.at + note.gate)) > 1e-10
                or not math.isfinite(note.frequency)
                or abs(note.frequency / (440 * 2 ** ((note.midi - 69) / 12)) - 1) > 1e-10
                or type(note.touch) not in (int, float) or not math.isfinite(note.touch)
                or not 0 <= note.touch <= 1):
            raise BalagError("Mechanical keys need distinct static tuned notes without held/glide conflicts.")
        if (note.at, note.midi) in attacks:
            raise BalagError("Simultaneous duplicate strikes of one physical key are ambiguous; combine them explicitly.")
        attacks.add((note.at, note.midi))
        seen.add(note.id)
        keyset.add(note.midi)
        event(note.at)["on"].append(note)
        event(note.at + note.gate)["off"].append(note)
    sympathy = policy.get("sympathetic_keys", [])
    if any(type(key) is not int for key in sympathy):
        raise BalagError("Sympathetic keys require integer MIDI key numbers.")
    if keyset.intersection(sympathy):
        raise BalagError("Explicit sympathetic keys must be unstruck in the complete performance.")
    keyset.update(sympathy)
    if len(keyset) > 32:
        raise BalagError("Physical bank requires at most32keys including sympathetic keys; no silent stealing.")
    keys = tuple(sorted(keyset))
    previous = None
    for point in policy.get("damper", []):
        at = rational(point["at_q"])
        if (not 0 <= at <= plan.musical_time.length or previous is None and at != 0
                or previous is not None and at <= previous):
            raise BalagError("Mechanical damper points start at zero, strictly increase and stay in the piece.")
        event(at)["pedal"] = point["down"]
        previous = at
    # Initial snapshot includes every reserved unstruck key. Empty banks stay
    # empty; an initial pedal point never creates a physical oscillator.
    event(rational([0, 1]))
    state = {key: {"count": 0, "strike": 0, "touch": 0.} for key in keys}
    pedal = False
    updates = []
    for at, value in sorted(events.items()):
        changed = set(keys) if at == 0 else set()
        if value["pedal"] is not None and value["pedal"] != pedal:
            pedal = value["pedal"]
            changed.update(keys)
        for note in value["off"]:
            state[note.midi]["count"] -= 1
            changed.add(note.midi)
        strikes = {}
        for note in sorted(value["on"], key=lambda note: (note.midi, note.id)):
            key = state[note.midi]
            key["count"] += 1
            key["strike"] += 1
            key["touch"] = note.touch
            strikes[note.midi] = note.id
            changed.add(note.midi)
        for key in sorted(changed):
            row = state[key]
            if row["count"] < 0:
                raise BalagError("Mechanical key release has no matching key press.")
            updates.append(KeyUpdate((at.numerator, at.denominator), plan.musical_time.seconds_at(at),
                                     key, row["strike"], row["touch"], row["count"] > 0,
                                     pedal, strikes.get(key)))
    return KeybedPlan(plan, _plain_values(policy), keys, tuple(updates))
