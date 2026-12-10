"""Versioned declarative source; this module never imports the audio backend."""
import hashlib
import json
import math
import re
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import BalagError
from .notation import midi, parse

ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")
OPS = {"sine": {"frequency"}, "saw": {"frequency"}, "noise": set(),
       "add": {"a", "b"}, "multiply": {"a", "b"}, "lowpass": {"input", "frequency"},
       "highpass": {"input", "frequency"}, "tanh": {"input"},
       "pitch_envelope": {"start", "end", "seconds"}}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BalagError(f"{label} must be a finite number.")
    if not low <= value <= high:
        raise BalagError(f"{label} must be between {low} and {high}.")
    return value


def fields(data, allowed, required, label):
    if not isinstance(data, dict):
        raise BalagError(f"{label} must be a table/object.")
    unknown = data.keys() - set(allowed)
    missing = set(required) - data.keys()
    if unknown or missing:
        raise BalagError(f"{label}: unknown fields {sorted(unknown)}; missing {sorted(missing)}.")


def read(path):
    try:
        return tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise BalagError(f"Cannot load {path.name}: {e}") from e


def identifier(value, label):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise BalagError(f"{label} must match {ID.pattern}.")
    return value


@dataclass(frozen=True)
class Event:
    id: str
    track: str
    instrument: str
    bar: int
    beat: float  # zero-based from the start of the project
    duration_beats: float
    frequency: float
    amplitude: float
    pan: float
    seed: int
    parameters: dict = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class ExpressiveEvent(Event):
    touch: float = 1


@dataclass(frozen=True)
class PerformedEvent(ExpressiveEvent):
    score_at_q: tuple = (0, 1)
    score_gate_q: tuple = (1, 1)
    performed_at_q: tuple = (0, 1)
    performed_gate_q: tuple = (1, 1)
    onset_seconds: float = 0
    end_seconds: float = 0
    voice_id: str = ''
    voice_onset_seconds: float = 0
    voice_gate_off_seconds: float = 0
    voice_gate_off_q: tuple = (1, 1)
    phrase: str | None = None
    connection: str = 'retrigger'
    glide_q: tuple = (0, 1)
    attack_expected: bool = True
    touch_clipped: bool = False
    written_touch: float = 1
    note_gain_db: float = 0
    source_token: str = 'x'
    source_pattern: str | None = None


