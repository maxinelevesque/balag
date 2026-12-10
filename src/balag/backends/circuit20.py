"""Source20 ordinary component bindings; physical UGens remain owned circuits."""
import hashlib
import math

from .. import circuit_variation as source
from ..errors import BalagError

MARKER = '__circuit20_components'


def bindings(patch):
    result = []
    for row in patch.get('circuit_variation',{}).get('components',[]):
        prefix = 'component_'+hashlib.sha256(row['target'].encode()).hexdigest()[:12]
        for channel in ((-1,) if row['channels'] == 'shared' else (0,1)):
            result.append((row['target'],channel,prefix+('_shared' if channel == -1 else '_'+str(channel))))
    if len({name for _,_,name in result}) != len(result):
        raise BalagError('Component control identity collision')
    return result


def controls(patch):
    targets = source._component_targets(patch)
    return {name:targets[target]['delivered_nominal'] for target,_,name in bindings(patch)}


def arguments(patch, project_seed, attack_id):
    physical = source.realize(patch,project_seed=project_seed,attack_id=attack_id)
    return {name:physical[target][max(channel,0)] for target,channel,name in bindings(patch)}


def attach(patch, builder, values, ugens):
    mapped = {}
    for target,channel,name in bindings(patch):
        for index in ((0,1) if channel == -1 else (channel,)):
            mapped[target,index] = builder[name]
    thermal = patch['circuit_variation'].get('thermal')
    offset = 0
    if thermal:
        initial,ambient = thermal['initial_offset_k'],thermal['ambient_offset_k']
        if initial == ambient:
            offset = initial
        else:
            tau = thermal['resistance_k_per_w']*thermal['capacitance_j_per_k']
            # Initialize the analytic deviation at the absolute project onset.
            # SC Lag retains a double state and implements the exact linear
            # recurrence exp(-1/(Fs*tau)). Its input impulse initializes the
            # state without consuming a sample of the physical trajectory.
            # Avoid AR Exp: SC's scalar/SIMD implementations differ by an ULP.
            start = (initial-ambient)*(-builder['note_time']/tau).exponential()
            impulse = ugens.Impulse.ar(frequency=0)
            offset = ambient+ugens.Lag.ar(source=start*impulse,lag_time=tau*math.log(1000))
    values[MARKER] = {'components':mapped,'thermal':thermal,'offset':offset}


def component(values, target, nominal, channel=0):
    meta = values.get(MARKER) if values is not None else None
    if meta is None:
        return nominal
    if channel not in (0,1):
        raise BalagError('Source20 physical component instances support at most two signal channels')
    return meta['components'].get((target,channel),nominal)


def temperature(values, row, nominal):
    meta = values.get(MARKER)
    if meta is None or not meta['thermal'] or row['id'] not in meta['thermal']['processors']:
        return nominal
    if isinstance(meta['offset'],(int,float)) and meta['offset'] == 0:
        return nominal
    return row['temperature_k']+meta['offset']


def current_factor(values, node):
    meta = values.get(MARKER)
    if meta is None or not meta['thermal']:
        return None
    alpha = meta['thermal']['oscillator_current_tempco_per_k'].get(node['id'],0)
    if alpha == 0 or isinstance(meta['offset'],(int,float)) and meta['offset'] == 0:
        return None
    return 1+alpha*meta['offset']


def filter_controls(values, row, controls, voltage_scale, channel):
    meta = values.get(MARKER)
    if meta is None:
        return controls,voltage_scale
    if channel not in (0,1):
        raise BalagError('Source20 physical filters support at most two signal channels')
    result = dict(controls)
    target = 'processor:'+row['id']+'.capacitance_f'
    if (target,channel) in meta['components']:
        nominal = source.binary32(row['capacitance_f'])
        result['cutoff_hz'] = result['cutoff_hz']*(nominal/component(values,target,nominal,channel))
    if meta['thermal'] and row['id'] in meta['thermal']['processors']:
        if not isinstance(meta['offset'],(int,float)) or meta['offset'] != 0:
            actual = row['temperature_k']+meta['offset']
            result['cutoff_hz'] = result['cutoff_hz']*row['temperature_k']/actual
            voltage_scale = 2*1.380649e-23*actual/1.602176634e-19
            if row['kind'] == 'circuit_svf':
                voltage_scale = voltage_scale/row['input_attenuation']
    return result,voltage_scale
