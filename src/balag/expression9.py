"""Backend-neutral source-v9 envelopes, expression and modulation contracts."""
import copy
import math

from .errors import BalagError

CONTRACT = 'expressive-controls-v1'
BUILTINS = {'$amplitude': {'min': 0, 'max': 4, 'unit': 'dimensionless', 'default': 1},
            '$pitch_semitones': {'min': -48, 'max': 48, 'unit': 'semitones', 'default': 0}}


def add_schemas(result):
    from .schemas import ID, _number as n, _object as obj
    segments = obj({'type': {'const': 'segments'}, 'levels': {'type': 'array', 'minItems': 2,
        'maxItems': 17, 'items': n(0, 1)}, 'seconds': {'type': 'array', 'minItems': 1,
        'maxItems': 16, 'items': n(0.0001, 32)}, 'curves': {'type': 'array', 'minItems': 1,
        'maxItems': 16, 'items': {'oneOf': [{'const': 'linear'}, n(-12, 12)]}},
        'gate': {'enum': ['one_shot', 'note']}, 'sustain_node': n(1, 15, integer=True)},
        ['type', 'levels', 'seconds', 'curves', 'gate'])
    ref = obj({'type': {'const': 'reference'}, 'name': ID}, ['type', 'name'])
    graph, sample = copy.deepcopy(result['instrument-v8']['oneOf'])
    for item in (graph, sample):
        item['properties']['envelope']['oneOf'] += [copy.deepcopy(segments), copy.deepcopy(ref)]
        item['properties']['envelopes'] = {'type': 'object', 'maxProperties': 16,
            'propertyNames': ID, 'additionalProperties': copy.deepcopy(segments)}
    common = {'time_origin': {'enum': ['note', 'project']}, 'rate_hz': n(0.01, 100),
        'period_beats': n(0.015625, 256), 'phase_cycles': n(0, 1),
        'delay_seconds': n(0, 32), 'fade_seconds': n(0, 32)}
    waves = []
    for shape in ('sine', 'triangle', 'ramp', 'square', 'step', 'sample_hold', 'random_linear'):
        props = {**common, 'shape': {'const': shape}}
        required = ['shape', 'time_origin']
        if shape == 'step':
            props['values'] = {'type': 'array', 'minItems': 1, 'maxItems': 64, 'items': n(-1, 1)}
            required += ['values']
        if shape in ('sample_hold', 'random_linear'):
            props['seed'] = n(0, 65535, integer=True)
            required += ['seed']
        waves.append(obj(props, required))
    waves += [obj({'shape': {'const': 'envelope'}, 'envelope': ID,
                   'time_origin': {'enum': ['note', 'project']}}, ['shape', 'envelope', 'time_origin']),
        obj({'shape': {'const': 'touch'}, 'curve': n(0.125, 8)}, ['shape']),
        obj({'shape': {'const': 'key'}, 'center_midi': n(0, 127),
             'span_semitones': n(1, 127)}, ['shape', 'center_midi', 'span_semitones'])]
    graph['properties']['modulators'] = {'type': 'object', 'maxProperties': 16,
        'propertyNames': ID, 'additionalProperties': {'oneOf': waves}}
    parameter_ref = {'type': 'string', 'pattern': r'^\$param:[a-z][a-z0-9_-]{0,47}$'}
    graph['properties']['modulation_routes'] = {'type': 'array', 'maxItems': 32,
        'items': obj({'id': ID, 'source': ID, 'target': {'oneOf': [ID, {'enum': list(BUILTINS)}]},
            'mode': {'enum': ['add', 'multiply']},
            'amount': {'oneOf': [n(-96000, 96000), parameter_ref]},
            'offset': {'oneOf': [n(-96000, 96000), parameter_ref]}},
            ['id', 'source', 'target', 'mode', 'amount'])}
    graph['properties']['macros'] = {'type': 'object', 'maxProperties': 16,
        'propertyNames': ID, 'additionalProperties': obj({'routes': {'type': 'array',
            'minItems': 1, 'maxItems': 16, 'items': obj({'target': ID,
                'minimum': n(-96000, 96000), 'maximum': n(-96000, 96000)},
                ['target', 'minimum', 'maximum'])}}, ['routes'])}
    graph['properties']['parameters']['additionalProperties']['properties']['unit']['enum'] += ['semitones']
    config = copy.deepcopy(result['project-v8'])
    config['properties']['schema_version']['const'] = 9
    arrangement = copy.deepcopy(result['arrangement-v8'])
    track = arrangement['properties']['tracks']['items']['properties']
    track['touch'] = n(0, 1)
    track['regions']['items']['properties']['touch'] = n(0, 1)
    result.update({'project-v9': config, 'instrument-v9': {'oneOf': [graph, sample]},
                   'arrangement-v9': arrangement})


