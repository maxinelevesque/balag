"""Backend-neutral bounded component mismatch and an analytic thermal bath.

Staged Phase4 mathematics only. No source loader, native runtime or DSP import.
Draws are authored tolerance-box realizations, not measured hardware statistics.
"""
import hashlib
import json
import math
import struct

from .errors import BalagError

CONTRACT = 'circuit-component-variation-v1'
MAX_COMPONENTS = 16
SEED_VERSION = 'sha256-midpoint52-v1'


def schema():
    from .schemas import DRAFT, ID, _number, _object
    component = _object({'id':ID,'target':{'type':'string','maxLength':160,
        'pattern':r'^(node|processor|envelope):[a-z][a-z0-9_-]{0,47}\.[a-z][a-z0-9_]{0,47}$'},
        'tolerance_fraction':_number(0,.05),'correlation_group':ID,
        'channels':{'enum':['shared','independent']}},
        ['id','target','tolerance_fraction','correlation_group','channels'])
    thermal = _object({'resistance_k_per_w':_number(.1,1000),
        'capacitance_j_per_k':_number(.01,100),'initial_offset_k':_number(-20,20),
        'ambient_offset_k':_number(-20,20),'time_origin':{'const':'project'},
        'processors':{'type':'array','maxItems':16,'uniqueItems':True,'items':ID},
        'oscillator_current_tempco_per_k':{'type':'object','maxProperties':16,
            'propertyNames':ID,'additionalProperties':_number(-.005,.005)}},
        ['resistance_k_per_w','capacitance_j_per_k','initial_offset_k','ambient_offset_k',
            'time_origin','processors','oscillator_current_tempco_per_k'])
    result = _object({'contract':{'const':CONTRACT},'seed':{'type':'integer','minimum':0,'maximum':2**31-1},
        'amount':_number(0,1),
        'lifecycle':{'enum':['per_attack','per_instrument']},
        'components':{'type':'array','maxItems':MAX_COMPONENTS,'items':component},
        'thermal':thermal},['contract','seed','amount','lifecycle','components'])
    result.update({'$schema':DRAFT,'$id':'urn:balag:schema:circuit-component-variation:1'})
    return result


def _component_targets(patch):
    from .circuit18 import native_control
    targets = {}
    def add(prefix,owner,fields,kind,channels):
        for field,unit,bounds in fields:
            nominal_limits = ({'capacitance_f':(1.1e-10,9e-7),'threshold_v':(.11,4.9)} if kind == 'oscillator' else
                {'capacitance_f':(1e-8,1e-4),**{name+'_resistance_ohm':(100,1e7) for name in ('attack','decay','release')}} if kind == 'rc' else
                {'bias_resistance_ohm':(1e4,1e7),'load_resistance_ohm':(100,1e6)} if kind == 'vca' else {})
            targets[prefix+'.'+field] = {'nominal':owner[field],'unit':unit,
                'delivered_nominal':native_control(owner[field],*nominal_limits.get(field,bounds)),
                'native_bounds':bounds,'kind':kind,'channels':channels,'owner':owner}
    for node in patch.get('nodes',[]):
        if node.get('op') == 'circuit_oscillator':
            add('node:'+node['id'],node,[('capacitance_f','farads',(1e-10,1e-6)),
                ('threshold_v','volts',(.1,5))],'oscillator',1)
    for row in patch.get('wave_processors',[]):
        if row.get('kind') == 'circuit_vca':
            add('processor:'+row['id'],row,[('bias_resistance_ohm','ohms',(1e3,1e7)),
                ('load_resistance_ohm','ohms',(100,1e6))],'vca',2)
        elif row.get('kind') in ('circuit_svf','circuit_ladder'):
            add('processor:'+row['id'],row,[('capacitance_f','farads',(1e-10,1e-6))],'filter',2)
    envelope = patch.get('envelope',{})
    if envelope.get('type') == 'circuit_rc':
        add('envelope:amplitude',envelope,[('capacitance_f','farads',(1e-9,1e-3)),
            *((name+'_resistance_ohm','ohms',(100,1e8)) for name in ('attack','decay','release'))],
            'rc',1)
    return targets


def intervals(patch):
    """Conservative physical intervals independent of the particular seed."""
    targets = _component_targets(patch)
    rows = {}
    for component in patch.get('circuit_variation',{}).get('components',[]):
        target = component['target']
        if target not in targets:
            raise BalagError('Unknown or nonphysical component variation target: '+target)
        nominal = targets[target]['delivered_nominal']
        if type(nominal) not in (int,float) or not math.isfinite(nominal) or nominal <= 0:
            raise BalagError('Component variation requires a positive literal nominal component')
        tolerance = component['tolerance_fraction']*patch['circuit_variation']['amount']
        rows[target] = {'nominal':targets[target]['nominal'],'delivered_nominal':nominal,'minimum':nominal*(1-tolerance),
            'maximum':nominal*(1+tolerance),'unit':targets[target]['unit']}
    return rows


