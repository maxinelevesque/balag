"""Pure source-v8 control contracts; no numerical or synthesis imports."""
import copy

from .errors import BalagError
from .gain_automation import compile_gain_lane
from .project import identifier


def compile_lane(points, *, bars, bar_seconds, sample_rate, low, high, unit='dimensionless',
                 musical_time=None, beats_per_bar=None):
    validated = compile_gain_lane(points, bars=bars, bar_seconds=bar_seconds,
                                  sample_rate=sample_rate, low=low, high=high,
                                  musical_time=musical_time, beats_per_bar=beats_per_bar)
    return {'points': [{'bar': p['bar'], 'frame': p['frame'], 'value': p['gain_db']}
                       for p in validated['points']],
            'unit': unit, 'interpolation': 'linear_native_units', 'endpoint_policy': 'hold',
            'time_origin': 'project_start', 'evaluation': 'continuous', 'overrides': 'static_value'}


def context(project):
    return {'bars': project.config['bars'], 'bar_seconds': project.config['beats_per_bar'] * 60 / project.config['tempo'],
            'sample_rate': project.config['sample_rate'],
            **({'musical_time': project.musical_time, 'beats_per_bar': project.config['beats_per_bar']}
               if project.config['schema_version'] >= 15 else {})}


def onset_only_parameters(patch):
    def refs(values):
        return {v.removeprefix('$param:') for v in values
                if isinstance(v, str) and v.startswith('$param:')}
    result = refs(patch['envelope'].values())
    if 'excitation' in patch:
        from .resonance11 import onset_parameters
        result |= onset_parameters(patch)
    dependencies = {'$frequency': set()}
    for node in patch.get('nodes', []):
        values = [v for k, v in node.items() if k not in ('id', 'op')]
        used = refs(values)
        for value in values:
            if isinstance(value, str):
                used |= dependencies.get(value, set())
        dependencies[node['id']] = used
        if node['op'] == 'pitch_envelope':
            result |= used
    return result


def validate_continuous_parameters(values, patch, onset_lanes, *, maximum=16, **timing):
    if 'sample' in patch:
        raise BalagError('Continuous parameters are supported on graph instruments only.')
    if not isinstance(values, dict) or len(values) > maximum:
        raise BalagError('continuous_parameters exceeds its parameter-lane bound: '+str(maximum)+'.')
    captured = onset_only_parameters(patch)
    result = {}
    for name, points in values.items():
        identifier(name, 'continuous parameter')
        if name not in patch.get('parameters', {}):
            raise BalagError(f'Unknown continuous parameter {name!r}.')
        if name in onset_lanes:
            raise BalagError(f'{name}: continuous and onset parameter automation cannot overlap.')
        if name in captured:
            raise BalagError(f'{name}: continuous control cannot target an onset-captured envelope input.')
        spec = patch['parameters'][name]
        lane = compile_lane(points, **timing, low=spec['min'], high=spec['max'], unit=spec['unit'])
        result[name] = [[p['bar'], p['value']] for p in lane['points']]
    return result


def control_specs(project, track_ids=None, *, musical_time=None):
    selected = {t['id'] for t in project.tracks} if track_ids is None else set(track_ids)
    result = {}
    timing = context(project)
    if musical_time is not None:
        timing.update(musical_time=musical_time, beats_per_bar=project.config['beats_per_bar'])
    for track in project.tracks:
        if track['id'] not in selected or not track.get('continuous_parameters'):
            continue
        patch = project.instruments[track['instrument']]
        values = validate_continuous_parameters(track['continuous_parameters'], patch,
                                                track.get('parameter_automation', {}),
                                                maximum=64 if project.config['schema_version'] >= 10 and ('operators' in patch or 'excitation' in patch or 'spectrum' in patch or 'granular' in patch) else 16,
                                                **timing)
        result[track['id']] = {
            name: compile_lane(points, **timing, low=patch['parameters'][name]['min'],
                               high=patch['parameters'][name]['max'], unit=patch['parameters'][name]['unit'])
            for name, points in values.items()}
    return result


def effect_bounds(op):
    return {'highpass': {'frequency': (10, 20000, 'hz')},
            'lowpass': {'frequency': (10, 20000, 'hz')},
            'saturate': {'drive_db': (0, 36, 'db'), 'output_gain_db': (-60, 12, 'db')},
            'delay': {'wet': (0, 1, 'dimensionless'), 'decay': (0, 1, 'dimensionless')}}[op]


def canonical_effects(effects, *, scope='track', sample_rate, bars, bar_seconds,
                      musical_time=None, beats_per_bar=None):
    from .mix import validate_master_effects
    from .track_effects import validate_track_effects
    validator = validate_master_effects if scope == 'master' else validate_track_effects
    if not isinstance(effects, list) or any(not isinstance(effect, dict) for effect in effects):
        return validator(effects, sample_rate)
    plain = [{k: v for k, v in effect.items() if k != 'automation'} for effect in effects]
    result = validator(plain, sample_rate)
    for original, effect in zip(effects, result):
        if 'automation' not in original:
            continue
        lanes = original['automation']
        bounds = effect_bounds(effect['op'])
        if not isinstance(lanes, dict) or lanes.keys() - bounds.keys():
            raise BalagError(f"effect:{effect['id']}: unsupported automation target; choose {sorted(bounds)}.")
        effect['automation'] = {}
        for field, points in lanes.items():
            low, high, unit = bounds[field]
            lane = compile_lane(points, bars=bars, bar_seconds=bar_seconds, sample_rate=sample_rate,
                                low=low, high=high, unit=unit,
                                musical_time=musical_time, beats_per_bar=beats_per_bar)
            if field == 'frequency' and any(p['value'] >= sample_rate / 2 for p in lane['points']):
                raise BalagError('Automated filter frequency must remain below Nyquist.')
            effect['automation'][field] = [[p['bar'], p['value']] for p in lane['points']]
    return result


def effect_specs(effects, tempo, sample_rate, *, bars, bar_seconds, scope='track',
                 musical_time=None, beats_per_bar=None):
    from .track_effects import track_effect_specs
    chain = canonical_effects(effects, scope=scope, sample_rate=sample_rate,
                              bars=bars, bar_seconds=bar_seconds,
                              musical_time=musical_time, beats_per_bar=beats_per_bar)
    plain = [{k: v for k, v in e.items() if k != 'automation'} for e in chain]
    result = track_effect_specs(plain, tempo, sample_rate)
    result['chain'] = chain
    result['resolved_chain'] = copy.deepcopy(result['resolved_chain'])
    for source, item in zip(chain, result['resolved_chain']):
        if musical_time is not None and item['op'] == 'delay':
            from .tempo_delay15 import bind
            item.pop('delay_frames')
            item.pop('time_seconds')
            item['beat_delay'] = bind(musical_time, sample_rate)
        if source.get('automation'):
            item['automation'] = {}
            for field, points in source['automation'].items():
                low, high, unit = effect_bounds(item['op'])[field]
                item['automation'][field] = compile_lane(
                    points, bars=bars, bar_seconds=bar_seconds, sample_rate=sample_rate,
                    low=low, high=high, unit=unit,
                    musical_time=musical_time, beats_per_bar=beats_per_bar)
    if scope == 'master':
        result['stage'] = 'post_master_gain_pre_output'
    return result