def amplitude_envelope(patch):
    value = patch['envelope']
    return patch.get('envelopes', {}).get(value.get('name')) if value.get('type') == 'reference' else value


def gated(patch):
    value = amplitude_envelope(patch)
    return value.get('type') in ('adsr', 'circuit_rc') or value.get('type') == 'segments' and value['gate'] == 'note'


def release_seconds(envelope):
    if envelope.get('type') == 'circuit_rc':
        from .circuit19 import release_bound
        return release_bound(envelope)
    return sum(envelope['seconds'][envelope['sustain_node']:])


def validate_instrument(data, label, *, schema_name='instrument-v9', base_validator=None, _used_parameters=()):
    from .project import number, validate_instrument as legacy_validate
    from .schemas import validate
    from .automation8 import onset_only_parameters
    validate(data, schema_name, label)
    for name, env in data.get('envelopes', {}).items():
        _validate_envelope(env, name)
    amplitude = amplitude_envelope(data)
    if amplitude is None:
        raise BalagError('Amplitude envelope names an unknown reusable envelope.')
    if amplitude.get('type') == 'segments':
        _validate_envelope(amplitude, 'amplitude')
        if amplitude['levels'][0] != 0 or amplitude['levels'][-1] != 0:
            raise BalagError('Amplitude segment envelopes must start and finish at zero.')
    base = copy.deepcopy(data)
    for name in ('envelopes', 'modulators', 'modulation_routes', 'macros'):
        base.pop(name, None)
    if amplitude.get('type') == 'segments':
        base['envelope'] = {'attack': 0.001, 'decay': 0.1}
    else:
        base['envelope'] = copy.deepcopy(amplitude)
    # Legacy validation still checks graph units/dependencies. Extra parameters
    # are consumed by explicit v9 macro/route expressions, not dummy graph nodes.
    used = set(data.get('macros', {})) | set(_used_parameters)
    for route in data.get('modulation_routes', []):
        for name in ('amount', 'offset'):
            if isinstance(route.get(name), str):
                used.add(route[name].removeprefix('$param:'))
    # Semitones are a new unit; the v8 graph validator never sees it as a v8 schema.
    if base_validator is None:
        for spec in base.get('parameters', {}).values():
            if spec['unit'] == 'semitones':
                spec['unit'] = 'dimensionless'
        legacy_validate(base, label, 8, _used_parameters=used)
    else:
        base_validator(base, label, used)
    parameters = data.get('parameters', {})
    sources, macros = data.get('modulators', {}), data.get('macros', {})
    mapped = set()
    for name, macro in macros.items():
        if name not in parameters or parameters[name]['min'] == parameters[name]['max']:
            raise BalagError('A macro must name a declared parameter with a nonzero range.')
        for route in macro['routes']:
            target = route['target']
            if target not in parameters or target in macros or target in mapped:
                raise BalagError('Macro targets must be known, unique non-macro parameters; cycles are forbidden.')
            mapped.add(target)
            for key in ('minimum', 'maximum'):
                number(route[key], 'macro ' + key, parameters[target]['min'], parameters[target]['max'])
    for name, source in sources.items():
        shape = source['shape']
        if shape == 'envelope':
            env = data.get('envelopes', {}).get(source['envelope'])
            if env is None:
                raise BalagError('Modulation names an unknown reusable envelope.')
            if source['time_origin'] == 'project' and env['gate'] != 'one_shot':
                raise BalagError('Project-time envelopes must be one_shot; a project has no note gate.')
            if env['gate'] == 'note' and not gated(data):
                raise BalagError('A note-gated timbre envelope requires a note-gated amplitude envelope.')
        elif shape not in ('touch', 'key'):
            if ('rate_hz' in source) == ('period_beats' in source):
                raise BalagError('Modulators need exactly one of rate_hz or period_beats.')
    captured = onset_only_parameters(base)
    if mapped & captured:
        raise BalagError('A macro cannot override an onset-captured envelope parameter.')
    ids = set()
    frequency_dependencies = {'$frequency': True}
    frequency_captured = False
    for node in data.get('nodes', []):
        depends = any(isinstance(value, str) and frequency_dependencies.get(value, False)
                      for key, value in node.items() if key not in ('id', 'op'))
        frequency_dependencies[node['id']] = depends
        if node['op'] == 'pitch_envelope' and depends:
            frequency_captured = True
    for route in data.get('modulation_routes', []):
        target = route['target']
        if route['id'] in ids or route['source'] not in sources:
            raise BalagError('Modulation route IDs must be unique and sources must exist.')
        ids.add(route['id'])
        spec = BUILTINS.get(target, parameters.get(target))
        if spec is None or target in macros or target in captured:
            raise BalagError('Modulation targets must be eligible parameters or explicit voice builtins.')
        if target == '$pitch_semitones' and frequency_captured:
            raise BalagError('Pitch modulation cannot drive an onset-captured pitch-envelope input.')
        unit = spec['unit'] if route['mode'] == 'add' else 'dimensionless'
        for field in ('amount', 'offset'):
            value = route.get(field, 0 if route['mode'] == 'add' else 1)
            if isinstance(value, str):
                ref = parameters.get(value.removeprefix('$param:'))
                if ref is None or ref['unit'] != unit:
                    raise BalagError('Modulation amount/offset references must use the route unit: ' + unit)
    if len(mapped) > 64:
        raise BalagError('Macro expansion exceeds 64 targets.')


