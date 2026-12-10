"""Staged, backend-neutral circuit oscillator/VCA/RC source; never executes DSP."""
import copy
import json
import math

from . import circuit17, circuit18
from .errors import BalagError

ENABLED = True
OSCILLATOR = 'relaxation_oscillator_v1'
VCA = 'differential_vca_v1'
ENVELOPE = 'rc_envelope_v1'
MODELS = (OSCILLATOR, VCA, ENVELOPE)
VCA_CONTROLS = {'input_drive': (0, 8, 'dimensionless'), 'output_gain': (0, 4, 'dimensionless')}


def enabled():
    return ENABLED


def _control(low, high, *, frequency=False, envelope=False):
    from .schemas import _number
    pattern = r'^\$param:[a-z][a-z0-9_-]{0,47}$'
    alternatives = [_number(low, high), {'type': 'string', 'pattern': pattern}]
    if frequency:
        alternatives.append({'const': '$frequency'})
    if envelope:
        alternatives.append({'const': '$envelope_v'})
    return {'oneOf': alternatives}


def oscillator_schema():
    from .schemas import DRAFT, ID, _number, _object
    props = {'id': ID, 'op': {'const': 'circuit_oscillator'}, 'model': {'const': OSCILLATOR},
        'frequency': _control(20.1, 7900, frequency=True), 'duty': _control(.06, .94),
        'capacitance_f': _number(1.1e-10, 9e-7), 'threshold_v': _number(.11, 4.9),
        'initial_voltage_v': _number(-4.9, 4.9), 'initial_direction': {'enum': [-1, 1], 'type': 'integer'},
        'sync': {'oneOf': [_number(-1, 1), {'type': 'string', 'pattern': r'^[a-z][a-z0-9_-]{0,47}$'},
            {'type': 'string', 'pattern': r'^\$param:[a-z][a-z0-9_-]{0,47}$'}]},
        'sync_volts_per_fs': _number(.001, 10), 'output': {'enum': ['triangle', 'pulse']},
        'output_volts_per_fs': _number(.001, 10), 'output_gain': _control(0, 4),
        'state': {'const': 'per_note_initial'}, 'control_reconstruction': {'const': 'zoh'}}
    result = _object(props, props)
    result.update({'$schema': DRAFT, '$id': 'urn:balag:schema:circuit-oscillator:1'})
    return result


def vca_schema():
    from .schemas import DRAFT, ID, _number, _object
    props = {'id': ID, 'kind': {'const': 'circuit_vca'}, 'model': {'const': VCA},
        'control_voltage_v': _control(0, 5, envelope=True),
        'bias_resistance_ohm': _number(1e4, 1e7), 'load_resistance_ohm': _number(100, 1e6),
        'temperature_k': _number(250, 350), 'input_volts_per_fs': _number(.001, 10),
        'output_volts_per_fs': _number(.001, 10), 'input_attenuation': _number(.001, 1),
        'state': {'const': 'memoryless'}, 'control_reconstruction': {'const': 'zoh'}}
    props.update({k: _control(lo, hi) for k, (lo, hi, _) in VCA_CONTROLS.items()})
    result = _object(props, props)
    result.update({'$schema': DRAFT, '$id': 'urn:balag:schema:circuit-vca:1'})
    return result


def envelope_schema():
    from .schemas import DRAFT, _number, _object
    props = {'type': {'const': 'circuit_rc'}, 'model': {'const': ENVELOPE},
        'capacitance_f': _number(1e-8, 1e-4), 'supply_v': _number(.2, 5),
        'sustain_fraction': _number(0, .9), 'attack_trip_fraction': _number(.6, .98),
        'initial_voltage_v': _number(0, 5), 'done_voltage_v': _number(1e-7, .05),
        'retrigger': {'const': 'retain_charge'}, 'state': {'const': 'per_note_initial'},
        'control_reconstruction': {'const': 'zoh'}}
    props.update({name+'_resistance_ohm': _number(100, 1e7) for name in ('attack', 'decay', 'release')})
    result = _object(props, props)
    result.update({'$schema': DRAFT, '$id': 'urn:balag:schema:circuit-envelope:1'})
    return result


def _embedded(schema):
    return {k: v for k, v in schema.items() if k not in ('$schema', '$id')}


