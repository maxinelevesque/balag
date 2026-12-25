"""Machine-readable source contracts, Draft 2020-12; semantic checks stay in compiler."""

import copy
import json
from functools import lru_cache

from .errors import BalagError

DRAFT = "https://json-schema.org/draft/2020-12/schema"
ID = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,47}$"}


def _number(low, high, *, integer=False, default=None):
    spec = {"type": "integer" if integer else "number", "minimum": low, "maximum": high}
    if default is not None:
        spec["default"] = default
    return spec


@lru_cache(maxsize=64)
def _compiled_instrument_validator(factory, name):
    """Private static schema, keyed by its builder; never cache source values.

    Source16–20 validators otherwise rebuild the complete inherited instrument
    document for every instrument at every source read. Keep public document()
    results mutable and independent from this privately owned compiled copy.
    """
    from jsonschema import Draft202012Validator

    return Draft202012Validator(copy.deepcopy(factory(name)))


def _instrument_schema_error(data, factory, name):
    return next(_compiled_instrument_validator(factory, name).iter_errors(data), None)


def _object(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _tuple(*items):
    return {
        "type": "array",
        "prefixItems": list(items),
        "items": False,
        "minItems": len(items),
        "maxItems": len(items),
    }


@lru_cache
def _documents():
    from .project import OPS

    config = _object(
        {
            "schema_version": {"type": "integer", "const": 1},
            "title": {"type": "string", "maxLength": 1024, "default": "Untitled"},
            "tempo": _number(30, 300),
            "bars": _number(1, 256, integer=True),
            "beats_per_bar": _number(1, 12, integer=True, default=4),
            "seed": _number(0, 2**31 - 1, integer=True),
            "sample_rate": _number(8000, 96000, integer=True, default=48000),
            "master_gain_db": _number(-60, 12, default=-3),
        },
        ["schema_version", "tempo", "bars", "seed"],
    )
    config_v2 = copy.deepcopy(config)
    config_v2['properties']['schema_version'] = {'type': 'integer', 'const': 2}
    filter_effect = _object({'id': ID, 'op': {'enum': ['highpass', 'lowpass']},
                             'frequency': _number(10, 20000)}, ['id', 'op', 'frequency'])
    saturate = _object({'id': ID, 'op': {'const': 'saturate'},
                        'drive_db': _number(0, 36, default=0),
                        'output_gain_db': _number(-60, 12, default=0)}, ['id', 'op'])
    config_v2['properties']['master_effects'] = {
        'type': 'array', 'maxItems': 8, 'default': [],
        'items': {'oneOf': [filter_effect, saturate]},
        'description': 'Ordered opt-in master processing. Unique IDs and Nyquist bounds checked by compiler.'}
    patterns = {
        "type": "object",
        "propertyNames": ID,
        "additionalProperties": {
            "type": "string",
            "minLength": 1,
            "maxLength": 16384,
            "description": "One-bar mini-notation; nesting/repetition grammar is checked by balag lint.",
        },
    }
    region = _object(
        {
            "bars": _tuple(_number(1, 256, integer=True), _number(1, 256, integer=True)),
            "pattern": ID,
            "gain_db": _number(-60, 12, default=0),
        },
        ["bars", "pattern"],
    )
    track = _object(
        {
            "id": ID,
            "instrument": ID,
            "frequency": _number(10, 20000, default=110),
            "gain_db": _number(-90, 12, default=-12),
            "pan": _number(-1, 1, default=0),
            "regions": {"type": "array", "items": region, "maxItems": 256},
            "gain_automation": {
                "type": "array",
                "maxItems": 1024,
                "items": _tuple(_number(1, 257), _number(-60, 12)),
            },
        },
        ["id", "instrument", "regions"],
    )
    arrangement = _object(
        {"tracks": {"type": "array", "minItems": 1, "maxItems": 32, "items": track}}, ["tracks"]
    )
    input_ = {
        "oneOf": [
            _number(-96000, 96000),
            {"type": "string", "pattern": r"^(\$frequency|[a-z][a-z0-9_-]{0,47})$"},
        ]
    }
    nodes = []
    for op, args in sorted(OPS.items()):
        nodes.append(
            _object(
                {"id": ID, "op": {"const": op}, **{name: input_ for name in sorted(args)}},
                ["id", "op", *sorted(args)],
            )
        )
    envelope = _object(
        {"attack": _number(0.0001, 5), "decay": _number(0.001, 8)}, ["attack", "decay"]
    )
    graph = _object(
        {
            "id": ID,
            "output": ID,
            "envelope": envelope,
            "nodes": {"type": "array", "minItems": 1, "maxItems": 64, "items": {"oneOf": nodes}},
        },
        ["id", "output", "envelope", "nodes"],
    )
    sample = _object({"id": ID, "sample": ID, "envelope": envelope}, ["id", "sample", "envelope"])
    config_v3 = copy.deepcopy(config_v2)
    config_v3['properties']['schema_version']['const'] = 3
    parameter_ref = {'type': 'string', 'pattern': r'^\$param:[a-z][a-z0-9_-]{0,47}$'}
    graph_v3 = copy.deepcopy(graph)
    graph_v3['properties']['parameters'] = {
        'type': 'object', 'maxProperties': 16, 'propertyNames': ID,
        'additionalProperties': _object({
            'default': _number(-96000, 96000), 'min': _number(-96000, 96000),
            'max': _number(-96000, 96000), 'unit': {'enum': ['hz', 'seconds', 'dimensionless']}},
            ['default', 'min', 'max', 'unit'])}
    for name, value in graph_v3['properties']['envelope']['properties'].items():
        graph_v3['properties']['envelope']['properties'][name] = {'oneOf': [value, parameter_ref]}
    input_v3 = copy.deepcopy(input_)
    input_v3['oneOf'][1]['pattern'] = r'^(\$frequency|\$param:[a-z][a-z0-9_-]{0,47}|[a-z][a-z0-9_-]{0,47})$'
    for node in graph_v3['properties']['nodes']['items']['oneOf']:
        for name, value in node['properties'].items():
            if name not in ('id', 'op'):
                node['properties'][name] = input_v3
    arrangement_v3 = copy.deepcopy(arrangement)
    track_v3 = arrangement_v3['properties']['tracks']['items']
    track_v3['properties']['parameters'] = {
        'type': 'object', 'maxProperties': 16, 'propertyNames': ID,
        'additionalProperties': _number(-96000, 96000)}
    track_v3['properties']['parameter_automation'] = {
        'type': 'object', 'maxProperties': 16, 'propertyNames': ID,
        'additionalProperties': {'type': 'array', 'minItems': 1, 'maxItems': 1024,
                                 'items': _tuple(_number(1, 257), _number(-96000, 96000))}}
    config_v4 = copy.deepcopy(config_v3)
    config_v4['properties']['schema_version']['const'] = 4
    graph_v4 = copy.deepcopy(graph_v3)
    graph_v4['properties']['modulations'] = {
        'type': 'array', 'maxItems': 8,
        'items': _object({'id': ID, 'target': ID, 'shape': {'const': 'sine', 'default': 'sine'},
                          'period_beats': _number(0.25, 64), 'depth': _number(0, 192000),
                          'phase_cycles': _number(0, 1, default=0),
                          'reset': {'const': 'note', 'default': 'note'}},
                         ['id', 'target', 'period_beats', 'depth']),
        'description': 'Per-note continuous LFOs. Unique IDs/targets and target eligibility '
                       'are checked by the compiler; depth uses target parameter units.'}
    config_v5 = copy.deepcopy(config_v4)
    config_v5['properties']['schema_version']['const'] = 5
    arrangement_v5 = copy.deepcopy(arrangement_v3)
    delay = _object({'id': ID, 'op': {'const': 'delay'},
                     'time_beats': _number(0.125, 8),
                     'taps': _number(1, 8, integer=True, default=3),
                     'decay': _number(0, 1, default=0.5),
                     'wet': _number(0, 1, default=0.25)}, ['id', 'op', 'time_beats'])
    arrangement_v5['properties']['tracks']['items']['properties']['effects'] = {
        'type': 'array', 'maxItems': 8, 'default': [],
        'items': {'oneOf': [copy.deepcopy(filter_effect), copy.deepcopy(saturate), delay]},
        'description': 'Ordered post-event-gain/pan, pre-master-gain inserts; unique IDs per track. '
                       'Delay is finite feedforward, same-channel stereo; tails truncate at project end.'}
    config_v6 = copy.deepcopy(config_v5)
    config_v6['properties']['schema_version']['const'] = 6
    config_v6['properties']['buses'] = {
        'type': 'array', 'maxItems': 8, 'default': [],
        'items': _object({'id': ID, 'gain_db': _number(-60, 12, default=0),
                          'effects': copy.deepcopy(arrangement_v5['properties']['tracks']['items']
                                                   ['properties']['effects'])}, ['id']),
        'description': 'Parallel shared returns; unique bus IDs, no bus sends or feedback.'}
    arrangement_v6 = copy.deepcopy(arrangement_v5)
    arrangement_v6['properties']['tracks']['items']['properties']['sends'] = {
        'type': 'object', 'maxProperties': 8, 'propertyNames': ID,
        'additionalProperties': _number(-90, 12),
        'description': 'Known bus IDs to send gain in dB; post-track-insert, pre-master-gain.'}
    config_v7 = copy.deepcopy(config_v6)
    config_v7['properties']['schema_version']['const'] = 7
    config_v7['properties']['buses']['items']['properties']['return_automation'] = {
        'type': 'array', 'minItems': 1, 'maxItems': 64,
        'items': _tuple(_number(1, 257), _number(-60, 12)),
        'description': 'Absolute return gain dB; linear at rounded sample frames, holding endpoints.'}
    arrangement_v7 = copy.deepcopy(arrangement_v6)
    arrangement_v7['properties']['tracks']['items']['properties']['send_automation'] = {
        'type': 'object', 'maxProperties': 8, 'propertyNames': ID,
        'additionalProperties': {
            'type': 'array', 'minItems': 1, 'maxItems': 64,
            'items': _tuple(_number(1, 257), _number(-90, 12))},
        'description': 'Absolute gain lanes for existing sends; per-sample linear dB, endpoint hold.'}
    def lane(low, high):
        return {'type': 'array', 'minItems': 1, 'maxItems': 64,
                'items': _tuple(_number(1, 257), _number(low, high))}
    config_v8, arrangement_v8 = copy.deepcopy(config_v7), copy.deepcopy(arrangement_v7)
    config_v8['properties']['schema_version']['const'] = 8
    config_v8['properties']['master_gain_automation'] = lane(-60, 12)
    track8 = arrangement_v8['properties']['tracks']['items']['properties']
    track8['continuous_parameters'] = {'type': 'object', 'maxProperties': 16,
        'propertyNames': ID, 'additionalProperties': lane(-96000, 96000)}
    effects8 = copy.deepcopy(track8['effects'])
    for effect, bounds in zip(effects8['items']['oneOf'],
                             ({'frequency': (10, 20000)},
                              {'drive_db': (0, 36), 'output_gain_db': (-60, 12)},
                              {'wet': (0, 1), 'decay': (0, 1)})):
        effect['properties']['automation'] = _object({field: lane(*limits)
                                                      for field, limits in bounds.items()})
    track8['effects'] = effects8
    config_v8['properties']['buses']['items']['properties']['effects'] = copy.deepcopy(effects8)
    config_v8['properties']['master_effects']['items']['oneOf'] = copy.deepcopy(effects8['items']['oneOf'][:2])
    graph_v8, sample_v8 = copy.deepcopy(graph_v4), copy.deepcopy(sample)
    percussion8 = copy.deepcopy(graph_v3['properties']['envelope'])
    percussion8['properties']['type'] = {'const': 'percussive'}
    adsr8 = _object({'type': {'const': 'adsr'},
        **{name: {'oneOf': [_number(low, high), parameter_ref]}
           for name, low, high in [('attack', 0.0001, 5), ('decay', 0.001, 8),
                                   ('sustain', 0, 1), ('release', 0.001, 16)]}},
        ['type', 'attack', 'decay', 'sustain', 'release'])
    graph_v8['properties']['envelope'] = {'oneOf': [percussion8, adsr8]}
    sample_v8['properties']['envelope'] = copy.deepcopy(graph_v8['properties']['envelope'])
    targets = {
        "type": "object",
        "minProperties": 1,
        "propertyNames": {"type": "string", "minLength": 1},
        "additionalProperties": _tuple({"type": "number"}, {"type": "number"}),
        "description": "Flat/dotted metric keys → inclusive [low, high]; low<=high checked by compiler.",
    }
    result = {
        "project": config,
        "project-v2": config_v2,
        "project-v3": config_v3,
        "project-v4": config_v4,
        "project-v5": config_v5,
        "project-v6": config_v6,
        "project-v7": config_v7,
        "project-v8": config_v8,
        "patterns": patterns,
        "arrangement": arrangement,
        "arrangement-v3": arrangement_v3,
        "arrangement-v4": copy.deepcopy(arrangement_v3),
        "arrangement-v5": arrangement_v5,
        "arrangement-v6": arrangement_v6,
        "arrangement-v7": arrangement_v7,
        "arrangement-v8": arrangement_v8,
        "instrument": {"oneOf": [graph, sample]},
        "instrument-v3": {"oneOf": [graph_v3, copy.deepcopy(sample)]},
        "instrument-v4": {"oneOf": [graph_v4, copy.deepcopy(sample)]},
        "instrument-v5": {"oneOf": [copy.deepcopy(graph_v4), copy.deepcopy(sample)]},
        "instrument-v6": {"oneOf": [copy.deepcopy(graph_v4), copy.deepcopy(sample)]},
        "instrument-v7": {"oneOf": [copy.deepcopy(graph_v4), copy.deepcopy(sample)]},
        "instrument-v8": {"oneOf": [graph_v8, sample_v8]},
        "targets": targets,
    }
    from .expression9 import add_schemas
    add_schemas(result)
    from .operators10 import add_schemas as add_operator_schemas
    add_operator_schemas(result)
    from .resonance11 import add_schemas as add_resonance_schemas
    add_resonance_schemas(result)
    from .waveforms12 import add_schemas as add_waveform_schemas
    add_waveform_schemas(result)
    from .granular13 import add_schemas as add_granular_schemas
    add_granular_schemas(result)
    from .production14 import add_schemas as add_production_schemas
    add_production_schemas(result)
    from .web_schema import bundle_schema
    result["web-bundle"] = bundle_schema()
    for name, schema in result.items():
        version = int(name.rsplit('-v',1)[1]) if '-v' in name and name.rsplit('-v',1)[1].isdigit() else 1
        topic = name.rsplit('-v', 1)[0] if version > 1 else name
        schema.update(
            {"$schema": DRAFT, "$id": f"urn:balag:schema:{topic}:{version}", "title": f"balag {topic} v{version}"}
        )
    return result


def document(name):
    if name.endswith('-v23'):
        from .source23 import enabled, document as studio_document
        if enabled():
            return studio_document(name)
    if name.endswith('-v22'):
        from .source22 import enabled, document as physical_document
        if enabled():
            return physical_document(name)
    if name.endswith('-v21'):
        from .source21 import enabled, document as connected_document
        if enabled():
            return connected_document(name)
    if name in ('circuit-component-variation','circuit-instrument-v20'):
        from .circuit_variation import schema as variation_schema
        from .circuit20 import document as variation_document
        return variation_schema() if name == 'circuit-component-variation' else variation_document('instrument-v20')
    if name.endswith('-v20'):
        from .circuit20 import enabled, document as variation_document
        if enabled():
            return variation_document(name)
    if name in ('circuit-oscillator', 'circuit-vca', 'circuit-envelope', 'circuit-instrument-v19'):
        from .circuit19 import oscillator_schema, vca_schema, envelope_schema, document as circuit_document
        return {'circuit-oscillator': oscillator_schema, 'circuit-vca': vca_schema,
            'circuit-envelope': envelope_schema, 'circuit-instrument-v19': lambda: circuit_document('instrument-v19')}[name]()
    if name == 'circuit-native-v2':
        from .circuit_native2 import schema as native_schema
        return native_schema()
    if name.endswith('-v19'):
        from .circuit19 import enabled, document as circuit_document
        if enabled():
            return circuit_document(name)
    if name.endswith('-v18'):
        from .circuit18 import enabled, document as circuit_document
        if enabled():
            return circuit_document(name)
    if name.endswith('-v17'):
        from .circuit17 import enabled, document as circuit_document
        if enabled():
            return circuit_document(name)
    if name.endswith('-v16'):
        from .sampler16 import enabled, document as sampler_document
        if enabled():
            return sampler_document(name)
    if name.endswith('-v15'):
        from .source15 import enabled, document as performance_document
        if enabled():
            return performance_document(name)
    if name not in _documents():
        raise BalagError(f"Unknown schema {name!r}; choose {', '.join(_documents())}.")
    return copy.deepcopy(_documents()[name])


def catalog():
    result = {
        name: {"id": schema["$id"], "command": f"balag schema {name} --json"}
        for name, schema in _documents().items()
    }
    result['circuit-native-v2'] = {'id': 'urn:balag:schema:native-circuit-bundle:2',
        'command': 'balag schema circuit-native-v2 --json'}
    for name in ('circuit-oscillator', 'circuit-vca', 'circuit-envelope', 'circuit-instrument-v19'):
        result[name] = {'id': document(name)['$id'], 'command': f'balag schema {name} --json'}
    from .source15 import enabled
    if enabled():
        for name in ('project-v15', 'arrangement-v15', 'instrument-v15'):
            result[name] = {'id': document(name)['$id'], 'command': f'balag schema {name} --json'}
    from .sampler16 import enabled as sampler_enabled
    if sampler_enabled():
        for name in ('project-v16', 'arrangement-v16', 'instrument-v16'):
            result[name] = {'id': document(name)['$id'], 'command': f'balag schema {name} --json'}
    from .circuit17 import enabled as circuit_enabled
    if circuit_enabled():
        for name in ('project-v17', 'arrangement-v17', 'instrument-v17'):
            result[name] = {'id': document(name)['$id'], 'command': f'balag schema {name} --json'}
    from .circuit18 import enabled as ladder_enabled
    if ladder_enabled():
        for name in ('project-v18', 'arrangement-v18', 'instrument-v18'):
            result[name] = {'id': document(name)['$id'], 'command': f'balag schema {name} --json'}
    from .circuit19 import enabled as voice_enabled
    if voice_enabled():
        for name in ('project-v19', 'arrangement-v19', 'instrument-v19'):
            result[name] = {'id': document(name)['$id'], 'command': f'balag schema {name} --json'}
    for name in ('circuit-component-variation','circuit-instrument-v20'):
        result[name] = {'id':document(name)['$id'],'command':f'balag schema {name} --json'}
    from .circuit20 import enabled as variation_enabled
    if variation_enabled():
        for name in ('project-v20','arrangement-v20','instrument-v20'):
            result[name] = {'id':document(name)['$id'],'command':f'balag schema {name} --json'}
    from .source21 import enabled as connected_enabled
    if connected_enabled():
        for name in ('project-v21','arrangement-v21','instrument-v21'):
            result[name] = {'id':document(name)['$id'],'command':f'balag schema {name} --json'}
    from .source22 import enabled as physical_enabled
    if physical_enabled():
        for name in ('project-v22','arrangement-v22','instrument-v22'):
            result[name] = {'id':document(name)['$id'],'command':f'balag schema {name} --json'}
    from .source23 import enabled as studio_enabled
    if studio_enabled():
        for name in ('project-v23','arrangement-v23','instrument-v23'):
            result[name] = {'id':document(name)['$id'],'command':f'balag schema {name} --json'}
    return result


def validate(data, name, label=None):
    """Validate structure without loading any numerical/audio dependencies."""
    from jsonschema import Draft202012Validator

    try:
        json.dumps(data, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise BalagError(
            f"{label or name}: source values must be finite JSON-compatible values."
        ) from exc
    schema = document(name) if name in ('circuit-native-v2', 'circuit-oscillator', 'circuit-vca', 'circuit-envelope', 'circuit-instrument-v19', 'circuit-component-variation', 'circuit-instrument-v20') or name.endswith(('-v15', '-v16', '-v17', '-v18', '-v19', '-v20', '-v21', '-v22', '-v23')) else _documents()[name]
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: (list(map(str, e.path)), e.message))
    if errors:
        error = errors[0]
        # Prefer the deepest actionable branch error over a whole-object oneOf message.
        contexts = list(error.context)
        if contexts:
            error = max(contexts, key=lambda e: len(e.absolute_path))
        raise BalagError(f"{label or name}: {error.json_path}: {error.message}")