def _validate_envelope(env, name):
    count = len(env['seconds'])
    if len(env['levels']) != count + 1 or len(env['curves']) != count or sum(env['seconds']) > 64:
        raise BalagError(name + ': require one more level than durations, one curve per segment and at most 64 seconds.')
    if env['gate'] == 'note':
        if 'sustain_node' not in env or not 1 <= env['sustain_node'] < count:
            raise BalagError(name + ': note-gated envelope needs an interior sustain_node.')
    elif 'sustain_node' in env:
        raise BalagError(name + ': one_shot envelopes cannot contain a sustain node.')


def specs(patch, tempo):
    parameters = patch.get('parameters', {})
    return {'contract': CONTRACT, 'amplitude_envelope': copy.deepcopy(amplitude_envelope(patch)),
        'envelopes': copy.deepcopy(patch.get('envelopes', {})),
        'sources': {name: {**source, **({'rate_hz': tempo / 60 / source['period_beats']}
            if 'period_beats' in source else {}),
            'rate_semantics': ('steps_per_second' if source['shape'] in ('step', 'sample_hold', 'random_linear')
                               else 'not_applicable' if source['shape'] in ('key', 'touch', 'envelope')
                               else 'cycles_per_second')}
            for name, source in patch.get('modulators', {}).items()},
        'routes': [{**route, 'offset': route.get('offset', 0 if route['mode'] == 'add' else 1),
            'unit': (BUILTINS.get(route['target'], parameters.get(route['target']))['unit']
                     if route['mode'] == 'add' else 'dimensionless')}
            for route in patch.get('modulation_routes', [])],
        'macros': {name: {'from': [parameters[name]['min'], parameters[name]['max']],
            'unit': parameters[name]['unit'], 'routes': [{**route,
                'unit': parameters[route['target']]['unit']} for route in macro['routes']]}
            for name, macro in patch.get('macros', {}).items()},
        'order': ['onset_or_project_parameter_base', 'legacy_sine_routes_clamp_each',
                  'macro_overrides', 'ordered_v9_add_or_multiply', 'clamp_each_target_once'],
        'touch': 'dimensionless 0..1 performance control; no implicit gain change',
        'timing': {'quantum_frames': 64, 'origin': 'selected per source; full processing before crop'},
        'random': 'stateless seeded counter hashing; note reset repeats the declared stream; project origin shares its clock',
        'release': 'note gate captures current level, then follows segments after sustain_node'}


def envelope_at(env, seconds, *, gate_seconds=None):
    """Scalar source reference for numeric curves and release capture; no DSP."""
    levels, durations = env['levels'], env['seconds']
    def run(start, times, ends, curves, elapsed):
        value = start
        for duration, end, curve in zip(times, ends, curves):
            if elapsed <= duration:
                fraction = max(0, elapsed) / duration
                c = 0 if curve == 'linear' else curve
                shape = fraction if abs(c) < 1e-8 else math.expm1(c * fraction) / math.expm1(c)
                return value + (end - value) * shape
            elapsed -= duration
            value = end
        return value
    if env['gate'] == 'note':
        sustain = env['sustain_node']
        if gate_seconds is not None and seconds >= gate_seconds:
            captured = run(levels[0], durations[:sustain], levels[1:sustain + 1], env['curves'][:sustain], gate_seconds)
            return run(captured, durations[sustain:], levels[sustain + 1:], env['curves'][sustain:], seconds - gate_seconds)
        return run(levels[0], durations[:sustain], levels[1:sustain + 1], env['curves'][:sustain], seconds)
    return run(levels[0], durations, levels[1:], env['curves'], seconds)