@dataclass
class Project:
    root: Path
    config: dict
    instruments: dict
    patterns: dict
    tracks: list

    @property
    def bar_seconds(self):
        if self.config['schema_version'] >= 15 and 'tempo_map' in self.config:
            raise BalagError('Explicit musical time has no uniform bar_seconds; use absolute time/frame boundaries.')
        return self.config["beats_per_bar"] * 60 / self.config["tempo"]

    @property
    def musical_time(self):
        from .musical_time import MusicalTime
        return MusicalTime.create(self.config["tempo"],
            self.config["bars"] * self.config["beats_per_bar"], self.config.get("tempo_map"))

    @property
    def duration_seconds(self):
        # Keep historical operation order for source1–14 byte/geometry controls.
        if self.config["schema_version"] < 15:
            return self.config["bars"] * self.bar_seconds
        return self.musical_time.duration

    def seconds_at_bar(self, coordinate):
        number(coordinate, "Bar boundary", 1, self.config["bars"] + 1)
        if self.config["schema_version"] < 15:
            return (coordinate - 1) * self.bar_seconds
        return self.musical_time.seconds_at((coordinate - 1) * self.config["beats_per_bar"])

    def frame_at_bar(self, coordinate):
        return round(self.seconds_at_bar(coordinate) * self.config["sample_rate"])

    def frame_bounds(self, first, last):
        if (type(first) is not int or type(last) is not int or
                not 1 <= first <= last <= self.config["bars"]):
            raise BalagError("Frame bounds require inclusive integer bars inside the project.")
        return self.frame_at_bar(first), self.frame_at_bar(last + 1)

    def event_seconds(self, event):
        if self.config["schema_version"] >= 15:
            return event.onset_seconds, event.end_seconds
        start = event.beat * 60 / self.config["tempo"]
        return start, start + event.duration_beats * 60 / self.config["tempo"]

    @property
    def identity(self):
        return digest({"config": self.config, "instruments": self.instruments,
                       "patterns": self.patterns, "tracks": self.tracks})

    def performed(self):
        if self.config['schema_version'] < 15:
            raise BalagError('Materialized performed plans require opt-in source15.')
        from .source15 import plans
        return plans(self)

    def events(self):
        if self.config['schema_version'] >= 15:
            from .source15 import events
            return events(self)
        events = []
        beats = self.config["beats_per_bar"]
        for track in self.tracks:
            for region in track["regions"]:
                for bar in range(region["bars"][0], region["bars"][1] + 1):
                    for index, hit in enumerate(parse(self.patterns[region["pattern"]])):
                        beat = (bar - 1 + float(hit.offset)) * beats
                        frequency = track.get("frequency", 110)
                        if hit.token != "x":
                            frequency = 440 * 2 ** ((midi(hit.token) - 69) / 12)
                        event_id = f"track:{track['id']}/bar:{bar}/hit:{index}"
                        seed = int(digest([self.config["seed"], event_id])[:7], 16)
                        gain = track.get("gain_db", -12) + region.get("gain_db", 0)
                        points = track.get("gain_automation", [])
                        if points:
                            # Values are offsets in dB, linear between bar coordinates.
                            x = beat / beats + 1
                            gain += interpolate(points, x)
                        parameters = {}
                        if self.config['schema_version'] >= 3:
                            declarations = self.instruments[track['instrument']].get('parameters', {})
                            parameters = {name: spec['default'] for name, spec in declarations.items()}
                            parameters.update(track.get('parameters', {}))
                            for name, lane in track.get('parameter_automation', {}).items():
                                parameters[name] = interpolate(lane, beat / beats + 1)
                        event_type = ExpressiveEvent if self.config['schema_version'] >= 9 else Event
                        extra = {'touch': getattr(hit, 'touch', region.get('touch', track.get('touch', 1)))} if self.config['schema_version'] >= 9 else {}
                        events.append(event_type(event_id, track["id"], track["instrument"], bar,
                                            beat, float(hit.length) * beats, frequency,
                                            10 ** (gain / 20), track.get("pan", 0), seed, parameters, **extra))
                        if len(events) > 100000:
                            raise BalagError("Project exceeds 100000 events; reduce its size.")
        return sorted(events, key=lambda e: (e.beat, e.track, e.id))

    def score(self):
        performed = self.performed() if self.config['schema_version'] >= 15 else None
        if performed is not None:
            from .source15 import events as performed_events
            events = [asdict(e) for e in performed_events(self, performed)]
        else:
            events = [asdict(e) for e in self.events()]
        if self.config['schema_version'] < 3:
            for event in events:
                event.pop('parameters')
        result = {"schema_version": 1, "project_hash": self.identity, "config": self.config,
                  "events": events}
        if self.config['schema_version'] >= 3:
            result.update(schema_version=2, source_schema_version=self.config['schema_version'])
        if self.config['schema_version'] >= 4:
            result.update(schema_version=3, modulations={
                track['id']: modulation_specs(self.instruments[track['instrument']],
                                               self.config['tempo'])
                for track in self.tracks
                if self.instruments[track['instrument']].get('modulations')})
        if self.config['schema_version'] >= 5:
            from .track_effects import track_effect_specs
            if self.config['schema_version'] >= 8:
                from .automation8 import effect_specs
                if self.config['schema_version'] >= 14:
                    from .production14 import effect_specs
            result.update(schema_version=4, track_effects={
                track['id']: (effect_specs(track.get('effects', []), self.config['tempo'],
                                           self.config['sample_rate'], bars=self.config['bars'],
                                           bar_seconds=self.config['beats_per_bar'] * 60 / self.config['tempo'],
                                           **({'musical_time': self.musical_time, 'beats_per_bar': self.config['beats_per_bar']} if performed is not None else {}))
                              if self.config['schema_version'] >= 8 else
                              track_effect_specs(track.get('effects', []), self.config['tempo'],
                                                 self.config['sample_rate']))
                for track in self.tracks})
        if self.config['schema_version'] >= 6:
            from .routing import routing_specs
            result.update(schema_version=5, routing=routing_specs(self))
        if self.config['schema_version'] >= 7:
            result['schema_version'] = 6
        if self.config['schema_version'] >= 8:
            from .automation8 import context, control_specs, effect_specs
            if self.config['schema_version'] >= 14:
                from .production14 import effect_specs
            from .gain_automation import compile_gain_lane
            result.update(schema_version=7, continuous_parameters=control_specs(self),
                          voice_envelopes={t['id']: dict(self.instruments[t['instrument']]['envelope'])
                                           for t in self.tracks},
                          master_controls={'gain': (compile_gain_lane(self.config['master_gain_automation'],
                              **context(self), low=-60, high=12) if 'master_gain_automation' in self.config else None),
                              'effects': effect_specs(self.config['master_effects'], self.config['tempo'],
                                  self.config['sample_rate'], bars=self.config['bars'],
                                  bar_seconds=self.config['beats_per_bar'] * 60 / self.config['tempo'], scope='master',
                                  **({'musical_time': self.musical_time, 'beats_per_bar': self.config['beats_per_bar']} if performed is not None else {}))})
            for event in events:
                if performed is None and result['voice_envelopes'][event['track']].get('type') == 'adsr':
                    event['gate_off_beat'] = event['beat'] + event['duration_beats']
        if self.config['schema_version'] >= 9:
            from .expression9 import gated, specs
            result.update(schema_version=8, expressive_controls={track['id']: specs(
                self.instruments[track['instrument']], self.config['tempo']) for track in self.tracks})
            for event in events:
                if performed is None and gated(self.instruments[event['instrument']]):
                    event['gate_off_beat'] = event['beat'] + event['duration_beats']
        if self.config['schema_version'] >= 10:
            from .operators10 import specs as operator_specs
            result.update(schema_version=9,operator_instruments={track['id']:operator_specs(
                self.instruments[track['instrument']]) for track in self.tracks
                if 'operators' in self.instruments[track['instrument']]})
        if self.config['schema_version'] >= 11:
            from .resonance11 import specs as resonance_specs
            result.update(schema_version=10,resonant_instruments={track['id']:resonance_specs(
                self.instruments[track['instrument']]) for track in self.tracks
                if 'excitation' in self.instruments[track['instrument']] or
                self.instruments[track['instrument']].get('body_processors')})
        if self.config['schema_version'] >= 12:
            from .waveforms12 import specs as waveform_specs
            result.update(schema_version=11,waveform_instruments={track['id']:waveform_specs(
                self.instruments[track['instrument']]) for track in self.tracks
                if 'spectrum' in self.instruments[track['instrument']] or self.instruments[track['instrument']].get('wave_processors')})
        if self.config['schema_version'] >= 13:
            from .granular13 import specs as granular_specs
            result.update(schema_version=12,granular_instruments={track['id']:granular_specs(
                self.instruments[track['instrument']]) for track in self.tracks
                if 'granular' in self.instruments[track['instrument']]})
        if self.config['schema_version'] >= 14:
            from .production14 import detector_graph
            result.update(schema_version=13,dynamics=detector_graph(self))
        if performed is not None:
            from .source15 import summary, expression_specs, legacy_modulation_specs
            result.update(schema_version=14, performance=summary(self, performed),
                expressive_controls={t['id']: expression_specs(self, self.instruments[t['instrument']]) for t in self.tracks},
                modulations={t['id']: legacy_modulation_specs(self, self.instruments[t['instrument']])
                             for t in self.tracks if self.instruments[t['instrument']].get('modulations')})
        if self.config['schema_version'] >= 16:
            from .sampler16 import source_summary
            result.update(schema_version=15, sample_instruments={t['id']: source_summary(self, t, performed[t['id']])
                for t in self.tracks if 'multisample' in self.instruments[t['instrument']]})
        if self.config["schema_version"] >= 23:
            from .source23 import bind_score
            result = bind_score(self,result)
        return result


