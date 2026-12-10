"""Content-addressed serial stems; bar ranges crop the identical full performance."""
import json
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

from .errors import BalagError
from .project import digest
from .progress import operation
from .runtime import executable, limit_threads, require_memory, run_audio, serial_audio_job
from .circuit_runtime import render_binding


def bar_range(value, maximum):
    if value is None:
        return 1, maximum
    try:
        first, last = (int(x) for x in value.split("-"))
        if 1 <= first <= last <= maximum:
            return first, last
    except (ValueError, AttributeError):
        pass
    raise BalagError(f"Use --bars FIRST-LAST within 1-{maximum} (inclusive).")


@serial_audio_job
@render_binding
def render(project, *, stems=False, solo=None, bars=None, output=None, backend=None, refresh=False,
           cache_directory=None, mix_processor=None, track_processor=None, gain_processor=None, effect_processor=None, depth_processor=None):
    require_memory()
    limit_threads()
    source_version = project.config['schema_version']
    if source_version >= 23:
        from .ir_assets23 import project_bindings
        project_bindings(project)
    if source_version >= 8:
        from .render8 import render_production
        return render_production(project, stems=stems, solo=solo, bars=bars, output=output,
            backend=backend, refresh=refresh, cache_directory=cache_directory,
            mix_processor=mix_processor, track_processor=track_processor,
            gain_processor=gain_processor, effect_processor=effect_processor, depth_processor=depth_processor)
    if source_version == 1 and 'master_effects' in project.config:
        raise BalagError('master_effects requires opt-in source schema_version = 2.')
    if source_version >= 2:
        from .mix import validate_master_effects
        effects = validate_master_effects(project.config.get('master_effects', []),
                                          project.config['sample_rate'])
        if effects:
            return _render_master(project, effects, stems=stems, solo=solo, bars=bars,
                                  output=output, backend=backend, refresh=refresh,
                                  cache_directory=cache_directory, processor=mix_processor,
                                  track_processor=track_processor, gain_processor=gain_processor)
    return _render_dry(project, stems=stems, solo=solo, bars=bars, output=output,
                       backend=backend, refresh=refresh, cache_directory=cache_directory,
                       track_processor=track_processor, gain_processor=gain_processor)


