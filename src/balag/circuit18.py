"""Opt-in ladder source candidate; full Phase2 acceptance is separate."""
import copy
import json
import math
import struct

from . import circuit17 as previous
from .errors import BalagError

ENABLED = True
MODEL = 'transistor_ladder_v1'
CONTROLS = {'cutoff_hz': (20, 5000, 'hz'), 'feedback': (0, 5, 'dimensionless'),
    'input_drive': (0, 8, 'dimensionless'), 'output_gain': (0, 4, 'dimensionless')}
OUTPUTS = {'lowpass6': 0, 'lowpass12': 1, 'lowpass18': 2, 'lowpass24': 3}


def enabled():
    return ENABLED


def native_control(value, low, high):
    """Encode validated signed intervals inward, without changing source bounds."""
    from .project import number
    number(value, 'ladder native control', low, high)
    bits = struct.unpack('>I', struct.pack('>f', value))[0]
    result = struct.unpack('>f', struct.pack('>I', bits))[0]
    if result < low:
        bits = 1 if result == 0 else bits+(-1 if result < 0 else 1)
    elif result > high:
        bits = 0x80000001 if result == 0 else bits+(1 if result < 0 else -1)
    result = struct.unpack('>f', struct.pack('>I', bits))[0]
    if not low <= result <= high:
        raise BalagError('Ladder interval has no supported binary32 control value.')
    return result


def processor_schema():
    from .schemas import DRAFT, ID, _number, _object
    ref = {'type': 'string', 'pattern': r'^\$param:[a-z][a-z0-9_-]{0,47}$'}
    properties = {'id': ID, 'kind': {'const': 'circuit_ladder'}, 'model': {'const': MODEL},
        'output': {'enum': list(OUTPUTS)}, 'dc_gain_compensation': {'type': 'boolean'},
        'state': {'const': 'per_note_initial'}, 'control_reconstruction': {'const': 'zoh'},
        'initial_voltages_v': {'type': 'array', 'minItems': 4, 'maxItems': 4, 'items': _number(-.1, .1)}}
    properties.update({key: {'oneOf': [_number(low, high), copy.deepcopy(ref)]}
        for key, (low, high, _) in CONTROLS.items()})
    properties.update({key: _number(low, high) for key, (low, high) in previous.PHYSICAL.items()})
    result = _object(properties, properties)
    result.update({'$schema': DRAFT, '$id': 'urn:balag:schema:circuit-ladder:1',
        '$comment': 'Opt-in source18; physical four-stage taps share feedback. Registered native artifacts and a matching worker are required.'})
    return result


def document(name):
    if name not in ('project-v18', 'arrangement-v18', 'instrument-v18'):
        raise BalagError('Unknown source18 document.')
    result = previous.document(name.replace('-v18', '-v17'))
    if name == 'project-v18':
        result['properties']['schema_version']['const'] = 18
    if name == 'instrument-v18':
        processor = processor_schema()
        for key in ('$schema', '$id', '$comment'):
            processor.pop(key)
        for body in result['oneOf']:
            body['properties']['wave_processors']['items']['oneOf'].append(copy.deepcopy(processor))
    result.update({'$id': 'urn:balag:schema:'+name.replace('-v18', ':18'),
        'title': 'balag '+name.replace('-v18', ' v18'),
        '$comment': 'Explicit source18 with registered native dependencies; qualification evidence is indexed separately.'})
    return result


def processors(patch):
    return [row for row in patch.get('wave_processors', []) if row['kind'] == 'circuit_ladder']


def validate_instrument(patch, label, *, sample_rate=48000, _used_parameters=()):
    from .schemas import _instrument_schema_error
    from .instrument_controls import validate_controls
    from .sampler16 import validate_instrument as base_validate
    from .project import number
    previous._finite(patch)
    error = _instrument_schema_error(patch, document, 'instrument-v18')
    if error:
        raise BalagError('Source18 instrument: '+error.message[:500])
    ladder, ota = processors(patch), previous.processors(patch)
    if not ladder:
        return previous.validate_instrument(patch, label, sample_rate=sample_rate, _used_parameters=_used_parameters)
    ids = [row['id'] for row in patch['wave_processors']]
    if len(ids) != len(set(ids)):
        raise BalagError('All ordered wave/circuit processor IDs must be unique.')
    quality = patch.get('quality', {})
    if (quality.get('circuit_preset') not in previous.PRESETS
            or quality.get('oversample') != previous.PRESETS[quality['circuit_preset']]):
        raise BalagError('Circuit quality needs an explicit matching preset/oversample: draft1, balanced2, studio4.')
    if type(sample_rate) is not int:
        raise BalagError('Circuit sample_rate must be an integer.')
    rate = number(sample_rate, 'circuit project sample_rate', 8000, 96000)*quality['oversample']
    if 'multisample' in patch and any('release_samples' in z for z in patch['multisample']['zones']):
        raise BalagError('Circuit source18 does not support separate multisample release voices.')
    used, reference = validate_controls(patch, label, set(_used_parameters))
    for rows, controls in ((ladder, CONTROLS), (ota, previous.CONTROLS)):
        for row in rows:
            for key, (low, high, unit) in controls.items():
                maximum = reference(row[key], unit, low, high, 'circuit '+key)
                if key == 'cutoff_hz' and maximum > .45*rate:
                    raise BalagError('Circuit cutoff/range exceeds processing Nyquist; raise quality or lower cutoff.')
            scale = 2*1.380649e-23*row['temperature_k']/1.602176634e-19
            if row['kind'] == 'circuit_svf':
                scale /= row['input_attenuation']
                if not .01 <= scale <= 10:
                    raise BalagError('Derived circuit voltage scale must be within0.01..10V; no clipping is applied.')
            elif not .04 <= scale <= .065:
                raise BalagError('Ladder physical transistor voltage scale is outside its native domain.')
    base = copy.deepcopy(patch)
    base['wave_processors'] = [p for p in base['wave_processors'] if p['kind'] not in ('circuit_svf', 'circuit_ladder')]
    if not base['wave_processors']:
        base.pop('wave_processors')
    base['quality'].pop('circuit_preset')
    base_validate(base, label, _used_parameters=used)


