"""Portable, materialized raw-track inputs. No source parser runs in a DSP child.

This is a compiler/runtime boundary, not a second music language. Only explicitly
listed existing performance dataclasses cross it; no pickle or arbitrary imports.
The original raw-key algorithm and numerical backend remain authoritative.
"""

from dataclasses import asdict, fields, is_dataclass
from fractions import Fraction
from functools import lru_cache
import json
import math
from pathlib import Path

from .errors import BalagError
from .project import Project, digest

CONTRACT = "compiled-raw-track-v1"
MAX_BYTES = 32 * 1024 * 1024


@lru_cache(maxsize=1)
def _types():
    from . import connected21, keybed22, musical_time, performance15, project, source21, source22

    classes = (
        project.Event, project.ExpressiveEvent, project.PerformedEvent, source21.ConnectedEvent,
        performance15.PerformedNote, performance15.PitchSegment, performance15.VoiceUpdate,
        performance15.VoiceAttack, performance15.TrackPerformance, musical_time.MusicalTime,
        connected21.AllocatedVoice, connected21.SoundingSlice, connected21.ConnectedPlan,
        source21.ConnectedPerformance, keybed22.KeyUpdate, keybed22.KeybedPlan,
        source22.MechanicalPerformance,
    )
    return {cls.__name__: cls for cls in classes}


def _encode(value):
    if isinstance(value, Fraction):
        return {"type": "rational", "value": [value.numerator, value.denominator]}
    if is_dataclass(value) and not isinstance(value, type):
        if type(value) not in _types().values():
            raise BalagError("Unregistered compiled performance type.")
        return {"type": type(value).__name__,
                "value": {f.name: _encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, tuple):
        return {"type": "tuple", "value": [_encode(v) for v in value]}
    if isinstance(value, list):
        return [_encode(v) for v in value]
    if isinstance(value, dict) and all(type(k) is str for k in value):
        # An explicit map tag keeps authored keys such as 'type' unambiguous.
        return {"type": "map", "value": {k: _encode(v) for k, v in value.items()}}
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise BalagError("Nonportable compiled performance value.")


def _decode(value, types, depth=0):
    if depth > 64:
        raise BalagError("Compiled performance nesting exceeds its bound.")
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) is list:
        return [_decode(v, types, depth + 1) for v in value]
    if not isinstance(value, dict) or set(value) != {"type", "value"}:
        raise BalagError("Invalid compiled performance value.")
    tag, body = value["type"], value["value"]
    if tag == "rational":
        if (not isinstance(body, list) or len(body) != 2
                or any(type(v) is not int for v in body) or body[1] <= 0):
            raise BalagError("Invalid compiled exact rational.")
        return Fraction(*body)
    if tag == "tuple" and isinstance(body, list):
        return tuple(_decode(v, types, depth + 1) for v in body)
    if tag == "map" and isinstance(body, dict):
        return {k: _decode(v, types, depth + 1) for k, v in body.items()}
    if type(tag) is not str or tag not in types:
        raise BalagError("Unregistered compiled performance type.")
    cls = types[tag]
    if not isinstance(body, dict) or set(body) != {f.name for f in fields(cls)}:
        raise BalagError("Compiled performance fields differ from the registered ABI.")
    return cls(**{k: _decode(v, types, depth + 1) for k, v in body.items()})


class TrackView(Project):
    """Backend adapter containing exactly one already lowered track.

    Source identity is provenance; the raw cache key still projects actual audible
    values using render.raw_track_keys. score() here exposes only its raw events.
    This adapter must not be passed to whole-project analysis or mix renderers.
    """

    def __init__(self, root, source_id, config, track, patch, events, performance):
        super().__init__(Path(root), config, {track["instrument"]: patch}, {}, [track])
        self._source_id = source_id
        self._events = events
        self._performance = performance

    @property
    def identity(self):
        return self._source_id

    def performed(self):
        if self._performance is None:
            raise BalagError("Legacy compiled tracks have no performed plan.")
        return {self.tracks[0]["id"]: self._performance}

    def events(self):
        return list(self._events)

    def score(self):
        events = [asdict(event) for event in self._events]
        version = self.config["schema_version"]
        patch = self.instruments[self.tracks[0]["instrument"]]
        for event in events:
            if version < 3:
                event.pop("parameters")
            if 8 <= version < 15:
                from .expression9 import gated

                if (patch["envelope"].get("type") == "adsr" if version == 8 else gated(patch)):
                    event["gate_off_beat"] = event["beat"] + event["duration_beats"]
        return {"events": events}


