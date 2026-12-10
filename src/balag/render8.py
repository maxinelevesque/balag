"""Production controls: full-state effects, shared returns and master curves."""
import json
import shutil
from pathlib import Path

from .automation8 import context, control_specs, effect_specs
from .bus_render import _GainCache, _audio_cache, _bus_inputs, _ffmpeg
from .errors import BalagError
from .gain_automation import compile_gain_lane
from .project import digest
from .progress import operation
from .routing import BUS_STEM_STAGE, routing_specs
from .track_effects import STEM_STAGE


def _process(source, upstream, spec, label, project, cache, refresh,
             track_processor, mix_processor, effect_processor, identities, *,
             depth_processor=None, detectors=None, traces=None):
    if not spec['chain']:
        return source, upstream
    if spec.get('contract') == 'dynamics-depth-v1':
        from .production14 import BOUNDS
        if any(effect['op'] in BOUNDS or effect['op'] in ('colour_preamp', 'tape_echo', 'spectral_band', 'convolve_ir') for effect in spec['chain']):
            from .render14 import process_chain
            return process_chain(source,upstream,spec,label,project,cache,refresh,
                track_processor,mix_processor,effect_processor,identities,legacy_process=_process,
                depth_processor=depth_processor,detectors=detectors,traces=traces)
    dynamic = any(effect.get('automation') or effect.get('beat_delay')
                  for effect in spec['resolved_chain'])
    if dynamic:
        from .effects_dynamic import StreamingEffectProcessor
        processor = effect_processor or StreamingEffectProcessor()
    elif label == 'master':
        from .mix import FfmpegMixProcessor
        processor = mix_processor or FfmpegMixProcessor()
    else:
        from .track_effects import FfmpegTrackProcessor
        processor = track_processor or FfmpegTrackProcessor()
    identity = processor.identity()
    identities[label] = identity
    rate = project.config['sample_rate']
    frames = round(project.duration_seconds * rate)
    key = digest({'upstream': upstream, 'spec': spec, 'processor': identity,
                  'rate': rate, 'frames': frames, 'tempo': project.config['tempo']})
    path = cache / f'fx8-{key}.wav'
    cached = not refresh and path.exists()
    with operation('effect-chain', item=label, cache_path=path, cached=cached):
        if not cached:
            temporary = path.with_name(path.stem + '.tmp.wav')
            try:
                if dynamic:
                    processor.process(source, temporary, spec['resolved_chain'], rate,
                                      project.config['tempo'], frames)
                else:
                    plain = [{k: v for k, v in effect.items() if k != 'automation'} for effect in spec['chain']]
                    if label == 'master':
                        processor.process(source, temporary, plain, rate)
                    else:
                        processor.process(source, temporary, plain, rate, project.config['tempo'], frames)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    return path, key


def _crop(path, key, cache, first, last, project, refresh):
    if (first, last) == (1, project.config['bars']):
        return path
    start, end = project.frame_bounds(first, last)
    target = cache / f'crop8-{digest([key, start, end])}.wav'
    _audio_cache(target, refresh, [*_ffmpeg(), '-filter_threads', '1', '-i', str(path),
        '-af', f'atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS', '-c:a', 'pcm_f32le'])
    return target