def document(name):
    if name not in ('project-v19', 'instrument-v19', 'arrangement-v19'):
        raise BalagError('Unknown source19 document.')
    result = circuit18.document(name.replace('-v19', '-v18'))
    if name == 'project-v19':
        result['properties']['schema_version']['const'] = 19
    if name == 'instrument-v19':
        result['oneOf'] = [copy.deepcopy(body) for body in result['oneOf']]
        for body in result['oneOf']:
            props = body['properties']
            if 'nodes' in props:
                props['nodes']['items']['oneOf'].append(_embedded(oscillator_schema()))
            props['wave_processors']['items']['oneOf'].append(_embedded(vca_schema()))
            props['envelope'] = {'oneOf': [props['envelope'], _embedded(envelope_schema())]}
            units = props.get('parameters', {}).get('additionalProperties', {}).get('properties', {}).get('unit')
            if units is not None:
                units['enum'].append('volts')
    result.update({'$id': 'urn:balag:schema:'+name.replace('-v19', ':19'),
        'title': 'balag staged '+name.replace('-v19', ' v19'),
        '$comment': 'Source19 staged; independent raw219 qualifies native units only. No public loader enablement or complete Phase3 claim.'})
    return result


def oscillators(patch):
    return [n for n in patch.get('nodes', []) if n['op'] == 'circuit_oscillator']


def processors(patch):
    return [p for p in patch.get('wave_processors', []) if p['kind'] == 'circuit_vca']


def physical_envelope(patch):
    return patch.get('envelope', {}).get('type') == 'circuit_rc'


def models(patch):
    return {*(n['model'] for n in oscillators(patch)), *(p['model'] for p in processors(patch)),
        *([ENVELOPE] if physical_envelope(patch) else [])}


def release_bound(envelope, *, sample_rate=8000, oversample=1):
    # The capacitor starts release at no more than supply. Include one sample
    # boundary plus one backend64-sample control block before FreeSelf observes it.
    return (envelope['release_resistance_ohm']*envelope['capacitance_f']
        *math.log(envelope['supply_v']/envelope['done_voltage_v'])*(1+1e-6)+65/(sample_rate*oversample))


def legacy_projection(patch):
    """Validation-only source18 view. Never replaces source or enters rendering."""
    base = copy.deepcopy(patch)
    if physical_envelope(base):
        base['envelope'] = {'type': 'adsr', 'attack': .001, 'decay': .01, 'sustain': .5, 'release': .01}
    for n in base.get('nodes', []):
        if n['op'] == 'circuit_oscillator':
            frequency, identifier = n['frequency'], n['id']
            n.clear()
            n.update(id=identifier, op='sine', frequency=frequency)
    base['wave_processors'] = [p for p in base.get('wave_processors', []) if p['kind'] != 'circuit_vca']
    if not base['wave_processors']:
        base.pop('wave_processors')
    if not (circuit17.processors(base) or circuit18.processors(base)):
        base.get('quality', {}).pop('circuit_preset', None)
    for spec in base.get('parameters', {}).values():
        if spec['unit'] == 'volts':
            spec['unit'] = 'dimensionless'
    return base


def oscillator_physical(node):
    encode = circuit18.native_control
    return {'capacitance': encode(node['capacitance_f'], 1.1e-10, 9e-7),
        'threshold': encode(node['threshold_v'], .11, 4.9),
        'initial': encode(node['initial_voltage_v'], -node['threshold_v'], node['threshold_v']),
        'sync_scale': encode(node['sync_volts_per_fs'], .001, 10),
        'output_scale': encode(node['output_volts_per_fs'], .001, 10)}


def envelope_physical(spec):
    encode = circuit18.native_control
    result = {'capacitance': encode(spec['capacitance_f'], 1e-8, 1e-4),
        'supply': encode(spec['supply_v'], .2, 5), 'sustain': encode(spec['sustain_fraction'], 0, .9),
        'trip': encode(spec['attack_trip_fraction'], .6, .98), 'done': encode(spec['done_voltage_v'], 1e-7, .05),
        'initial': encode(spec['initial_voltage_v'], 0, spec['supply_v'])}
    result.update({name: encode(spec[name+'_resistance_ohm'], 100, 1e7) for name in ('attack', 'decay', 'release')})
    if (result['sustain'] >= result['trip'] or result['initial'] > result['supply']
            or result['done'] > .01*result['supply']):
        raise BalagError('Encoded RC crossing/charge/done controls violate their physical bounds.')
    return result


