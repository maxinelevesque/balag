"""Explicit source20 component/thermal source and bounded inspection contracts."""
import copy
import json

from . import circuit19, circuit_variation as variation
from .errors import BalagError

ENABLED = True


def enabled():
    return ENABLED


def document(name):
    if name not in ('project-v20','instrument-v20','arrangement-v20'):
        raise BalagError('Unknown source20 document')
    result = circuit19.document(name.replace('-v20','-v19'))
    if name == 'project-v20':
        result['properties']['schema_version']['const'] = 20
    if name == 'instrument-v20':
        for body in result['oneOf']:
            body['properties']['circuit_variation'] = {k:v for k,v in variation.schema().items() if k not in ('$id','$schema')}
    result.update({'$id':'urn:balag:schema:'+name.replace('-v20',':20'),
        'title':'balag '+name.replace('-v20',' v20'),
        '$comment':'Explicit source20 component/thermal contract. Schema inspection does not activate native code or imply Phase4acceptance.'})
    return result


def nominal_view(patch):
    """Validation/inspection only. Never replaces a source or enters rendering."""
    nominal = copy.deepcopy(patch)
    nominal.pop('circuit_variation',None)
    return nominal


def _limits(value,patch):
    if value == '$frequency':
        return None
    if isinstance(value,str):
        spec = patch['parameters'][value.removeprefix('$param:')]
        return spec['min'],spec['max']
    return value,value


def physical_bounds(patch, *, sample_rate=48000):
    if 'circuit_variation' not in patch:
        return []
    boxes = variation.intervals(patch)
    thermal = patch.get('circuit_variation',{}).get('thermal',{})
    offsets = sorted((thermal['initial_offset_k'],thermal['ambient_offset_k'])) if thermal else [0,0]
    def box(target,nominal):
        value = boxes.get(target,{'minimum':nominal,'maximum':nominal})
        return [variation.binary32(value[k]) for k in ('minimum','maximum')]
    rate = sample_rate*patch.get('quality',{}).get('oversample',1)
    results = []
    for node in circuit19.oscillators(patch):
        delivered = circuit19.oscillator_physical(node)
        cmin,cmax = box('node:'+node['id']+'.capacitance_f',delivered['capacitance'])
        hmin,hmax = box('node:'+node['id']+'.threshold_v',delivered['threshold'])
        alpha = thermal.get('oscillator_current_tempco_per_k',{}).get(node['id'],0)
        factors = sorted(1+alpha*theta for theta in offsets)
        ratios = [delivered['capacitance']*delivered['threshold']*factors[0]/(cmax*hmax),
            delivered['capacitance']*delivered['threshold']*factors[1]/(cmin*hmin)]
        frequency = _limits(node['frequency'],patch)
        effective = None if frequency is None else [frequency[0]*ratios[0],frequency[1]*ratios[1]]
        if effective is not None and not 20 <= effective[0] <= effective[1] <= min(8000,.4*rate):
            raise BalagError('Entire varied oscillator frequency range exceeds native register')
        if frequency is not None:
            dmin,dmax = _limits(node['duty'],patch)
            current_max = 2*delivered['capacitance']*delivered['threshold']*frequency[1]*factors[1]/min(dmin,1-dmax)
            if current_max > .1:
                raise BalagError('Varied oscillator reference current exceeds native range')
        if abs(delivered['initial']) > hmin:
            raise BalagError('Delivered initial charge exceeds a varied oscillator threshold')
        results.append({'id':node['id'],'model':circuit19.OSCILLATOR,'frequency_multiplier':ratios,
            'frequency_range_hz':effective,'dynamic_pitch_native_guard_required':frequency is None,
            'reference_current_uses':'nominal delivered C0/H0; actual varied C/H are not compensated'})
    for row in patch.get('wave_processors',[]):
        if row.get('kind') not in ('circuit_svf','circuit_ladder'):
            continue
        nominal_c = variation.binary32(row['capacitance_f'])
        cmin,cmax = box('processor:'+row['id']+'.capacitance_f',nominal_c)
        temperatures = [row['temperature_k']+x if row['id'] in thermal.get('processors',[]) else row['temperature_k'] for x in offsets]
        ratios = [nominal_c/cmax*row['temperature_k']/temperatures[1],
            nominal_c/cmin*row['temperature_k']/temperatures[0]]
        low,high = _limits(row['cutoff_hz'],patch)
        effective = [low*ratios[0],high*ratios[1]]
        if not 20 <= effective[0] <= effective[1] <= min(5000,.45*rate):
            raise BalagError('Entire varied filter frequency range exceeds native limits')
        scales = [2*1.380649e-23*t/1.602176634e-19/(row['input_attenuation'] if row['kind'] == 'circuit_svf' else 1) for t in temperatures]
        minimum,maximum = (.01,10) if row['kind'] == 'circuit_svf' else (.04,.065)
        if not minimum <= scales[0] <= scales[1] <= maximum:
            raise BalagError('Entire thermal voltage scale exceeds native circuit bounds')
        results.append({'id':row['id'],'model':row['model'],'frequency_multiplier':ratios,
            'frequency_range_hz':effective,'thermal_voltage_scale_v':scales,
            'tail_current':'Preserve the nominal current mapping; actual common C and junction T change the natural pole.'})
    return results