def modulation_specs(patch, tempo):
    """Explicit continuous routes; event parameters remain unmodulated onset bases."""
    return [{**route, 'shape': route.get('shape', 'sine'),
             'phase_cycles': route.get('phase_cycles', 0), 'reset': route.get('reset', 'note'),
             'parameter_bounds': {key: patch['parameters'][route['target']][key]
                                  for key in ('min', 'max')},
             'unit': patch['parameters'][route['target']]['unit'],
             'rate_hz': tempo / 60 / route['period_beats']}
            for route in patch.get('modulations', [])]


def interpolate(points, x):
    if x <= points[0][0]:
        return points[0][1]
    for (a, av), (b, bv) in zip(points, points[1:]):
        if x <= b:
            return av + (bv - av) * (x - a) / (b - a)
    return points[-1][1]


def validate_instrument(data, label, source_version=1, *, _used_parameters=(), sample_rate=48000):
    if source_version >= 22 and 'mechanical' in data:
        from .source22 import validate_instrument as physical_validate
        return physical_validate(data, label, sample_rate)
    if source_version >= 20:
        from .circuit20 import validate_instrument as validate_variation
        return validate_variation(data,label,sample_rate=sample_rate)
    if source_version >= 19:
        from .circuit19 import validate_instrument as validate_voice
        return validate_voice(data, label, sample_rate=sample_rate)
    if source_version >= 18:
        from .circuit18 import validate_instrument as validate_ladder
        return validate_ladder(data, label, sample_rate=sample_rate)
    if source_version >= 17:
        from .circuit17 import validate_instrument as validate_circuit
        return validate_circuit(data, label, sample_rate=sample_rate)
    if source_version >= 16:
        from .sampler16 import validate_instrument as validate_sampler
        return validate_sampler(data, label)
    if source_version >= 13:
        from .granular13 import validate_instrument as validate_granular
        return validate_granular(data,label)
    if source_version >= 12:
        from .waveforms12 import validate_instrument as validate_waveforms
        return validate_waveforms(data,label)
    if source_version >= 11:
        from .resonance11 import validate_instrument as validate_resonance
        return validate_resonance(data,label)
    if source_version >= 10 and isinstance(data,dict) and 'operators' in data:
        from .operators10 import validate_instrument as validate_operators
        return validate_operators(data, label)
    if source_version >= 9:
        from .expression9 import validate_instrument as validate_expressive
        return validate_expressive(data, label)
    from .schemas import validate
    validate(data, f'instrument-v{source_version}' if source_version >= 3 else 'instrument', label)
    fields(data, {"id", "output", "nodes", "envelope", "sample"} |
           ({'parameters'} if source_version >= 3 else set()) |
           ({'modulations'} if source_version >= 4 else set()), {"id", "envelope"}, label)
    identifier(data["id"], label)
    parameters = data.get('parameters', {})
    used = set(_used_parameters)
    onset_only = set()
    for name, spec in parameters.items():
        identifier(name, 'parameter name')
        fields(spec, {'default', 'min', 'max', 'unit'}, {'default', 'min', 'max', 'unit'}, name)
        for key in ('min', 'default', 'max'):
            number(spec[key], f'{name}.{key}', -96000, 96000)
        if not spec['min'] <= spec['default'] <= spec['max']:
            raise BalagError(f'{name}: require min <= default <= max.')
        if spec['unit'] in ('hz', 'seconds') and spec['min'] <= 0:
            raise BalagError(f'{name}: {spec["unit"]} parameter range must be positive.')

    def parameter_reference(value, label, unit=None, low=-96000, high=96000):
        if not isinstance(value, str) or not value.startswith('$param:'):
            return False
        name = value.removeprefix('$param:')
        if name not in parameters:
            raise BalagError(f'{label}: unknown parameter {name!r}.')
        spec = parameters[name]
        if unit and spec['unit'] != unit:
            raise BalagError(f'{label}: parameter {name} needs unit {unit}.')
        if not low <= spec['min'] <= spec['max'] <= high:
            raise BalagError(f'{label}: entire parameter range must be within {low}..{high}.')
        used.add(name)
        return True

    envelope = data["envelope"]
    kind = envelope.get('type', 'percussive')
    adsr = source_version >= 8 and kind == 'adsr'
    allowed = {'attack', 'decay'} | ({'type'} if source_version >= 8 else set())
    if adsr:
        allowed |= {'sustain', 'release'}
    fields(envelope, allowed, {'attack', 'decay'} | ({'type', 'sustain', 'release'} if adsr else set()),
           f'{label}.envelope')
    if kind not in ('percussive', 'adsr'):
        raise BalagError('Unknown envelope type.')
    bounds = [('attack', 0.0001, 5), ('decay', 0.001, 8)]
    if adsr:
        bounds += [('sustain', 0, 1), ('release', 0.001, 16)]
    for name, low, high in bounds:
        if parameter_reference(envelope[name], name, 'dimensionless' if name == 'sustain' else 'seconds', low, high):
            onset_only.add(envelope[name].removeprefix('$param:'))
        else:
            number(envelope[name], name, low, high)
    if "sample" in data:
        if "nodes" in data or "output" in data or 'parameters' in data or 'modulations' in data:
            raise BalagError(f"{label}: use either a sample or a graph.")
        identifier(data["sample"], "sample ID")
        return
    if not isinstance(data.get("nodes"), list) or not 1 <= len(data["nodes"]) <= 64:
        raise BalagError(f"{label}: graph must have 1..64 nodes.")
    known = {"$frequency"}
    dependencies = {'$frequency': set()}
    for node in data["nodes"]:
        if not isinstance(node, dict) or node.get("op") not in OPS:
            raise BalagError(f"{label}: unknown graph operation; supported: {sorted(OPS)}")
        args = OPS[node["op"]]
        fields(node, args | {"id", "op"}, args | {"id", "op"}, label)
        identifier(node["id"], "node ID")
        if node["id"] in known:
            raise BalagError(f"{label}: duplicate node {node['id']}.")
        node_parameters = set()
        for arg in args:
            value = node[arg]
            unit = 'hz' if arg == 'frequency' else 'seconds' if arg == 'seconds' else None
            if node['op'] == 'pitch_envelope' and arg in ('start', 'end'):
                unit = 'hz'
            if parameter_reference(value, f'{label}.{node["id"]}.{arg}', unit):
                node_parameters.add(value.removeprefix('$param:'))
                continue
            if isinstance(value, str):
                if value not in known:
                    raise BalagError(f"{label}: {value!r} must refer to an earlier node or $frequency.")
                node_parameters.update(dependencies[value])
            else:
                number(value, f"{label}.{node['id']}.{arg}", -96000, 96000)
                if arg in ("frequency", "seconds") and value <= 0:
                    raise BalagError(f"{arg} must be positive.")
        known.add(node["id"])
        dependencies[node['id']] = node_parameters
        if node['op'] == 'pitch_envelope':
            onset_only.update(node_parameters)
    if data.get("output") not in known - {"$frequency"}:
        raise BalagError(f"{label}: output must name a graph node.")
    if parameters.keys() - used:
        raise BalagError(f'{label}: unused parameters {sorted(parameters.keys() - used)}.')
    route_ids, targets = set(), set()
    for route in data.get('modulations', []):
        target = route['target']
        if route['id'] in route_ids or target in targets:
            raise BalagError(f'{label}: modulation IDs and targets must each be unique.')
        route_ids.add(route['id'])
        targets.add(target)
        if target not in parameters:
            raise BalagError(f'{label}: unknown modulation target {target!r}.')
        if target in onset_only:
            raise BalagError(f'{label}: modulation target {target!r} is used in an onset-only '
                             'amplitude or pitch envelope input.')
        spec = parameters[target]
        number(route['depth'], f'{route["id"]}.depth', 0, spec['max'] - spec['min'])


