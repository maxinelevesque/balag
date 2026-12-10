"""Core-UGen lowering of backend-neutral v9 expression; imports stay cheap."""
import math

from ..expression9 import BUILTINS, specs
from ..project import digest


def segment_envelope(env, Envelope):
    return Envelope(amplitudes=env['levels'], durations=env['seconds'], curves=env['curves'],
                    release_node=env.get('sustain_node'))


def _project_envelope(env, clock):
    value, elapsed = env['levels'][0], 0
    for first, last, duration, curve in zip(env['levels'], env['levels'][1:], env['seconds'], env['curves']):
        fraction = ((clock - elapsed) / duration).clip(0, 1)
        c = 0 if curve == 'linear' else curve
        shaped = fraction if abs(c) < 1e-8 else ((fraction * c).exponential() - 1) / math.expm1(c)
        value += (last - first) * shaped
        elapsed += duration
    return value


def lower(patch, tempo, project_seed, builder, values, ugens, Envelope, *, musical_time=None):
    compiled = specs(patch, tempo)
    sources = {}
    note_clock = ugens.Sweep.kr(trigger=0, rate=1)
    for name, source in compiled['sources'].items():
        shape = source['shape']
        if shape == 'touch':
            value = builder['touch'] ** source.get('curve', 1)
        elif shape == 'key':
            key_frequency = builder['frequency'] if musical_time is None else values['$frequency']
            key = (key_frequency / 440).log2() * 12 + 69
            value = ((key - source['center_midi']) / source['span_semitones']).clip(-1, 1)
        else:
            clock = note_clock + (builder['note_time'] if source['time_origin'] == 'project' else 0)
            if shape == 'envelope':
                env = patch['envelopes'][source['envelope']]
                if source['time_origin'] == 'project':
                    value = _project_envelope(env, clock)
                else:
                    value = ugens.EnvGen.kr(envelope=segment_envelope(env, Envelope),
                        gate=builder['gate'] if env['gate'] == 'note' else 1, done_action=0)
            else:
                delayed = (clock - source.get('delay_seconds', 0)).clip(0, 1e9)
                if musical_time is not None and 'period_beats' in source:
                    from .musical_time import lfo_position
                    position = lfo_position(source, note_clock, builder['note_time'], musical_time)
                else:
                    position = delayed * source['rate_hz'] + source.get('phase_cycles', 0)
                fraction = position - math.floor(position)
                if shape == 'sine':
                    value = (fraction * (2 * math.pi)).sin()
                elif shape == 'triangle':
                    value = 1 - 4 * abs(fraction - 0.5)
                elif shape == 'ramp':
                    value = fraction * 2 - 1
                elif shape == 'square':
                    value = (fraction < 0.5) * 2 - 1
                elif shape == 'step':
                    value = ugens.Select.kr(selector=math.floor(position) % len(source['values']),
                                            sources=source['values'])
                else:
                    seed_offset = int(digest(['expression-v1', project_seed, source['seed']])[:6], 16) / 256
                    counter = math.floor(position) + seed_offset
                    first = ugens.Hasher.kr(source=counter)
                    value = first if shape == 'sample_hold' else first + (ugens.Hasher.kr(source=counter + 1) - first) * fraction
                fade = source.get('fade_seconds', 0)
                fade = (delayed / fade).clip(0, 1) if fade else (clock >= source.get('delay_seconds', 0))
                value *= fade
        sources[name] = value
    parameters = patch.get('parameters', {})
    for name, macro in compiled['macros'].items():
        low, high = macro['from']
        normalized = ((values['$param:' + name] - low) / (high - low)).clip(0, 1)
        for route in macro['routes']:
            values['$param:' + route['target']] = route['minimum'] + normalized * (route['maximum'] - route['minimum'])
    targets = {name: value['default'] for name, value in BUILTINS.items()}
    targets.update({name: values['$param:' + name] for name in parameters})
    def resolve(value):
        return values[value] if isinstance(value, str) else value
    for route in compiled['routes']:
        modulation = resolve(route['offset']) + sources[route['source']] * resolve(route['amount'])
        target = route['target']
        targets[target] = targets[target] + modulation if route['mode'] == 'add' else targets[target] * modulation
    for name, value in targets.items():
        bounds = BUILTINS.get(name, parameters.get(name))
        targets[name] = max(bounds['min'], min(bounds['max'], value)) if isinstance(value, (int, float)) else value.clip(bounds['min'], bounds['max'])
        if name in parameters:
            values['$param:' + name] = targets[name]
    values['$frequency'] *= 2 ** (targets['$pitch_semitones'] / 12)
    return targets['$amplitude']
