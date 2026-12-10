"""Opt-in backend-neutral circuit source/inspection; no DSP or native loading."""
import copy
import json
import math
import struct

from .errors import BalagError

ENABLED = True
CONTRACT = 'circuit-instrument-v1'
MODEL = 'ota_svf_v1'
PRESETS = {'draft': 1, 'balanced': 2, 'studio': 4}
CONTROLS = {
    'cutoff_hz': (20, 5000, 'hz'),
    'damping': (.1, 1.95, 'dimensionless'),
    'input_drive': (0, 8, 'dimensionless'),
    'output_gain': (0, 4, 'dimensionless'),
}
PHYSICAL = {
    'input_volts_per_fs': (.001, 10),
    'temperature_k': (250, 350),
    'input_attenuation': (.001, 1),
    'capacitance_f': (1e-10, 1e-6),
}


def enabled():
    return ENABLED


def native_control(value, low, high):
    """Nearest binary32 INSIDE a validated physical interval, including endpoints.

    For example 1.95 would round above the kernel's double upper bound. The
    effective maximum is one float32 step inward, exposed in inspection. Invalid
    source values are rejected, never legalized by this representation rule.
    All current circuit controls have nonnegative physical domains.
    """
    from .project import number
    number(value, 'circuit native control', low, high)
    bits = struct.unpack('>I', struct.pack('>f', value))[0]
    result = struct.unpack('>f', struct.pack('>I', bits))[0]
    if result < low:
        result = struct.unpack('>f', struct.pack('>I', bits + 1))[0]
    elif result > high:
        result = struct.unpack('>f', struct.pack('>I', bits - 1))[0]
    if not low <= result <= high:
        raise BalagError('Circuit interval has no supported binary32 control value.')
    return result


def processor_schema():
    from .schemas import DRAFT, ID, _number, _object
    ref = {'type': 'string', 'pattern': r'^\$param:[a-z][a-z0-9_-]{0,47}$'}
    properties = {'id': ID, 'kind': {'const': 'circuit_svf'}, 'model': {'const': MODEL},
        'output': {'enum': ['lowpass', 'bandpass', 'highpass']},
        'state': {'const': 'per_note_zero'}, 'control_reconstruction': {'const': 'zoh'}}
    properties.update({key: {'oneOf': [_number(low, high), copy.deepcopy(ref)]}
        for key, (low, high, _) in CONTROLS.items()})
    properties.update({key: _number(low, high) for key, (low, high) in PHYSICAL.items()})
    result = _object(properties, properties)
    result.update({'$schema': DRAFT, '$id': 'urn:balag:schema:circuit:1',
        'title': 'balag circuit processor v1',
        '$comment': 'Opt-in source17. Rendering requires an explicit registered native dependency and matching worker host.'})
    return result


def document(name):
    from .sampler16 import document as previous
    if name not in ('project-v17', 'arrangement-v17', 'instrument-v17'):
        raise BalagError('Unknown source17 document.')
    result = previous(name.replace('-v17', '-v16'))
    if name == 'project-v17':
        result['properties']['schema_version']['const'] = 17
    if name == 'instrument-v17':
        processor = processor_schema()
        for key in ('$schema', '$id', 'title', '$comment'):
            processor.pop(key)
        for body in result['oneOf']:
            wave = copy.deepcopy(body['properties']['wave_processors'])
            wave['items']['oneOf'].append(copy.deepcopy(processor))
            body['properties']['wave_processors'] = wave
            quality = copy.deepcopy(body['properties']['quality'])
            quality['properties']['circuit_preset'] = {'enum': list(PRESETS)}
            body['properties']['quality'] = quality
    result.update({'$id': 'urn:balag:schema:' + name.replace('-v17', ':17'),
        'title': 'balag staged ' + name.replace('-v17', ' v17'),
        '$comment': 'Staged source17 contract; loader enablement is a separate acceptance gate.'})
    return result


def processors(patch):
    return [row for row in patch.get('wave_processors', []) if row['kind'] == 'circuit_svf']


def _finite(value):
    try:
        json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise BalagError('Circuit source must contain finite, bounded JSON-compatible values.') from None