def describe(patch, *, sample_rate=48000, _used_parameters=()):
    from .project import digest
    validate_instrument(patch, 'ladder inspection', sample_rate=sample_rate, _used_parameters=_used_parameters)
    rows = []
    for row in previous.processors(patch):
        controls = {}
        for key, (low, high, unit) in previous.CONTROLS.items():
            value = row[key]
            spec = patch['parameters'][value.removeprefix('$param:')] if isinstance(value, str) else None
            controls[key] = ({'reference': value, **spec} if spec else
                {'default': value, 'min': value, 'max': value, 'unit': unit})
            if key == 'cutoff_hz':
                high = min(high, .45*sample_rate*patch['quality']['oversample'])
            controls[key]['native_float32'] = {name: previous.native_control(controls[key][name], low, high)
                for name in ('default', 'min', 'max')}
        vt = 1.380649e-23*row['temperature_k']/1.602176634e-19
        scale = 2*vt/row['input_attenuation']
        rows.append({'id': row['id'], 'model': previous.MODEL, 'output': row['output'],
            'controls': controls, 'physical': {key: row[key] for key in previous.PHYSICAL},
            'resolved': {'thermal_voltage_v': vt, 'voltage_scale_v': scale,
                'native_voltage_scale_float32_v': previous.native_control(scale, .01, 10),
                'nominal_tail_current_a': 2*math.pi*controls['cutoff_hz']['default']*row['capacitance_f']*scale},
            'state': 'Independent zero-initialized per-note/per-channel state; held notes retain state.',
            'lifetime': 'Existing voice amplitude-envelope lifetime; no extra autonomous filter tail.',
            'control_reconstruction': 'ZOH at processing-block boundaries; sample-wise implicit root solve.',
            'failure': 'Invalid input or unconverged solve latches an error; no reset, clipping or fallback.'})
    for row in processors(patch):
        controls = {}
        for key, (low, high, unit) in CONTROLS.items():
            value = row[key]
            spec = patch['parameters'][value.removeprefix('$param:')] if isinstance(value, str) else None
            controls[key] = ({'reference': value, **spec} if spec else
                {'default': value, 'min': value, 'max': value, 'unit': unit})
            if key == 'cutoff_hz':
                high = min(high, .45*sample_rate*patch['quality']['oversample'])
            controls[key]['native_float32'] = {name: native_control(controls[key][name], low, high)
                for name in ('default', 'min', 'max')}
        vt = 1.380649e-23*row['temperature_k']/1.602176634e-19
        rows.append({'id': row['id'], 'model': MODEL, 'output': row['output'],
            'controls': controls, 'physical': {key: row[key] for key in previous.PHYSICAL},
            'initial_voltages_v': list(row['initial_voltages_v']),
            'native_initial_voltages_float32_v': [native_control(v, -.1, .1) for v in row['initial_voltages_v']],
            'resolved': {'thermal_voltage_v': vt, 'voltage_scale_v': 2*vt,
                'native_voltage_scale_float32_v': native_control(2*vt, .04, .065),
                'nominal_tail_current_a': 8*math.pi*row['capacitance_f']*vt*controls['cutoff_hz']['default'],
                'input_v_per_digital_unit_before_drive': row['input_volts_per_fs']*row['input_attenuation'],
                'dc_feedback_gain': 1/(1+controls['feedback']['default']),
                'dc_gain_compensation': row['dc_gain_compensation'],
                'default_compensation_multiplier': (1+controls['feedback']['default']) if row['dc_gain_compensation'] else 1},
            'state': 'Four independent initial capacitor voltages per note and channel; held notes retain state.',
            'startup': 'First native sample equals declared encoded initial voltages; input/control0 prepares the next trapezoidal memory.',
            'lifetime': 'Existing amplitude-envelope lifetime; no autonomous filter tail.',
            'cutoff': 'Natural frequency of one unloaded small-signal stage; not the complete ladder3dB cutoff.',
            'control_reconstruction': 'ZOH at processing-block boundaries; implicit feedback is solved each sample.',
            'failure': 'Bounded48root evaluations/799search evaluations; residual1e-10V. Failure preserves state and latches error; no fallback.'})
    positions = {row['id']: i for i, row in enumerate(patch.get('wave_processors', []))}
    rows.sort(key=lambda row: positions[row['id']])
    return {'contract': 'circuit-instrument-v2', 'id': digest(patch), 'source18_enabled': enabled(),
        'sample_rate': sample_rate, 'quality': copy.deepcopy(patch.get('quality', {})),
        'processors': rows, 'ota_processors': [r['id'] for r in previous.processors(patch)],
        'scope': 'Staged source/physical inspection only; no actual host/load, audio quality or Phase2 acceptance.'}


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