def _render_dry(project, *, stems=False, solo=None, bars=None, output=None, backend=None,
                refresh=False, cache_directory=None, track_processor=None, gain_processor=None):
    """Lower unprocessed stems with the original source version and event controls."""
    source_version = project.config['schema_version']
    if source_version >= 6 and solo and solo.startswith('bus:'):
        raise BalagError('Bus-only solo is not supported; audition the exported bus_stems WAV. '
                         'Use --solo track:ID for a track and its shared returns.')
    if backend is None:
        from .backends.supercollider import SuperCollider
        backend = SuperCollider()
    identity = backend.identity()
    first, last = bar_range(bars, project.config["bars"])
    track_ids = [t["id"] for t in project.tracks]
    if solo:
        solo = solo.removeprefix("track:")
        if solo not in track_ids:
            raise BalagError(f"Unknown track:{solo}; choose {', '.join(track_ids)}.")
        track_ids = [solo]
    cache = Path(cache_directory).resolve() if cache_directory else project.root / ".balag-cache" / "renders"
    cache.mkdir(parents=True, exist_ok=True)
    track_paths, track_hashes = _raw_tracks(project, track_ids, cache, backend, identity, refresh)
    insert_hashes, insert_specs, processor_identity = {}, {}, None
    if source_version >= 5:
        from .track_effects import FfmpegTrackProcessor, track_effect_specs
        frames = round(project.duration_seconds * project.config['sample_rate'])
        for track_id in track_ids:
            track = next(t for t in project.tracks if t['id'] == track_id)
            spec = track_effect_specs(track.get('effects', []), project.config['tempo'],
                                      project.config['sample_rate'])
            insert_specs[track_id] = spec
            if not spec['chain']:
                insert_hashes[track_id] = track_hashes[track_id]
                continue
            if processor_identity is None:
                track_processor = track_processor or FfmpegTrackProcessor()
                processor_identity = track_processor.identity()
            insert_key = digest({'raw_track': track_hashes[track_id], 'effects': spec,
                                 'tempo': project.config['tempo'],
                                 'rate': project.config['sample_rate'], 'frames': frames,
                                 'processor': processor_identity})
            path = cache / f'insert-{insert_key}.wav'
            if refresh or not path.exists():
                temporary = cache / f'insert-{insert_key}.tmp.wav'
                try:
                    track_processor.process(track_paths[track_id], temporary, spec['chain'],
                                            project.config['sample_rate'], project.config['tempo'],
                                            frames)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
            track_paths[track_id], insert_hashes[track_id] = path, insert_key
    if source_version >= 6:
        from .bus_render import render_routed_dry
        return render_routed_dry(
            project, track_paths=track_paths, track_hashes=track_hashes,
            insert_hashes=insert_hashes, insert_specs=insert_specs, backend_identity=identity,
            track_processor=track_processor, track_processor_identity=processor_identity,
            cache=cache, track_ids=track_ids, first=first, last=last, stems=stems,
            output=output, refresh=refresh, renderer_identity=digest(Path(__file__).read_text()),
            gain_processor=gain_processor)
    key = digest({"tracks": insert_hashes if source_version >= 5 else track_hashes,
                  "master_gain_db": project.config["master_gain_db"],
                  "range": [first, last], "renderer": digest(Path(__file__).read_text())})
    mix_path = cache / f"mix-{key}.wav"
    stem_paths = {}
    rate = project.config["sample_rate"]
    start = project.frame_at_bar(first)
    end = project.frame_at_bar(last + 1)
    crop = f"atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS"
    gain = 10 ** (project.config["master_gain_db"] / 20)
    if refresh or not mix_path.exists():
        with tempfile.TemporaryDirectory(prefix="balag-mix-") as tmp:
            inputs = []
            for path in track_paths.values():
                inputs += ["-i", str(path)]
            n = len(track_paths)
            graph = "".join(f"[{i}:a]" for i in range(n))
            graph += f"amix=inputs={n}:normalize=0:dropout_transition=0,volume={gain},{crop}[mix]"
            temp = Path(tmp) / "mix.wav"
            run_audio([executable("ffmpeg"), "-v", "error", "-nostdin", "-y", "-threads", "1",
                       *inputs, "-filter_complex_threads", "1", "-filter_complex", graph,
                       "-map", "[mix]", "-c:a", "pcm_f32le", str(temp)])
            shutil.copyfile(temp, mix_path)
    if stems:
        for track_id, path in track_paths.items():
            stem_path = cache / f"stem-{track_hashes[track_id]}-{key}.wav"
            if refresh or not stem_path.exists():
                run_audio([executable("ffmpeg"), "-v", "error", "-nostdin", "-y", "-threads", "1",
                           "-i", str(path), "-af", f"volume={gain},{crop}",
                           "-c:a", "pcm_f32le", str(stem_path)])
            stem_paths[track_id] = str(stem_path)
    if output:
        target = Path(output).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target != mix_path:
            shutil.copyfile(mix_path, target)
        mix_path = target
    result = {"schema_version": 1, "render_hash": key, "project_hash": project.identity,
              "backend": identity, "bars": [first, last], "tempo": project.config["tempo"],
              "beats_per_bar": project.config["beats_per_bar"], "sample_rate": rate,
              "frames": end - start, "mix": str(mix_path), "stems": stem_paths,
              "track_cache": track_hashes, "master_gain_db": project.config["master_gain_db"]}
    if source_version >= 2:
        result.update(schema_version=2, source_schema_version=source_version, master_effects=[],
                      dry_mix=str(mix_path), stem_stage='post_master_gain_pre_effects',
                      stem_sum_target='dry_mix', stem_sum_to_mix_guaranteed=True)
    if source_version >= 5:
        from .track_effects import STEM_STAGE
        result.update(schema_version=3, insert_cache=insert_hashes, track_effects=insert_specs,
                      track_processor=processor_identity, pre_master_mix=str(mix_path),
                      stem_stage=STEM_STAGE, stem_sum_to_pre_master_mix_guaranteed=True)
    manifest = cache / (f'mix-{key}-{project.identity}.json' if source_version >= 2
                        else f'mix-{key}.json')
    manifest.write_text(json.dumps(result, indent=2) + "\n")
    result["manifest"] = str(manifest)
    return result


