"""Backend-neutral parallel sends and shared returns; compilation has no DSP imports."""
from .errors import BalagError
from .project import fields, identifier, number
from .track_effects import TAIL_POLICY, track_effect_specs, validate_track_effects

SEND_STAGE = 'post_track_inserts_pre_master_gain'
RETURN_STAGE = 'post_bus_effects_return_gain_pre_master_gain'
BUS_EFFECT_STAGE = 'post_send_sum_pre_return_gain'
BUS_STEM_STAGE = 'post_bus_effects_return_gain_master_gain_pre_master_effects'
STEM_SUM_MEMBERS = ['stems', 'bus_stems']


def validate_buses(buses, sample_rate, *, source_version=6, bars=None, bar_seconds=None,
                   musical_time=None, beats_per_bar=None):
    validate_track_effects([], sample_rate)
    if not isinstance(buses, list) or len(buses) > 8:
        raise BalagError('Buses must be an array of at most eight tables.')
    result, ids = [], set()
    for bus in buses:
        fields(bus, {'id', 'gain_db', 'effects'} |
               ({'return_automation'} if source_version >= 7 else set()), {'id'}, 'bus')
        identifier(bus['id'], 'bus ID')
        if bus['id'] in ids:
            raise BalagError(f"Duplicate bus:{bus['id']}.")
        ids.add(bus['id'])
        if source_version >= 8:
            from .automation8 import canonical_effects
            if source_version >= 14:
                from .production14 import canonical_effects
            effects = canonical_effects(bus.get('effects', []), sample_rate=sample_rate,
                                        bars=bars, bar_seconds=bar_seconds,
                                        musical_time=musical_time, beats_per_bar=beats_per_bar)
        else:
            effects = validate_track_effects(bus.get('effects', []), sample_rate)
        result.append({'id': bus['id'],
                       'gain_db': float(number(bus.get('gain_db', 0), 'bus gain_db', -60, 12)),
                       'effects': effects})
        if 'return_automation' in bus:
            from .gain_automation import compile_gain_lane
            lane = compile_gain_lane(bus['return_automation'], bars=bars, bar_seconds=bar_seconds,
                                     sample_rate=sample_rate, low=-60, high=12,
                                     musical_time=musical_time, beats_per_bar=beats_per_bar)
            result[-1]['return_automation'] = [[p['bar'], p['gain_db']] for p in lane['points']]
    return result


def validate_sends(sends, buses):
    if not isinstance(sends, dict) or len(sends) > 8:
        raise BalagError('Track sends must be an object of at most eight bus/gain entries.')
    known = {bus['id'] for bus in buses}
    result = {}
    for bus, gain_db in sends.items():
        identifier(bus, 'send bus ID')
        if bus not in known:
            raise BalagError(f'Unknown send bus:{bus}; declare it in balag.toml buses.')
        result[bus] = float(number(gain_db, f'bus:{bus} send gain_db', -90, 12))
    return result


def validate_send_automation(automation, sends, *, bars, bar_seconds, sample_rate,
                             musical_time=None, beats_per_bar=None):
    from .gain_automation import compile_gain_lane
    if not isinstance(automation, dict) or len(automation) > 8:
        raise BalagError('send_automation must be an object of at most eight bus/lane entries.')
    result = {}
    for bus, points in automation.items():
        identifier(bus, 'automated send bus ID')
        if bus not in sends:
            raise BalagError(f'Automated send bus:{bus} requires an existing sends entry on this track.')
        lane = compile_gain_lane(points, bars=bars, bar_seconds=bar_seconds,
                                 sample_rate=sample_rate, low=-90, high=12,
                                 musical_time=musical_time, beats_per_bar=beats_per_bar)
        result[bus] = [[p['bar'], p['gain_db']] for p in lane['points']]
    return result


def routing_specs(project, track_ids=None):
    """Resolve routing without changing source, with explicit selected-sender semantics."""
    from .automation8 import context as control_context
    context = control_context(project)
    source_version = project.config['schema_version']
    buses = validate_buses(project.config.get('buses', []), source_version=source_version, **context)
    known_tracks = {track['id'] for track in project.tracks}
    selected = known_tracks if track_ids is None else set(track_ids)
    if selected - known_tracks:
        raise BalagError('Routing selection contains an unknown track.')
    def bus_effects(bus):
        if source_version >= 14:
            from .production14 import effect_specs
            return effect_specs(bus['effects'],project.config['tempo'],**context)
        return track_effect_specs([{k:v for k,v in effect.items() if k!='automation'}
                                  for effect in bus['effects']],project.config['tempo'],project.config['sample_rate'])
    result = {
        'send_stage': SEND_STAGE, 'return_stage': RETURN_STAGE,
        'topology': 'parallel_track_sends_no_bus_sends',
        'solo_policy': 'selected_track_and_its_bus_inputs', 'tail_policy': TAIL_POLICY,
        'buses': {bus['id']: {'gain_db': bus['gain_db'],
                             'effects': {**bus_effects(bus), 'stage': BUS_EFFECT_STAGE}}
                  for bus in buses},
        'sends': {track['id']: {bus: {'gain_db': gain, 'gain': 10 ** (gain / 20)}
                                for bus, gain in validate_sends(track.get('sends', {}), buses).items()}
                  for track in project.tracks if track['id'] in selected},
    }
    if source_version >= 7:
        from .gain_automation import POLICY, compile_gain_lane
        result['automation_policy'] = dict(POLICY)
        for bus in buses:
            if 'return_automation' in bus:
                result['buses'][bus['id']]['return_automation'] = compile_gain_lane(
                    bus['return_automation'], **context, low=-60, high=12)
        for track in project.tracks:
            if track['id'] not in selected:
                continue
            automation = validate_send_automation(track.get('send_automation', {}),
                                                  result['sends'][track['id']], **context)
            for bus, points in automation.items():
                result['sends'][track['id']][bus]['automation'] = compile_gain_lane(
                    points, **context, low=-90, high=12)
    if source_version >= 8:
        from .automation8 import effect_specs
        if source_version >= 14:
            from .production14 import effect_specs
        for bus in buses:
            result['buses'][bus['id']]['effects'] = {
                **effect_specs(bus['effects'], project.config['tempo'], **context),
                'stage': BUS_EFFECT_STAGE}
    return result
