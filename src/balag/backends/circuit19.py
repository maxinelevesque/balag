"""Owned raw219 oscillator/VCA/RC lowering; no substitute stock units."""
from .. import circuit19 as source
from ..circuit18 import native_control as encoded
from ..circuit_runtime import require


def _control(patch, value, values, low, high):
    if isinstance(value, str):
        if value in ('$frequency', '$envelope_v'):
            return values[value]
        spec = patch['parameters'][value.removeprefix('$param:')]
        return values[value].clip(encoded(spec['min'], low, high), encoded(spec['max'], low, high))
    return encoded(value, low, high)


def oscillator(patch, node, values, ugens):
    require(source.OSCILLATOR)
    from supriya.ugens.core import UGen, param, ugen

    @ugen(ar=True, channel_count=5, fixed_channel_count=True)
    class BalagRelaxationOscillator(UGen):
        up = param(.0000176)
        down = param(.0000176)
        capacitance = param(1e-8)
        threshold = param(1.)
        sync = param(0.)
        initial = param(0.)
        direction = param(1.)

    physical = source.oscillator_physical(node)
    nominal_c, nominal_h = physical['capacitance'], physical['threshold']
    from .circuit20 import component, current_factor
    c = component(values,'node:'+node['id']+'.capacitance_f',nominal_c)
    h = component(values,'node:'+node['id']+'.threshold_v',nominal_h)
    frequency = _control(patch, node['frequency'], values, 20.1, 7900)
    duty = _control(patch, node['duty'], values, .06, .94)
    sync = node['sync']
    sync = (values[sync] if isinstance(sync, str) and not sync.startswith('$param:') else
        _control(patch, sync, values, -1, 1))
    up,down = 2*nominal_h*nominal_c*frequency/duty,2*nominal_h*nominal_c*frequency/(1-duty)
    factor = current_factor(values,node)
    if factor is not None:
        up,down = up*factor,down*factor
    result = BalagRelaxationOscillator.ar(up=up, down=down,
        capacitance=c, threshold=h, sync=sync*physical['sync_scale'],
        initial=physical['initial'], direction=node['initial_direction'])
    index = 0 if node['output'] == 'triangle' else 1
    return result[index]/physical['output_scale']*_control(patch, node['output_gain'], values, 0, 4)


def envelope(spec, gate, ugens, *, values=None, free_self=True):
    require(source.ENVELOPE)
    from supriya.ugens.core import UGen, param, ugen

    @ugen(ar=True, channel_count=4, fixed_channel_count=True)
    class BalagRCEnvelope(UGen):
        gate = param(1.)
        capacitance = param(1e-6)
        attack = param(5000.)
        decay = param(20000.)
        release = param(10000.)
        supply = param(5.)
        sustain = param(.4)
        trip = param(.9)
        done = param(1e-5)
        initial = param(0.)

    args = source.envelope_physical(spec)
    from .circuit20 import component
    for name,field in (('capacitance','capacitance_f'),('attack','attack_resistance_ohm'),
            ('decay','decay_resistance_ohm'),('release','release_resistance_ohm')):
        args[name] = component(values,'envelope:amplitude.'+field,args[name])
    result = BalagRCEnvelope.ar(gate=gate, **args)
    if free_self:
        ugens.FreeSelf.kr(trigger=ugens.A2K.kr(source=result[2]))
    return result[0]


def amplifier(patch, row, signal, values, ugens):
    require(source.VCA)
    from supriya.ugens.core import UGen, UGenVector, param, ugen

    @ugen(ar=True, channel_count=2, fixed_channel_count=True)
    class BalagDifferentialVCA(UGen):
        source = param(0.)
        control = param(0.)
        bias_resistance = param(100000.)
        load_resistance = param(10000.)
        temperature = param(300.)

    calibration = encoded(row['input_volts_per_fs'], .001, 10)
    attenuation = encoded(row['input_attenuation'], .001, 1)
    drive = _control(patch, row['input_drive'], values, 0, 8)
    control = _control(patch, row['control_voltage_v'], values, 0, 5)
    gain = _control(patch, row['output_gain'], values, 0, 4)
    channels = [signal] if isinstance(signal, (int, float)) else list(signal)
    output = []
    from .circuit20 import component, temperature
    for index,channel in enumerate(channels):
        result = BalagDifferentialVCA.ar(source=channel*calibration*attenuation*drive,
            control=control, bias_resistance=component(values,'processor:'+row['id']+'.bias_resistance_ohm',encoded(row['bias_resistance_ohm'], 1e4, 1e7),index),
            load_resistance=component(values,'processor:'+row['id']+'.load_resistance_ohm',encoded(row['load_resistance_ohm'], 100, 1e6),index),
            temperature=temperature(values,row,encoded(row['temperature_k'], 250, 350)))
        output.append(result[0]/encoded(row['output_volts_per_fs'], .001, 10)*gain)
    return UGenVector(*output) if len(output) > 1 else output[0]
