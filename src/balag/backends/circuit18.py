"""Owned four-stage ladder lowering, with independent state per signal channel."""
from .. import circuit18
from ..circuit_runtime import require


def lower(patch, row, signal, values, ugens, rate):
    require(row['model'])
    from supriya.ugens.core import UGen, UGenVector, param, ugen

    @ugen(ar=True, channel_count=7, fixed_channel_count=True)
    class BalagTransistorLadder(UGen):
        source = param(0.0)
        frequency = param(500.0)
        feedback = param(0.0)
        voltage_scale = param(.051704)
        initial1 = param(0.0)
        initial2 = param(0.0)
        initial3 = param(0.0)
        initial4 = param(0.0)

    def control(key):
        low, high, _ = circuit18.CONTROLS[key]
        if key == 'cutoff_hz':
            high = min(high, .45*rate)
        value = row[key]
        if isinstance(value, str):
            bounds = patch['parameters'][value.removeprefix('$param:')]
            return values[value].clip(circuit18.native_control(bounds['min'], low, high),
                circuit18.native_control(bounds['max'], low, high))
        return circuit18.native_control(value, low, high)

    controls = {key: control(key) for key in circuit18.CONTROLS}
    scale = circuit18.native_control(2*1.380649e-23*row['temperature_k']/1.602176634e-19, .04, .065)
    calibration = circuit18.native_control(row['input_volts_per_fs'], .001, 10)
    attenuation = circuit18.native_control(row['input_attenuation'], .001, 1)
    initial = {f'initial{i+1}': circuit18.native_control(v, -.1, .1) for i, v in enumerate(row['initial_voltages_v'])}
    multiplier = (1+controls['feedback']) if row['dc_gain_compensation'] else 1
    channels = [signal] if isinstance(signal, (int, float)) else list(signal)
    result = []
    from .circuit20 import filter_controls
    for index,channel in enumerate(channels):
        actual,thermal_scale = filter_controls(values,row,controls,scale,index)
        response = BalagTransistorLadder.ar(source=channel*calibration*attenuation*controls['input_drive'],
            frequency=actual['cutoff_hz'], feedback=controls['feedback'], voltage_scale=thermal_scale, **initial)
        result.append(response[circuit18.OUTPUTS[row['output']]]/calibration*controls['output_gain']*multiplier)
    return UGenVector(*result) if len(result) > 1 else result[0]
