"""Owned OTA lowering; each signal channel receives its own native state."""
from .. import circuit17
from ..circuit_runtime import require


def lower(patch, row, signal, values, ugens, rate):
    require(row['model'])
    from supriya.ugens.core import UGen, UGenVector, param, ugen

    @ugen(ar=True, channel_count=5, fixed_channel_count=True)
    class BalagOTASVF(UGen):
        source = param(0.0)
        frequency = param(500.0)
        damping = param(0.5)
        voltage_scale = param(.517)

    def control(key):
        low, high, _ = circuit17.CONTROLS[key]
        if key == 'cutoff_hz':
            high = min(high, .45 * rate)
        value = row[key]
        if isinstance(value, str):
            bounds = patch['parameters'][value.removeprefix('$param:')]
            return values[value].clip(circuit17.native_control(bounds['min'], low, high),
                circuit17.native_control(bounds['max'], low, high))
        return circuit17.native_control(value, low, high)

    voltage_scale = 2 * 1.380649e-23 * row['temperature_k'] / 1.602176634e-19 / row['input_attenuation']
    voltage_scale = circuit17.native_control(voltage_scale, .01, 10)
    calibration = circuit17.native_control(row['input_volts_per_fs'], .001, 10)
    controls = {key: control(key) for key in circuit17.CONTROLS}
    output = {'lowpass': 0, 'bandpass': 1, 'highpass': 2}[row['output']]
    # Multi-output UGens (e.g. stereo PlayBuf) are iterable too, but are not
    # UGenVector. Pass only scalar channel proxies to each native instance:
    # otherwise Supriya's expansion nests five-output native units here.
    channels = [signal] if isinstance(signal, (int, float)) else list(signal)
    result = []
    from .circuit20 import filter_controls
    for index,channel in enumerate(channels):
        actual,scale = filter_controls(values,row,controls,voltage_scale,index)
        # Input signal is never clipped: an out-of-domain voltage must latch an
        # error and fail the worker, not be disguised as a successful render.
        response = BalagOTASVF.ar(source=channel * controls['input_drive'] * calibration,
            frequency=actual['cutoff_hz'], damping=controls['damping'], voltage_scale=scale)
        result.append(response[output] / calibration * controls['output_gain'])
    return UGenVector(*result) if len(result) > 1 else result[0]