def validate(patch):
    spec = patch.get('circuit_variation')
    if spec is None:
        return
    from jsonschema import Draft202012Validator
    try:
        json.dumps(spec,allow_nan=False)
    except (ValueError,TypeError):
        raise BalagError('Component variation must be finite JSON-compatible data') from None
    errors = list(Draft202012Validator(schema()).iter_errors(spec))
    if errors:
        raise BalagError('Invalid component variation: '+errors[0].message[:240])
    rows = spec['components']
    if not rows and 'thermal' not in spec:
        raise BalagError('Variation needs explicit components or a bound thermal bath')
    if len({r['id'] for r in rows}) != len(rows) or len({r['target'] for r in rows}) != len(rows):
        raise BalagError('Component variation IDs and physical targets must be unique')
    targets = _component_targets(patch)
    bounds = intervals(patch)
    groups = {}
    for component in rows:
        target = targets[component['target']]
        group = component['correlation_group']
        if group in groups and groups[group] != component['channels']:
            raise BalagError('Correlated components must declare the same channel sharing')
        groups[group] = component['channels']
        if component['channels'] == 'independent' and target['channels'] == 1:
            raise BalagError('A mono capacitor/comparator cannot have independent channel components')
        value = bounds[component['target']]
        low,high = target['native_bounds']
        if not low <= binary32(value['minimum']) <= binary32(value['maximum']) <= high:
            raise BalagError('Component tolerance interval exceeds native physical bounds')
        if target['kind'] == 'oscillator' and component['target'].endswith('.threshold_v'):
            from .circuit18 import native_control
            owner = target['owner']
            initial = native_control(owner['initial_voltage_v'],-owner['threshold_v'],owner['threshold_v'])
            if abs(initial) > binary32(value['minimum']):
                raise BalagError('Initial oscillator charge exceeds the smallest varied threshold')
    def interval(target,nominal):
        nominal = targets[target]['delivered_nominal'] if target in targets else nominal
        row = bounds.get(target,{'minimum':nominal,'maximum':nominal})
        return binary32(row['minimum']),binary32(row['maximum'])
    envelope = patch.get('envelope',{})
    if envelope.get('type') == 'circuit_rc':
        cmin,cmax = interval('envelope:amplitude.capacitance_f',envelope['capacitance_f'])
        for name in ('attack','decay','release'):
            rmin,rmax = interval('envelope:amplitude.'+name+'_resistance_ohm',envelope[name+'_resistance_ohm'])
            if not 1e-5 <= cmin*rmin <= cmax*rmax <= 60:
                raise BalagError('Entire varied RC product must stay inside native time-constant bounds')
        _,rmax = interval('envelope:amplitude.release_resistance_ohm',envelope['release_resistance_ohm'])
        if cmax*rmax*math.log(envelope['supply_v']/envelope['done_voltage_v'])*(1+1e-6)+65/8000 > 16:
            raise BalagError('Worst-case varied envelope release exceeds sixteen-second context limit')
    for row in patch.get('wave_processors',[]):
        if row.get('kind') != 'circuit_vca':
            continue
        bmin,_ = interval('processor:'+row['id']+'.bias_resistance_ohm',row['bias_resistance_ohm'])
        _,lmax = interval('processor:'+row['id']+'.load_resistance_ohm',row['load_resistance_ohm'])
        cv = row['control_voltage_v']
        maximum = (patch['envelope']['supply_v'] if cv == '$envelope_v' else
            patch['parameters'][cv.removeprefix('$param:')]['max'] if isinstance(cv,str) else cv)
        if maximum/bmin > .001 or maximum/bmin*lmax > 10:
            raise BalagError('Varied VCA bias/load exceeds tail-current or voltage bounds')
    thermal = spec.get('thermal')
    if thermal is not None:
        if not thermal['processors'] and not thermal['oscillator_current_tempco_per_k']:
            raise BalagError('A thermal bath needs at least one physical circuit binding')
        tau = thermal['resistance_k_per_w']*thermal['capacitance_j_per_k']
        if not 1 <= tau <= 3600:
            raise BalagError('Thermal resistance times heat capacity must be1..3600seconds')
        processors = {r['id']:r for r in patch.get('wave_processors',[])
            if r.get('kind') in ('circuit_svf','circuit_ladder','circuit_vca')}
        for name in thermal['processors']:
            if name not in processors:
                raise BalagError('Thermal processor binding must name an actual physical circuit')
            temperature = processors[name]['temperature_k']
            if not all(250 <= temperature+x <= 350 for x in (thermal['initial_offset_k'],thermal['ambient_offset_k'])):
                raise BalagError('Entire thermal trajectory must stay within250..350K')
        oscillators = {n['id'] for n in patch.get('nodes',[]) if n.get('op') == 'circuit_oscillator'}
        if not set(thermal['oscillator_current_tempco_per_k']) <= oscillators:
            raise BalagError('Thermal current coefficients must name actual circuit oscillators')