def validate_instrument(patch, label, *, sample_rate=48000):
    from .schemas import _instrument_schema_error
    from .circuit17 import _finite
    _finite(patch)
    error = _instrument_schema_error(patch, document, 'instrument-v20')
    if error:
        raise BalagError('Source20 instrument: '+error.message[:500])
    circuit19.validate_instrument(nominal_view(patch),label,sample_rate=sample_rate)
    variation.validate(patch)
    physical_bounds(patch,sample_rate=sample_rate)


def describe(patch, *, sample_rate=48000, project_seed=None, attack_id=None):
    from .project import digest
    from .expression9 import specs
    validate_instrument(patch,'circuit variation inspection',sample_rate=sample_rate)
    if (project_seed is None) != (attack_id is None):
        raise BalagError('A realization needs both explicit project seed and attack anchor')
    result = {'contract':'circuit-instrument-v4','id':digest(patch),'source20_enabled':enabled(),
        'nominal':circuit19.describe(nominal_view(patch),sample_rate=sample_rate),
        'variation':copy.deepcopy(patch.get('circuit_variation')),'seed_algorithm':variation.SEED_VERSION,
        'component_intervals':variation.intervals(patch),'physical_bounds':physical_bounds(patch,sample_rate=sample_rate),
        'scope':'Source/component/bath inspection only. No native activation, DSP, host compatibility or Phase4acceptance is established by inspection.'}
    result['models'] = result['nominal']['models']
    expressive = specs(patch,120)
    result['playable_controls'] = {'parameters':copy.deepcopy(patch.get('parameters',{})),
        'macros':expressive['macros'],'routes':expressive['routes']}
    if project_seed is not None:
        result['realization'] = {'project_seed':project_seed,'attack_id':attack_id,
            'components':variation.realize(patch,project_seed=project_seed,attack_id=attack_id)}
    if circuit19.physical_envelope(patch):
        result['maximum_release_seconds'] = variation.release_bound(patch,sample_rate=sample_rate,
            oversample=patch['quality']['oversample'])
    return result


def inspect(path, *, sample_rate=48000, max_bytes=12000, project_seed=None, attack_id=None):
    import tomllib
    from .bounded_io import read_regular
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 65536:
        raise BalagError('Circuit max-bytes must be1024..65536')
    try:
        patch = tomllib.loads(read_regular(path,512*1024).decode())
    except (ValueError,UnicodeError,RecursionError):
        raise BalagError('Expected a bounded ordinary instrument TOML document') from None
    result = describe(patch,sample_rate=sample_rate,project_seed=project_seed,attack_id=attack_id)
    if len(json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode())+1 > max_bytes:
        raise BalagError('Circuit inspection exceeds max-bytes; request a larger budget')
    return result