def _render_master(project, effects, *, stems, solo, bars, output, backend, refresh,
                   cache_directory, processor, track_processor=None, gain_processor=None):
    """Run stateful processing over the full performance, then crop; stems remain dry."""
    from .mix import FfmpegMixProcessor
    first, last = bar_range(bars, project.config['bars'])
    dry_project = replace(project, config={**project.config, 'master_effects': []})
    # Call dry lowering directly; preserve v3 controls and the outer audio lock.
    whole = [first, last] == [1, project.config['bars']]
    full = _render_dry(dry_project, solo=solo, stems=stems if whole else False,
                  backend=backend, refresh=refresh,
                  cache_directory=cache_directory, track_processor=track_processor,
                  gain_processor=gain_processor)
    selected = full if whole else _render_dry(dry_project, solo=solo, bars=bars, stems=stems,
                                         backend=backend, refresh=refresh,
                                         cache_directory=cache_directory, track_processor=track_processor,
                                         gain_processor=gain_processor)
    cache = Path(full['manifest']).parent
    processor = processor or FfmpegMixProcessor()
    processor_identity = processor.identity()
    full_key = digest({'dry_render_hash': full['render_hash'], 'master_effects': effects,
                       'processor': processor_identity})
    processed = cache / f'master-{full_key}.wav'
    if refresh or not processed.exists():
        temporary = cache / f'master-{full_key}.tmp.wav'
        try:
            processor.process(Path(full['mix']), temporary, effects, project.config['sample_rate'])
            temporary.replace(processed)
        finally:
            temporary.unlink(missing_ok=True)
    key = digest({'processed_full': full_key, 'range': [first, last],
                  'renderer': digest(Path(__file__).read_text())})
    if [first, last] == [1, project.config['bars']]:
        mix = processed
    else:
        mix = cache / f'mix-{key}.wav'
        if refresh or not mix.exists():
            start = project.frame_at_bar(first)
            end = project.frame_at_bar(last + 1)
            temporary = cache / f'mix-{key}.tmp.wav'
            try:
                run_audio([executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1',
                           '-filter_threads', '1', '-i', str(processed), '-af',
                           f'atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS',
                           '-c:a', 'pcm_f32le', str(temporary)])
                temporary.replace(mix)
            finally:
                temporary.unlink(missing_ok=True)
    if output:
        target = Path(output).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target != mix:
            shutil.copyfile(mix, target)
        mix = target
    result = {**selected, 'schema_version': 2, 'source_schema_version': project.config['schema_version'],
              'project_hash': project.identity, 'dry_project_hash': dry_project.identity,
              'render_hash': key, 'mix': str(mix), 'dry_mix': selected['mix'],
              'master_effects': effects, 'mix_processor': processor_identity,
              'processed_full_hash': full_key, 'stem_stage': 'post_master_gain_pre_effects',
              'stem_sum_target': 'dry_mix', 'stem_sum_to_mix_guaranteed': False}
    if project.config['schema_version'] >= 5:
        from .track_effects import STEM_STAGE
        result.update(schema_version=3, pre_master_mix=selected['mix'], stem_stage=STEM_STAGE,
                      stem_sum_to_pre_master_mix_guaranteed=True)
    if project.config['schema_version'] >= 6:
        # Retain both direct tracks and parallel returns from the selected dry render.
        result.update(schema_version=4, stem_stage=selected['stem_stage'],
                      bus_stem_stage=selected['bus_stem_stage'],
                      stem_sum_members=['stems', 'bus_stems'],
                      track_stems_alone_sum_to_pre_master_mix_guaranteed=
                          selected['track_stems_alone_sum_to_pre_master_mix_guaranteed'])
    manifest = cache / f'mix-{key}-{project.identity}.json'
    result.pop('manifest', None)
    manifest.write_text(json.dumps(result, indent=2) + '\n')
    result['manifest'] = str(manifest)
    return result