def compile_tracks(project, backend_identity):
    """Lower a validated Project once, retaining typed schedules and exact keys.

    Call project.load at the compiler entry, not in this function or a DSP child.
    Returned JSON values contain no host path, credential, asset bytes or backend
    object. Promoted assets are materialized separately at the declared root.
    """
    from .render import raw_track_keys

    performances = project.performed() if project.config["schema_version"] >= 15 else None
    if performances is None:
        events = project.events()
    else:
        from .source15 import events as performed_events

        events = performed_events(project, performances)
    by_track = {track["id"]: [] for track in project.tracks}
    for event in events:
        by_track[event.track].append(event)
    result = {}
    source_id = project.identity
    for track in project.tracks:
        name = track["id"]
        patch = project.instruments[track["instrument"]]
        performance = performances[name] if performances is not None else None
        view = TrackView(project.root, source_id, project.config, track, patch,
                         tuple(by_track[name]), performance)
        key = raw_track_keys(view, [name], backend_identity)[name]
        body = {"contract": CONTRACT, "source_id": source_id, "track_id": name,
                "backend": backend_identity, "raw_key": key,
                "values": _encode({"config": project.config, "track": track, "patch": patch,
                                   "events": tuple(by_track[name]), "performance": performance})}
        # Copy at the wire boundary: later authoring mutations cannot change IR.
        result[name] = json.loads(json.dumps({**body, "id": digest(body)}, allow_nan=False))
    return result


def materialize(fragment, *, expected_id, asset_root):
    """Authenticate immutable wire data, reconstruct one typed backend input.

    expected_id comes from the sealed plan, never the received fragment itself.
    No source parsing or performance compilation occurs here. Asset content is
    checked again by the existing key/backend asset readers at execution.
    """
    required = {"contract", "source_id", "track_id", "backend", "raw_key", "values", "id"}
    if (not isinstance(fragment, dict) or set(fragment) != required
            or fragment["contract"] != CONTRACT or fragment["id"] != expected_id
            or digest({k: v for k, v in fragment.items() if k != "id"}) != expected_id
            or len(json.dumps(fragment, allow_nan=False).encode()) > MAX_BYTES):
        raise BalagError("Compiled track differs from its sealed input or bound.")
    for field in ("source_id", "raw_key", "id"):
        value = fragment[field]
        if (type(value) is not str or len(value) != 64
                or any(c not in "0123456789abcdef" for c in value)):
            raise BalagError("Compiled track has an invalid content identity.")
    values = _decode(fragment["values"], _types())
    if not isinstance(values, dict) or set(values) != {"config", "track", "patch", "events", "performance"}:
        raise BalagError("Invalid compiled track projection.")
    name = fragment["track_id"]
    if (values["track"]["id"] != name or not isinstance(values["events"], tuple)
            or any(event.track != name or event.instrument != values["track"]["instrument"]
                   for event in values["events"])):
        raise BalagError("Compiled track/event ownership differs.")
    view = TrackView(asset_root, fragment["source_id"], **values)
    performance = values["performance"]
    if view.config["schema_version"] >= 15:
        from .backends.performance15 import validate_raw_plan

        validate_raw_plan(view, values["track"], values["patch"], performance)
    elif performance is not None:
        raise BalagError("Legacy compiled track unexpectedly contains a performance.")
    return view


def render_track(fragment, *, expected_id, asset_root, output, backend):
    """Execute only one compiled voice through the existing backend capability.

    Resource ownership, native binding, unique attempt directories and final WAV
    admission belong to the physical executor. This operation never publishes.
    """
    view = link_track(fragment, expected_id=expected_id, asset_root=asset_root,
                      backend_identity=backend.identity())
    name = fragment["track_id"]
    if view.config["schema_version"] >= 15:
        backend.render_performed_track(view, name, view.performed()[name], Path(output))
    else:
        backend.render_track(view, name, Path(output))


def link_track(fragment, *, expected_id, asset_root, backend_identity):
    """Verify the existing raw key before synthesis OR a persistent cache hit."""
    from .render import raw_track_keys

    view = materialize(fragment, expected_id=expected_id, asset_root=asset_root)
    if backend_identity != fragment["backend"]:
        raise BalagError("Compiled voice backend differs from the linked runtime.")
    if raw_track_keys(view, [fragment["track_id"]], backend_identity)[fragment["track_id"]] != fragment["raw_key"]:
        raise BalagError("Compiled voice raw key or actual asset content differs.")
    return view