def validate_instrument(patch, label, *, sample_rate=48000, _used_parameters=()):
    from .schemas import _instrument_schema_error
    from .instrument_controls import validate_controls
    from .sampler16 import validate_instrument as previous
    from .project import number
    _finite(patch)
    error = _instrument_schema_error(patch, document, 'instrument-v17')
    if error:
        raise BalagError('Source17 instrument: ' + error.message[:500])
    rows = processors(patch)
    if not rows:
        if 'circuit_preset' in patch.get('quality', {}):
            raise BalagError('A circuit quality preset requires a circuit processor.')
        return previous(patch, label, _used_parameters=_used_parameters)
    ids = [row['id'] for row in patch['wave_processors']]
    if len(ids) != len(set(ids)):
        raise BalagError('All ordered wave/circuit processor IDs must be unique.')
    quality = patch.get('quality', {})
    if quality.get('circuit_preset') not in PRESETS or quality.get('oversample') != PRESETS[quality['circuit_preset']]:
        raise BalagError('Circuit quality needs an explicit matching preset/oversample: draft1, balanced2, studio4.')
    if type(sample_rate) is not int:
        raise BalagError('Circuit sample_rate must be an integer.')
    rate = number(sample_rate, 'circuit project sample_rate', 8000, 96000) * quality['oversample']
    if 'multisample' in patch:
        # Body and release are separate Synths in source16. Do not pretend
        # that body circuit state is shared by its separately scheduled release.
        if any('release_samples' in zone for zone in patch['multisample']['zones']):
            raise BalagError('Circuit source17 does not yet support separate multisample release voices.')
    used, reference = validate_controls(patch, label, set(_used_parameters))
    for row in rows:
        for key, (low, high, unit) in CONTROLS.items():
            maximum = reference(row[key], unit, low, high, 'circuit ' + key)
            if key == 'cutoff_hz' and maximum > rate * .45:
                raise BalagError('Circuit cutoff/range exceeds processing Nyquist; raise quality or lower cutoff.')
        scale = 2 * 1.380649e-23 * row['temperature_k'] / 1.602176634e-19 / row['input_attenuation']
        if not .01 <= scale <= 10:
            raise BalagError('Derived circuit voltage scale must be within0.01..10V; no clipping is applied.')
    base = copy.deepcopy(patch)
    base['wave_processors'] = [p for p in base['wave_processors'] if p['kind'] != 'circuit_svf']
    if not base['wave_processors']:
        base.pop('wave_processors')
    base['quality'].pop('circuit_preset')
    previous(base, label, _used_parameters=used)


def describe(patch, *, sample_rate=48000):
    """Bounded caller handles framing; resolved defaults/ranges stay source truth."""
    from .project import digest
    validate_instrument(patch, 'circuit inspection', sample_rate=sample_rate)
    result = []
    for row in processors(patch):
        controls = {}
        for key in CONTROLS:
            value = row[key]
            bounds = patch['parameters'][value.removeprefix('$param:')] if isinstance(value, str) else None
            controls[key] = ({'reference': value, **bounds} if bounds else
                {'default': value, 'min': value, 'max': value, 'unit': CONTROLS[key][2]})
            low, high, _ = CONTROLS[key]
            if key == 'cutoff_hz':
                high = min(high, .45 * sample_rate * patch['quality']['oversample'])
            controls[key]['native_float32'] = {name: native_control(controls[key][name], low, high)
                for name in ('default', 'min', 'max')}
        vt = 1.380649e-23 * row['temperature_k'] / 1.602176634e-19
        scale = 2 * vt / row['input_attenuation']
        result.append({'id': row['id'], 'model': MODEL, 'output': row['output'],
            'controls': controls, 'physical': {key: row[key] for key in PHYSICAL},
            'resolved': {'thermal_voltage_v': vt, 'voltage_scale_v': scale,
                'native_voltage_scale_float32_v': native_control(scale, .01, 10),
                'nominal_tail_current_a': 2 * math.pi * controls['cutoff_hz']['default'] * row['capacitance_f'] * scale},
            'state': 'Independent zero-initialized per-note/per-channel state; held notes retain state.',
            'lifetime': 'Existing voice amplitude-envelope lifetime; no extra autonomous filter tail.',
            'control_reconstruction': 'ZOH at processing-block boundaries, independent of sample-wise root solve.',
            'failure': 'Invalid input or unconverged solve latches an error; no reset, clipping or stock-filter fallback.'})
    return {'contract': CONTRACT, 'id': digest(patch), 'source17_enabled': enabled(),
        'sample_rate': sample_rate, 'quality': copy.deepcopy(patch.get('quality', {})),
        'processors': result, 'scope': 'Source/physical-control inspection only. No native build/load, audio, alias validation or hearing judgment.'}


def inspect(path, *, sample_rate=48000, max_bytes=12000):
    import tomllib
    from .bounded_io import read_regular
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 65536:
        raise BalagError('Circuit max-bytes must be1024..65536.')
    try:
        patch = tomllib.loads(read_regular(path, 512 * 1024).decode())
    except (ValueError, UnicodeError, RecursionError):
        raise BalagError('Expected a bounded ordinary instrument TOML document.') from None
    result = describe(patch, sample_rate=sample_rate)
    raw = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    if len(raw) + 1 > max_bytes:
        raise BalagError('Circuit inspection exceeds max-bytes; request a larger budget.')
    return result