def validate_instrument(patch, label, *, sample_rate=48000):
    from .schemas import _instrument_schema_error
    from .instrument_controls import validate_controls
    from .project import number
    circuit17._finite(patch)
    error = _instrument_schema_error(patch, document, 'instrument-v19')
    if error:
        raise BalagError('Source19 instrument: '+error.message[:500])
    new = models(patch)
    if not new:
        return circuit18.validate_instrument(patch, label, sample_rate=sample_rate)
    quality = patch.get('quality', {})
    if quality.get('circuit_preset') not in circuit17.PRESETS or quality.get('oversample') != circuit17.PRESETS[quality['circuit_preset']]:
        raise BalagError('Source19 circuits require matching explicit draft1/balanced2/studio4 quality.')
    if type(sample_rate) is not int:
        raise BalagError('Circuit sample_rate must be an integer.')
    rate = number(sample_rate, 'circuit sample rate', 8000, 96000)*quality['oversample']
    if 'multisample' in patch and any('release_samples' in z for z in patch['multisample']['zones']):
        raise BalagError('Circuit source19 does not support separate multisample release voices.')
    ids = [p['id'] for p in patch.get('wave_processors', [])]
    if len(ids) != len(set(ids)):
        raise BalagError('All ordered processor IDs must be unique.')
    used, reference = validate_controls(legacy_projection(patch), label, set())
    def ref(value, unit, low, high, context):
        # Validate original units, not the validation projection's unit aliases.
        if isinstance(value, str) and value.startswith('$param:'):
            spec = patch.get('parameters', {}).get(value.removeprefix('$param:'))
            if spec is None or spec['unit'] != unit:
                raise BalagError(context+': wrong or unknown parameter unit/ID.')
        return reference(value, 'dimensionless' if unit == 'volts' else unit, low, high, context)
    known = set()
    for node in patch.get('nodes', []):
        if node['op'] == 'circuit_oscillator':
            high = min(7900., .39*rate)
            if node['frequency'] != '$frequency':
                ref(node['frequency'], 'hz', 20.1, high, 'oscillator frequency')
            ref(node['duty'], 'dimensionless', .06, .94, 'oscillator duty')
            ref(node['output_gain'], 'dimensionless', 0, 4, 'oscillator output gain')
            sync = node['sync']
            if isinstance(sync, str) and not sync.startswith('$param:'):
                if sync not in known:
                    raise BalagError('Oscillator sync must refer to an earlier graph node; cycles and forward references are forbidden.')
            else:
                ref(sync, 'dimensionless', -1, 1, 'oscillator sync')
            if abs(node['initial_voltage_v']) > node['threshold_v']:
                raise BalagError('Initial oscillator charge exceeds its Schmitt thresholds.')
            physical = oscillator_physical(node)
            if abs(physical['initial']) > physical['threshold']:
                raise BalagError('Encoded initial oscillator charge exceeds its actual threshold.')
        known.add(node['id'])
    env = patch['envelope']
    if physical_envelope(patch):
        if not env['sustain_fraction'] < env['attack_trip_fraction']:
            raise BalagError('Envelope sustain must be below attack crossing threshold.')
        if env['initial_voltage_v'] > env['supply_v'] or env['done_voltage_v'] > .01*env['supply_v']:
            raise BalagError('Envelope charge/done threshold exceeds its supply bound.')
        for name in ('attack', 'decay', 'release'):
            number(env[name+'_resistance_ohm']*env['capacitance_f'], name+' RC time constant', 1.01e-5, 2)
        envelope_physical(env)
        if release_bound(env, sample_rate=sample_rate, oversample=quality['oversample']) > 16:
            raise BalagError('Circuit envelope release lifetime bound exceeds16seconds.')
        if not any(p['control_voltage_v'] == '$envelope_v' for p in processors(patch)):
            raise BalagError('Circuit RC voltage must actually control at least one circuit VCA.')
    for row in processors(patch):
        for name, (lo, hi, unit) in VCA_CONTROLS.items():
            ref(row[name], unit, lo, hi, 'VCA '+name)
        cv = row['control_voltage_v']
        if cv == '$envelope_v':
            if not physical_envelope(patch):
                raise BalagError('$envelope_v requires an actual circuit RC amplitude envelope.')
            maximum = env['supply_v']
        else:
            maximum = ref(cv, 'volts', 0, 5, 'VCA control voltage')
        if maximum/row['bias_resistance_ohm'] > .001 or maximum*row['load_resistance_ohm']/row['bias_resistance_ohm'] > 10:
            raise BalagError('VCA maximum bias exceeds its declared current/output compliance domain.')
    circuit18.validate_instrument(legacy_projection(patch), label, sample_rate=sample_rate, _used_parameters=used)