def render_production(project, *, stems, solo, bars, output, backend, refresh,
                      cache_directory, mix_processor, track_processor, gain_processor, effect_processor,
                      depth_processor=None):
    from . import automation8, bus_render, routing
    from .render import _raw_tracks, bar_range
    if solo and solo.startswith('bus:'):
        raise BalagError('Bus-only solo is not supported; audition the exported bus_stems WAV.')
    track_ids = [track['id'] for track in project.tracks]
    if solo:
        solo = solo.removeprefix('track:')
        if solo not in track_ids:
            raise BalagError(f'Unknown track:{solo}.')
        track_ids = [solo]
    if backend is None:
        from .backends.supercollider import SuperCollider
        backend = SuperCollider()
    backend_identity = backend.identity()
    first, last = bar_range(bars, project.config['bars'])
    cache = Path(cache_directory).resolve() if cache_directory else project.root / '.balag-cache/renders'
    cache.mkdir(parents=True, exist_ok=True)
    rate = project.config['sample_rate']
    frames = round(project.duration_seconds * rate)
    implementation = {'render8': digest(Path(__file__).read_text()),
                      'ffmpeg': bus_render._ffmpeg_version(),
                      'contracts': digest(Path(automation8.__file__).read_text()),
                      'routing': digest(Path(routing.__file__).read_text()),
                      'summing': digest(Path(bus_render.__file__).read_text())}
    resolve_effects=effect_specs
    detector_selection=None
    required_ids=track_ids
    order=project.tracks
    traces={}
    if project.config['schema_version']>=14:
        from .production14 import effect_specs as resolve_effects, selected_detectors
        detector_selection=selected_detectors(project,track_ids)
        required_ids=detector_selection['required_tracks']
        by_id={t['id']:t for t in project.tracks}
        order=[by_id[name] for name in required_ids]
    raw_paths, raw_hashes = _raw_tracks(project, required_ids, cache, backend, backend_identity, refresh)
    paths, hashes, specs, identities = {}, {}, {}, {}
    for track in order:
        name = track['id']
        if name not in required_ids:
            continue
        spec = resolve_effects(track.get('effects', []), project.config['tempo'], **context(project))
        specs[name] = spec
        paths[name], hashes[name] = _process(raw_paths[name], raw_hashes[name], spec, 'track:' + name,
            project, cache, refresh, track_processor, mix_processor, effect_processor, identities,
            depth_processor=depth_processor,detectors={n:{'path':paths[n],'hash':hashes[n]} for n in paths},traces=traces)
    detector_inputs={n:{'path':paths[n],'hash':hashes[n]} for n in paths}
    paths={n:paths[n] for n in track_ids}
    hashes={n:hashes[n] for n in track_ids}
    routes = routing_specs(project, track_ids)
    gains = _GainCache(gain_processor, cache, rate, frames, refresh)
    inputs, input_hashes = _bus_inputs(project, routes, paths, hashes, cache, frames,
                                     refresh, implementation, gains)
    bus_paths, bus_hashes = {}, {}
    for name, path in inputs.items():
        bus_paths[name], bus_hashes[name] = _process(path, input_hashes[name],
            routes['buses'][name]['effects'], 'bus:' + name, project, cache, refresh,
            track_processor, mix_processor, effect_processor, identities,
            depth_processor=depth_processor,detectors=detector_inputs,traces=traces)
    returns, return_gains, return_keys = {}, {}, {}
    for name, path in bus_paths.items():
        bus = routes['buses'][name]
        if 'return_automation' in bus:
            path, key = gains.materialize(path, bus_hashes[name], bus['return_automation'])
            gains.returns[name] = key
            return_keys[name], return_gains[name] = {'curve': key}, 1.0
        else:
            return_keys[name] = {'audio': bus_hashes[name], 'gain_db': bus['gain_db']}
            return_gains[name] = 10 ** (bus['gain_db'] / 20)
        returns[name] = path
    master_lane = (compile_gain_lane(project.config['master_gain_automation'], **context(project), low=-60, high=12)
                   if 'master_gain_automation' in project.config else None)
    master_gain = 1.0 if master_lane else 10 ** (project.config['master_gain_db'] / 20)
    sum_key = digest({'tracks': hashes, 'direct_order': list(paths), 'returns': return_keys,
                      'master_gain': master_gain, 'implementation': implementation})
    arguments, graph, members = [], [], []
    for path in [*paths.values(), *returns.values()]:
        arguments += ['-i', str(path)]
    for index in range(len(paths)):
        members.append(f'[{index}:a]')
    for index, name in enumerate(returns, start=len(paths)):
        graph.append(f'[{index}:a]volume={return_gains[name]:.17g}[r{index}]')
        members.append(f'[r{index}]')
    graph.append(''.join(members) + f'amix=inputs={len(members)}:normalize=0:dropout_transition=0,'
                 f'volume={master_gain}[mix]')
    sum_path = cache / f'sum8-{sum_key}.wav'
    _audio_cache(sum_path, refresh, [*_ffmpeg(), *arguments, '-filter_complex_threads', '1',
        '-filter_complex', ';'.join(graph), '-map', '[mix]', '-c:a', 'pcm_f32le'])
    dry_path, dry_key = sum_path, sum_key
    automation_cache = {'sends': gains.sends, 'returns': gains.returns}
    if master_lane:
        dry_path, dry_key = gains.materialize(sum_path, sum_key, master_lane)
        automation_cache.update(master_mix=dry_key, master_stems={})
    full_stems, full_returns = {}, {}
    if stems:
        for group, sources, source_hashes, destination in (
                ('track', paths, hashes, full_stems), ('bus', returns, return_keys, full_returns)):
            for name, path in sources.items():
                gain = 1.0 if group == 'track' else return_gains[name]
                key = digest({'group': group, 'id': name, 'upstream': source_hashes[name],
                              'return_gain': gain, 'master_gain': master_gain, 'implementation': implementation})
                target = cache / f'contribution8-{key}.wav'
                filters = (f'volume={master_gain}' if group == 'track' else
                           f'volume={gain:.17g},volume={master_gain}')
                _audio_cache(target, refresh, [*_ffmpeg(), '-filter_threads', '1', '-i', str(path),
                             '-af', filters, '-c:a', 'pcm_f32le'])
                if master_lane:
                    target, key = gains.materialize(target, key, master_lane)
                    automation_cache['master_stems'][group + ':' + name] = key
                destination[name] = str(_crop(target, key, cache, first, last, project, refresh))
    master_spec = resolve_effects(project.config['master_effects'], project.config['tempo'],
                               **context(project), scope='master')
    mix_path, full_key = _process(dry_path, dry_key, master_spec, 'master', project, cache,
        refresh, track_processor, mix_processor, effect_processor, identities,
        depth_processor=depth_processor,detectors=detector_inputs,traces=traces)
    mix_path = _crop(mix_path, full_key, cache, first, last, project, refresh)
    dry_path = _crop(dry_path, dry_key, cache, first, last, project, refresh)
    key = digest({'full_mix': full_key, 'range': [first, last], 'implementation': implementation})
    if output:
        target = Path(output).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target != mix_path:
            shutil.copyfile(mix_path, target)
        mix_path = target
    controls = control_specs(project, track_ids)
    result = {'schema_version': 4, 'source_schema_version': project.config['schema_version'], 'render_hash': key,
        'project_hash': project.identity, 'backend': backend_identity, 'bars': [first, last],
        'tempo': project.config['tempo'], 'beats_per_bar': project.config['beats_per_bar'],
        'sample_rate': rate, 'frames': project.frame_at_bar(last + 1) - project.frame_at_bar(first),
        'mix': str(mix_path), 'dry_mix': str(dry_path), 'pre_master_mix': str(dry_path),
        'stems': full_stems, 'bus_stems': full_returns, 'track_cache': raw_hashes,
        'insert_cache': hashes, 'bus_input_cache': input_hashes, 'bus_cache': bus_hashes,
        'processed_buses': {name: str(path) for name, path in bus_paths.items()},
        'master_gain_db': project.config['master_gain_db'], 'master_effects': project.config['master_effects'],
        'master_controls': {'gain': master_lane, 'effects': master_spec},
        'track_effects': specs, 'routing': routes, 'continuous_parameters': controls,
        'control_timing': {'quantum_frames': 64, 'coincident_knots': 'last_value', 'tolerance_frames': 128},
        'effect_processors': identities, 'automation_cache': automation_cache,
        'gain_automation_processor': gains.identity, 'stem_stage': STEM_STAGE,
        'bus_stem_stage': BUS_STEM_STAGE, 'stem_sum_members': ['stems', 'bus_stems'],
        'stem_sum_target': 'dry_mix', 'stem_sum_to_mix_guaranteed': not master_spec['chain'],
        'stem_sum_to_pre_master_mix_guaranteed': True,
        'track_stems_alone_sum_to_pre_master_mix_guaranteed': not bus_paths, 'active_buses': list(bus_paths)}
    if project.config['schema_version']>=10:
        from .operators10 import specs as operator_specs
        result['schema_version']=5
        result['operator_instruments']={track['id']:{**operator_specs(project.instruments[track['instrument']]),
            'processing_sample_rate':rate*project.instruments[track['instrument']].get('quality',{}).get('oversample',1),
            'control_block_frames_processing':64,
            'control_quantum_output_frames':64//project.instruments[track['instrument']].get('quality',{}).get('oversample',1)}
            for track in project.tracks if track['id'] in track_ids and 'operators' in project.instruments[track['instrument']]}
    if project.config['schema_version']>=11:
        from .resonance11 import specs as resonance_specs
        result['schema_version']=6
        result['resonant_instruments']={track['id']:resonance_specs(project.instruments[track['instrument']])
            for track in project.tracks if track['id'] in track_ids and ('excitation' in project.instruments[track['instrument']] or project.instruments[track['instrument']].get('body_processors'))}
        result['voice_processing']={track['id']:{'processing_sample_rate':rate*project.instruments[track['instrument']].get('quality',{}).get('oversample',1),
            'control_quantum_output_frames':64//project.instruments[track['instrument']].get('quality',{}).get('oversample',1)} for track in project.tracks if track['id'] in track_ids}
    if project.config['schema_version']>=12:
        from .waveforms12 import specs as waveform_specs
        result['schema_version']=7
        result['waveform_instruments']={track['id']:waveform_specs(project.instruments[track['instrument']])
            for track in project.tracks if track['id'] in track_ids and ('spectrum' in project.instruments[track['instrument']] or project.instruments[track['instrument']].get('wave_processors'))}
        result['waveform_assets']=backend.asset_receipts(project,required_ids) if hasattr(backend,'asset_receipts') else {}
        if result['waveform_assets'] and hasattr(backend,'export_assets'):
            result['waveform_asset_archive']=backend.export_assets(project,result['waveform_assets'],cache/('waveform-assets-'+digest(result['waveform_assets'])+'.tar.gz'))
    if project.config['schema_version']>=13:
        from .granular13 import specs as granular_specs
        result['schema_version']=8
        result['granular_instruments']={track['id']:granular_specs(project.instruments[track['instrument']])
            for track in project.tracks if track['id'] in track_ids and 'granular' in project.instruments[track['instrument']]}
    if project.config['schema_version']>=14:
        result['schema_version']=9
        result['dynamics']={'contract':'dynamics-depth-v1','selection':detector_selection,
            'stages':{label:{k:v for k,v in record.items() if k!='trace_path'} for label,record in traces.items()}}
        result['dynamics_artifacts']={record['trace_artifact']:record['trace_path'] for record in traces.values() if 'trace_path' in record}
    if project.config['schema_version'] >= 15:
        from .source15 import summary, expression_specs, legacy_modulation_specs
        result.update(schema_version=10, performance={**summary(project),
                      'selected_tracks': track_ids, 'required_tracks': required_ids},
                      expressive_controls={t['id']: expression_specs(project, project.instruments[t['instrument']])
                                           for t in project.tracks if t['id'] in track_ids},
                      modulations={t['id']: legacy_modulation_specs(project, project.instruments[t['instrument']])
                                   for t in project.tracks if t['id'] in track_ids
                                   and project.instruments[t['instrument']].get('modulations')})
    manifest = cache / f'mix8-{key}-{project.identity}.json'
    manifest.write_text(json.dumps(result, indent=2) + '\n')
    result['manifest'] = str(manifest)
    return result