def _raw_track_plan(project, track_ids, identity):
    """One pure key algorithm shared by preflight planning and actual rendering.

    Asset bytes are streamed; no backend/tool lookup or numerical imports occur.
    Keep the historical serialized key inputs/order intact for existing caches.
    """
    if (not isinstance(identity, dict) or not identity or len(set(track_ids)) != len(track_ids)
            or not set(track_ids) <= {track['id'] for track in project.tracks}):
        raise BalagError('Raw key planning requires an explicit backend identity and unique existing track IDs.')
    events = project.score()["events"]
    performances = project.performed() if project.config['schema_version'] >= 15 else None
    keys = {}
    for track_id in track_ids:
        track = next(t for t in project.tracks if t["id"] == track_id)
        patch = project.instruments[track["instrument"]]
        sample_hash = None
        from .instrument_assets import playback_sample
        if 'multisample' in patch:
            from .sampler16 import resolve_track
            sampled = resolve_track(project, track, performances[track_id])
            sample_hash = {'contract': 'multisample-raw-inputs-v1',
                'execution_id': sampled['execution_id'], 'assets': sampled['assets']}
        asset_id = playback_sample(patch) if 'multisample' not in patch else None
        if asset_id is not None:
            from .assets import load_asset
            from hashlib import file_digest
            sample = load_asset(project.root, asset_id)
            if sample["kind"] != "sample":
                raise BalagError("Only promoted samples may be used in instruments.")
            with (project.root / sample["path"]).open('rb') as sample_stream:
                sample_hash = file_digest(sample_stream,'sha256').hexdigest()
        key = digest({"backend": identity, "patch": patch, "sample_hash": sample_hash,
                      "events": ([e for e in events if e["track"] == track_id] if performances is None
                                 else {'performed_execution': performances[track_id].execution_identity}),
                      "tempo": project.config["tempo"], "bars": project.config["bars"],
                      "beats": project.config["beats_per_bar"], "rate": project.config["sample_rate"]})
        if performances is not None:
            key = digest({'raw': key, 'performance_execution': performances[track_id].execution_identity})
        if project.config['schema_version'] >= 8:
            from .automation8 import control_specs
            controls = control_specs(project, [track_id]).get(track_id)
            if controls:
                key = digest({'raw': key, 'continuous_parameters': controls})
        if project.config['schema_version'] >= 20 and 'circuit_variation' in patch:
            from .circuit_variation import SEED_VERSION
            key = digest({'raw':key,'physical_component_seed':{
                'algorithm':SEED_VERSION,'project_seed':project.config['seed']}})
        keys[track_id] = key
    return keys, performances


def raw_track_keys(project, track_ids, backend_identity):
    """Exact raw key prediction under a declared backend, without executing it."""
    return _raw_track_plan(project, track_ids, backend_identity)[0]


def _raw_tracks(project, track_ids, cache, backend, identity, refresh):
    track_paths, track_hashes = {}, {}
    keys, performances = _raw_track_plan(project, track_ids, identity)
    if performances is not None and not callable(getattr(backend, 'render_performed_track', None)):
        raise BalagError('Source15 requires the backend explicit performed-track capability.')
    for track_index, track_id in enumerate(track_ids, 1):
        key = keys[track_id]
        path = cache / f"{key}.wav"
        cached = not refresh and path.exists()
        with operation('synthesis', item='track:' + track_id, current=track_index,
                       total=len(track_ids), cache_path=path, cached=cached):
            if not cached:
                temporary = cache / f"{key}.tmp.wav"
                try:
                    if performances is None:
                        backend.render_track(project, track_id, temporary)
                    else:
                        backend.render_performed_track(project, track_id, performances[track_id], temporary)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
        track_paths[track_id], track_hashes[track_id] = path, key
    return track_paths, track_hashes