def unit_draw(spec, *, project_seed, instrument_id, attack_id, group, channel):
    """Strictly interior midpoint52 draw, stable across rate/quality/crop.

    Fifty-two bucket bits keep both extreme midpoints representable in binary64;
    a 53-bit bucket's upper midpoint can round to the excluded endpoint1.
    """
    if type(project_seed) is not int or not 0 <= project_seed <= 2**31-1:
        raise BalagError('Variation project seed must be a bounded integer')
    if (not all(isinstance(s,str) and 0 < len(s) <= 256 for s in (instrument_id,attack_id,group))
            or type(channel) is not int or not -1 <= channel <= 1):
        raise BalagError('Variation requires bounded source identity and channel0/1or shared-1')
    key = [SEED_VERSION,project_seed,spec['seed'],instrument_id,spec['lifecycle'],
        attack_id if spec['lifecycle'] == 'per_attack' else '',group,channel]
    raw = hashlib.sha256(json.dumps(key,ensure_ascii=True,separators=(',',':')).encode()).digest()
    bucket = int.from_bytes(raw[:8],'big')>>12
    return (2*bucket+1)/2**52-1


def binary32(value):
    return struct.unpack('<f',struct.pack('<f',value))[0]


def realize(patch, *, project_seed, attack_id):
    validate(patch)
    spec = patch.get('circuit_variation')
    if spec is None:
        return {}
    targets = _component_targets(patch)
    result = {}
    for row in spec['components']:
        channels = (-1,) if row['channels'] == 'shared' else (0,1)
        values = []
        for channel in channels:
            draw = unit_draw(spec,project_seed=project_seed,instrument_id=patch['id'],
                attack_id=attack_id,group=row['correlation_group'],channel=channel)
            values.append(binary32(targets[row['target']]['delivered_nominal']*(1+spec['amount']*row['tolerance_fraction']*draw)))
        result[row['target']] = values*2 if row['channels'] == 'shared' else values
    return result


def thermal_offset(spec, seconds):
    """Analytic externally imposed thermal bath; no audio or time stepping."""
    if type(seconds) not in (int,float) or not math.isfinite(seconds) or not 0 <= seconds <= 65536:
        raise BalagError('Thermal time must be finite project seconds in0..65536')
    r,c,initial,ambient = (spec.get(key) for key in ('resistance_k_per_w','capacitance_j_per_k',
        'initial_offset_k','ambient_offset_k'))
    if (not all(type(x) in (int,float) and math.isfinite(x) for x in (r,c,initial,ambient))
            or not .1 <= r <= 1000 or not .01 <= c <= 100
            or not all(-20 <= x <= 20 for x in (initial,ambient)) or not 1 <= r*c <= 3600):
        raise BalagError('Invalid bounded thermal bath parameters')
    tau = r*c
    return ambient+(initial-ambient)*math.exp(-seconds/tau)


def release_bound(patch, *, sample_rate=8000, oversample=1):
    """Conservative whole tolerance-box RC release, including observation lag."""
    validate(patch)
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000 or type(oversample) is not int or oversample not in (1,2,4):
        raise BalagError('Variation release requires a supported source rate and explicit quality')
    spec = patch['envelope']
    if spec.get('type') != 'circuit_rc':
        raise BalagError('Component release bound requires a physical RC envelope')
    bounds = intervals(patch)
    targets = _component_targets(patch)
    c = binary32(bounds.get('envelope:amplitude.capacitance_f',{'maximum':targets['envelope:amplitude.capacitance_f']['delivered_nominal']})['maximum'])
    r = binary32(bounds.get('envelope:amplitude.release_resistance_ohm',{'maximum':targets['envelope:amplitude.release_resistance_ohm']['delivered_nominal']})['maximum'])
    return c*r*math.log(spec['supply_v']/spec['done_voltage_v'])*(1+1e-6)+65/(sample_rate*oversample)