def describe(patch, *, sample_rate=48000):
    from .project import digest
    validate_instrument(patch, 'circuit voice inspection', sample_rate=sample_rate)
    quality = patch.get('quality', {})
    rate = sample_rate*quality.get('oversample', 1)
    rows = []
    for node in oscillators(patch):
        f = node['frequency']
        bounds = patch['parameters'][f.removeprefix('$param:')] if isinstance(f, str) and f.startswith('$param:') else None
        frequencies = ({k: bounds[k] for k in ('min', 'default', 'max')} if bounds else
            {'min': 20.1, 'max': min(7900, .39*rate), 'reference': '$frequency'} if f == '$frequency' else {'default': f, 'min': f, 'max': f})
        duty = node['duty']
        d = patch['parameters'][duty.removeprefix('$param:')]['default'] if isinstance(duty, str) else duty
        resolved = {'frequency_hz': frequencies, 'nominal_capacitance_f': node['capacitance_f'],
            'nominal_threshold_v': node['threshold_v'], 'duty_default': d,
            'native_float32_physical': oscillator_physical(node),
            'observation': 'Exact forward interval mean; aperture center +0.5processing samples; no fitted shift.',
            'current_mapping': 'Iup=2HC*f/D; Idown=2HC*f/(1-D); actual capacitor/comparator state persists between samples.',
            'register_guard': 'Out-of-domain dynamic pitch fails natively; no pitch clipping or hidden retuning.'}
        if 'default' in frequencies:
            resolved['up_current_a'] = 2*node['threshold_v']*node['capacitance_f']*frequencies['default']/d
            resolved['down_current_a'] = 2*node['threshold_v']*node['capacitance_f']*frequencies['default']/(1-d)
        rows.append({'id': node['id'], 'model': OSCILLATOR, 'source': copy.deepcopy(node), 'resolved': resolved})
    for row in processors(patch):
        cv = row['control_voltage_v']
        maximum = patch['envelope']['supply_v'] if cv == '$envelope_v' else patch['parameters'][cv.removeprefix('$param:')]['max'] if isinstance(cv, str) else cv
        rows.append({'id': row['id'], 'model': VCA, 'source': copy.deepcopy(row), 'resolved': {
            'thermal_voltage_v': 1.380649e-23*row['temperature_k']/1.602176634e-19,
            'maximum_tail_current_a': maximum/row['bias_resistance_ohm'],
            'maximum_output_voltage_v': maximum*row['load_resistance_ohm']/row['bias_resistance_ohm'],
            'transfer': 'Vout=Rload*(Vcontrol/Rbias)*tanh(Vin/(2VT)); ideal zero bias leakage is zero.'}})
    if physical_envelope(patch):
        env = patch['envelope']
        rows.append({'id': 'amplitude-envelope', 'model': ENVELOPE, 'source': copy.deepcopy(env), 'resolved': {
            'native_float32_physical': envelope_physical(env),
            'time_constants_s': {name: env[name+'_resistance_ohm']*env['capacitance_f'] for name in ('attack', 'decay', 'release')},
            'attack_crossing_from_initial_s': max(0, env['attack_resistance_ohm']*env['capacitance_f']*math.log((env['supply_v']-env['initial_voltage_v'])/(env['supply_v']*(1-env['attack_trip_fraction'])))) if env['initial_voltage_v'] < env['supply_v'] else 0,
            'release_lifetime_upper_bound_s': release_bound(env, sample_rate=sample_rate, oversample=quality['oversample']),
            'freeing': 'Released threshold never clamps charge; FreeSelf observes done at control block boundaries.'}})
    old = legacy_projection(patch)
    filters = circuit18.describe(old, sample_rate=sample_rate, _used_parameters=set(patch.get('parameters', {})))['processors'] if circuit17.processors(old) or circuit18.processors(old) else []
    return {'contract': 'circuit-instrument-v3', 'id': digest(patch), 'source19_enabled': enabled(),
        'sample_rate': sample_rate, 'quality': copy.deepcopy(quality), 'models': sorted(models(patch)|{r['model'] for r in filters}),
        'components': rows, 'filter_processors': filters,
        'scope': 'Source/physical inspection only; no native activation, audio, host compatibility or Phase3 acceptance.'}


def inspect(path, *, sample_rate=48000, max_bytes=12000):
    import tomllib
    from .bounded_io import read_regular
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 65536:
        raise BalagError('Circuit max-bytes must be1024..65536.')
    try:
        patch = tomllib.loads(read_regular(path, 512*1024).decode())
    except (ValueError, UnicodeError, RecursionError):
        raise BalagError('Expected a bounded ordinary instrument TOML document.') from None
    result = describe(patch, sample_rate=sample_rate)
    if len(json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode())+1 > max_bytes:
        raise BalagError('Circuit inspection exceeds max-bytes; request a larger budget.')
    return result