def load(root):
    from .schemas import validate
    root = Path(root).resolve()
    config = read(root / "balag.toml")
    source_version = config.get('schema_version')
    from .source15 import enabled
    from .sampler16 import enabled as sampler_enabled
    from .circuit17 import enabled as circuit_enabled
    from .circuit18 import enabled as ladder_enabled
    from .circuit19 import enabled as voice_enabled
    from .circuit20 import enabled as variation_enabled
    maximum = (20 if enabled() and sampler_enabled() and circuit_enabled() and ladder_enabled() and voice_enabled() and variation_enabled() else
               19 if enabled() and sampler_enabled() and circuit_enabled() and ladder_enabled() and voice_enabled() else
               18 if enabled() and sampler_enabled() and circuit_enabled() and ladder_enabled() else
               17 if enabled() and sampler_enabled() and circuit_enabled() else
               16 if enabled() and sampler_enabled() else 15 if enabled() else 14)
    from .source21 import enabled as connected_enabled
    if maximum == 20 and connected_enabled():
        maximum = 21
    from .source22 import enabled as physical_enabled
    if maximum == 21 and physical_enabled():
        maximum = 22
    from .source23 import enabled as studio_enabled
    if maximum == 22 and studio_enabled():
        maximum = 23
    if type(source_version) is not int or source_version not in range(1, maximum + 1):
        raise BalagError('Unsupported schema_version; this build accepts integers1through' + str(maximum) + '.')
    validate(config, f'project-v{source_version}' if source_version >= 2 else 'project', 'balag.toml')
    fields(config, {"schema_version", "title", "tempo", "bars", "beats_per_bar", "seed",
                    "sample_rate", "master_gain_db"} | ({'master_effects'} if source_version >= 2 else set()) |
           ({'buses'} if source_version >= 6 else set()) |
           ({'master_gain_automation'} if source_version >= 8 else set()) |
           ({'tempo_map'} if source_version >= 15 else set()),
           {"schema_version", "tempo", "bars", "seed"}, "balag.toml")
    for name, default in {"beats_per_bar": 4, "sample_rate": 48000,
                          "master_gain_db": -3, "title": "Untitled"}.items():
        config.setdefault(name, default)
    for name, low, high in [("tempo", 30, 300), ("bars", 1, 256), ("beats_per_bar", 1, 12),
                            ("sample_rate", 8000, 96000), ("seed", 0, 2**31 - 1),
                            ("master_gain_db", -60, 12)]:
        number(config[name], name, low, high)
        if name not in ("tempo", "master_gain_db") and not isinstance(config[name], int):
            raise BalagError(f"{name} must be an integer.")
    timing = {'bars': config['bars'], 'bar_seconds': config['beats_per_bar'] * 60 / config['tempo'],
              'sample_rate': config['sample_rate']}
    if source_version >= 15:
        from .musical_time import MusicalTime
        timing.update(musical_time=MusicalTime.create(config['tempo'], config['bars'] * config['beats_per_bar'],
                                                    config.get('tempo_map')), beats_per_bar=config['beats_per_bar'])
    if source_version >= 8:
        from .automation8 import canonical_effects
        if source_version >= 14:
            from .production14 import canonical_effects
        config['master_effects'] = canonical_effects(
            config.get('master_effects', []), scope='master', **timing)
        if 'master_gain_automation' in config:
            from .gain_automation import compile_gain_lane
            lane = compile_gain_lane(config['master_gain_automation'], **timing, low=-60, high=12)
            config['master_gain_automation'] = [[p['bar'], p['gain_db']] for p in lane['points']]
    elif source_version >= 2:
        from .mix import validate_master_effects
        config['master_effects'] = validate_master_effects(config.get('master_effects', []),
                                                         config['sample_rate'])
    if source_version >= 6:
        from .routing import validate_buses
        config['buses'] = validate_buses(
            config.get('buses', []), source_version=source_version, **timing)
    patterns = read(root / "patterns.toml")
    validate(patterns, 'patterns', 'patterns.toml')
    for name, pattern in patterns.items():
        identifier(name, "pattern ID")
        if source_version < 9 and '@' in pattern:
            raise BalagError('Per-note touch notation requires source schema_version=9.')
        parse(pattern)
    instruments = {}
    for path in sorted((root / "instruments").glob("*.toml")):
        instrument = read(path)
        if source_version >= 17:
            validate_instrument(instrument, path.name, source_version, sample_rate=config['sample_rate'])
        else:
            validate_instrument(instrument, path.name, source_version)
        if instrument["id"] in instruments:
            raise BalagError(f"Duplicate instrument {instrument['id']}.")
        instruments[instrument["id"]] = instrument
    arrangement = read(root / "arrangement.toml")
    validate(arrangement, f'arrangement-v{source_version}' if source_version >= 3 else 'arrangement',
             'arrangement.toml')
    fields(arrangement, {"tracks"}, {"tracks"}, "arrangement.toml")
    tracks = arrangement["tracks"]
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= 32:
        raise BalagError("Arrangement needs 1..32 tracks.")
    ids = set()
    for track in tracks:
        fields(track, {"id", "instrument", "frequency", "gain_db", "pan", "regions",
                       "gain_automation"} | ({'parameters', 'parameter_automation'}
                                              if source_version >= 3 else set()) |
                       ({'effects'} if source_version >= 5 else set()) |
                       ({'sends'} if source_version >= 6 else set()) |
                       ({'send_automation'} if source_version >= 7 else set()) |
                       ({'continuous_parameters'} if source_version >= 8 else set()) |
                       ({'touch'} if source_version >= 9 else set()) |
                       ({'notes', 'phrases'} if source_version >= 15 else set()) |
                       ({'voicing'} if source_version >= 21 else set()),
               {'id', 'instrument'} | ({'regions'} if source_version < 15 else set()), 'track')
        if source_version >= 15:
            track.setdefault('regions', [])
            track.setdefault('notes', [])
            track.setdefault('phrases', [])
        identifier(track["id"], "track ID")
        if source_version >= 9:
            number(track.get('touch', 1), 'track touch', 0, 1)
        if track["id"] in ids:
            raise BalagError(f"Duplicate track:{track['id']}.")
        ids.add(track["id"])
        if track["instrument"] not in instruments:
            raise BalagError(f"track:{track['id']}: instrument not found.")
        if source_version >= 8 and 'effects' in track:
            track['effects'] = canonical_effects(track['effects'], **timing)
        elif source_version >= 5 and 'effects' in track:
            from .track_effects import validate_track_effects
            track['effects'] = validate_track_effects(track['effects'], config['sample_rate'])
        if source_version >= 6 and 'sends' in track:
            from .routing import validate_sends
            track['sends'] = validate_sends(track['sends'], config['buses'])
        if source_version >= 7 and 'send_automation' in track:
            from .routing import validate_send_automation
            track['send_automation'] = validate_send_automation(
                track['send_automation'], track.get('sends', {}), **timing)
        patch = instruments[track['instrument']]
        if source_version >= 8 and 'continuous_parameters' in track:
            from .automation8 import validate_continuous_parameters
            track['continuous_parameters'] = validate_continuous_parameters(
                track['continuous_parameters'], patch, track.get('parameter_automation', {}),
                maximum=64 if source_version>=10 and ('operators' in patch or 'excitation' in patch or 'spectrum' in patch) else 16,
                **timing)
        if 'sample' in patch and ('parameters' in track or 'parameter_automation' in track):
            raise BalagError('Named parameters are supported on graph instruments only.')
        declarations = patch.get('parameters', {})
        for name, value in track.get('parameters', {}).items():
            if name not in declarations:
                raise BalagError(f'track:{track["id"]}: unknown parameter {name!r}.')
            spec = declarations[name]
            number(value, f'parameter {name}', spec['min'], spec['max'])
        for name, lane in track.get('parameter_automation', {}).items():
            if name not in declarations:
                raise BalagError(f'track:{track["id"]}: unknown parameter {name!r}.')
            spec, previous = declarations[name], 0
            for coordinate, value in lane:
                number(coordinate, 'parameter automation bar', 1, config['bars'] + 1)
                number(value, f'parameter automation {name}', spec['min'], spec['max'])
                if coordinate <= previous:
                    raise BalagError('Parameter automation coordinates must increase strictly.')
                previous = coordinate
        for name, default, low, high in [("frequency", 110, 10, 20000),
                                         ("gain_db", -12, -90, 12), ("pan", 0, -1, 1)]:
            number(track.get(name, default), name, low, high)
        points = track.get("gain_automation", [])
        previous = 0
        for point in points:
            if not isinstance(point, list) or len(point) != 2:
                raise BalagError("gain_automation is [[bar_coordinate, offset_db], ...].")
            number(point[0], "automation bar", 1, config["bars"] + 1)
            number(point[1], "automation offset dB", -60, 12)
            if point[0] <= previous:
                raise BalagError("Automation coordinates must increase strictly.")
            previous = point[0]
        if not isinstance(track["regions"], list):
            raise BalagError("Track regions must be an array of tables.")
        occupied = set()
        for region in track["regions"]:
            fields(region, {"bars", "pattern", "gain_db"} | ({'touch'} if source_version >= 9 else set()), {"bars", "pattern"}, "region")
            if source_version >= 9:
                number(region.get('touch', 1), 'region touch', 0, 1)
            bars = region["bars"]
            if (not isinstance(bars, list) or len(bars) != 2 or
                    any(type(b) is not int for b in bars) or
                    not 1 <= bars[0] <= bars[1] <= config["bars"]):
                raise BalagError("Region bars must be [first, last], inclusive, inside project.")
            new = set(range(bars[0], bars[1] + 1))
            if occupied & new:
                raise BalagError(f"track:{track['id']}: regions overlap; use separate tracks.")
            occupied |= new
            if region["pattern"] not in patterns:
                raise BalagError(f"Pattern {region['pattern']!r} not found.")
            number(region.get("gain_db", 0), "region gain_db", -60, 12)
    project = Project(root, config, instruments, patterns, tracks)
    project.events()  # enforce expansion limits before any backend runs
    if source_version >= 16:
        from .sampler16 import source_summary
        resolved = project.performed()
        for track in project.tracks:
            if 'multisample' in project.instruments[track['instrument']]:
                source_summary(project, track, resolved[track['id']])
    if source_version >= 14:
        from .production14 import detector_graph
        detector_graph(project)
    return project
