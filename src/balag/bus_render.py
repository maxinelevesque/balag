"""Full-performance parallel shared returns, separate from synthesis and track inserts."""
import json
import shutil
import subprocess
from pathlib import Path

from .errors import BalagError
from .project import digest
from .progress import operation
from .runtime import executable, run_audio
from .routing import BUS_STEM_STAGE
from .track_effects import STEM_STAGE


def _audio_cache(path, refresh, command):
    """Publish complete WAVs only; leave no partial cache hit on interruption."""
    cached = not refresh and path.exists()
    with operation('audio-cache', item=path.stem, cache_path=path, cached=cached):
        if cached:
            return
        temporary = path.with_name(path.stem + '.tmp.wav')
        try:
            run_audio([*command, str(temporary)])
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _ffmpeg():
    return [executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1']


def _ffmpeg_version():
    try:
        return subprocess.run([executable('ffmpeg'), '-version'], capture_output=True,
                              text=True, timeout=10, check=True).stdout.splitlines()[0]
    except (subprocess.SubprocessError, IndexError, OSError) as exc:
        raise BalagError('Cannot identify ffmpeg for the shared bus-input cache.') from exc


class _GainCache:
    """Lazily materialize active curves without importing the gain backend for static projects."""

    def __init__(self, processor, cache, sample_rate, frames, refresh):
        self.processor = processor
        self.identity = None
        self.cache, self.sample_rate, self.frames, self.refresh = cache, sample_rate, frames, refresh
        self.sends, self.returns = {}, {}

    def materialize(self, source, source_hash, lane):
        if self.identity is None:
            if self.processor is None:
                from .gain_automation import FfmpegGainProcessor
                self.processor = FfmpegGainProcessor()
            self.identity = self.processor.identity()
        key = digest({'upstream': source_hash, 'lane': lane, 'processor': self.identity,
                      'sample_rate': self.sample_rate, 'frames': self.frames})
        path = self.cache / f'gain-{key}.wav'
        cached = not self.refresh and path.exists()
        with operation('gain-curve', item=key, cache_path=path, cached=cached):
            if not cached:
                temporary = path.with_name(path.stem + '.tmp.wav')
                try:
                    self.processor.process(source, temporary, lane, self.sample_rate, self.frames)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
        return path, key


def _bus_inputs(project, routing, track_paths, insert_hashes, cache, frames, refresh,
                implementation, gain_cache):
    """Each selected bus receives one weighted sum of complete post-insert tracks."""
    paths, hashes = {}, {}
    rate = project.config['sample_rate']
    ffmpeg_version = None
    for bus_id in sorted(routing['buses']):
        senders = {track_id: routing['sends'][track_id][bus_id]
                   for track_id in sorted(track_paths)
                   if bus_id in routing['sends'].get(track_id, {})}
        if not senders:
            continue
        if ffmpeg_version is None:
            ffmpeg_version = _ffmpeg_version()
        effective_senders, effective_paths, effective_gains = {}, {}, {}
        for track_id, send in senders.items():
            if 'automation' in send:
                path, automation_key = gain_cache.materialize(
                    track_paths[track_id], insert_hashes[track_id], send['automation'])
                gain_cache.sends.setdefault(track_id, {})[bus_id] = automation_key
                effective_senders[track_id] = {'automated_send': automation_key}
                effective_paths[track_id], effective_gains[track_id] = path, 1.0
            else:
                effective_senders[track_id] = {'insert_hash': insert_hashes[track_id], **send}
                effective_paths[track_id], effective_gains[track_id] = track_paths[track_id], send['gain']
        key = digest({'senders': effective_senders,
                      'rate': rate, 'frames': frames, 'routing_implementation': implementation,
                      'ffmpeg': ffmpeg_version})
        path = cache / f'bus-input-{key}.wav'
        inputs, filters = [], []
        for index, track_id in enumerate(senders):
            inputs += ['-i', str(effective_paths[track_id])]
            filters.append(f'[{index}:a]volume={effective_gains[track_id]:.17g}:precision=double[s{index}]')
        members = ''.join(f'[s{index}]' for index in range(len(senders)))
        filters.append(f'{members}amix=inputs={len(senders)}:normalize=0:dropout_transition=0,'
                       f'apad=whole_len={frames},atrim=end_sample={frames},asetpts=PTS-STARTPTS[bus]')
        command = [*_ffmpeg(), *inputs, '-filter_complex_threads', '1', '-filter_complex',
                   ';'.join(filters), '-map', '[bus]', '-ar', str(rate), '-ac', '2',
                   '-c:a', 'pcm_f32le', '-map_metadata', '-1']
        _audio_cache(path, refresh, command)
        paths[bus_id], hashes[bus_id] = path, key
    return paths, hashes


def _process_buses(project, routing, input_paths, input_hashes, cache, frames, refresh,
                   processor, processor_identity):
    """Run each shared effect chain once; gains belong to the later mix stage."""
    paths, hashes = {}, {}
    for bus_id, source in input_paths.items():
        effects = routing['buses'][bus_id]['effects']
        if not effects['chain']:
            paths[bus_id], hashes[bus_id] = source, input_hashes[bus_id]
            continue
        if processor_identity is None:
            from .track_effects import FfmpegTrackProcessor
            processor = processor or FfmpegTrackProcessor()
            processor_identity = processor.identity()
        key = digest({'bus_input': input_hashes[bus_id], 'effects': effects,
                      'processor': processor_identity, 'rate': project.config['sample_rate'],
                      'tempo': project.config['tempo'], 'frames': frames})
        path = cache / f'bus-{key}.wav'
        if refresh or not path.exists():
            temporary = path.with_name(path.stem + '.tmp.wav')
            try:
                processor.process(source, temporary, effects['chain'],
                                  project.config['sample_rate'], project.config['tempo'], frames)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        paths[bus_id], hashes[bus_id] = path, key
    return paths, hashes, processor_identity


def render_routed_dry(project, *, track_paths, track_hashes, insert_hashes, insert_specs,
                      backend_identity, track_processor, track_processor_identity,
                      cache, track_ids, first, last, stems, output, refresh, renderer_identity,
                      gain_processor=None):
    """Called only after raw sample validation and the existing raw/insert cache path."""
    from . import routing as routing_module
    routing = routing_module.routing_specs(project, track_ids=track_ids)
    implementation = {'routing': digest(Path(routing_module.__file__).read_text()),
                      'lowering': digest(Path(__file__).read_text())}
    rate = project.config['sample_rate']
    frames = round(project.duration_seconds * rate)
    gain_cache = _GainCache(gain_processor, cache, rate, frames, refresh)
    input_paths, input_hashes = _bus_inputs(project, routing, track_paths, insert_hashes,
                                          cache, frames, refresh, implementation, gain_cache)
    bus_paths, bus_hashes, processor_identity = _process_buses(
        project, routing, input_paths, input_hashes, cache, frames, refresh,
        track_processor, track_processor_identity)
    return_paths, return_gains, return_keys = {}, {}, {}
    for bus_id, path in bus_paths.items():
        bus = routing['buses'][bus_id]
        if 'return_automation' in bus:
            path, automation_key = gain_cache.materialize(
                path, bus_hashes[bus_id], bus['return_automation'])
            gain_cache.returns[bus_id] = automation_key
            return_keys[bus_id] = {'automated_return': automation_key}
            return_gains[bus_id] = 1.0
        else:
            return_keys[bus_id] = {'cache': bus_hashes[bus_id], 'return_gain_db': bus['gain_db']}
            return_gains[bus_id] = 10 ** (bus['gain_db'] / 20)
        return_paths[bus_id] = path
    # Track order stays the legacy order, so an empty routing is the v5 calculation.
    # New parallel return contributions always use stable bus-ID order.
    key = digest({'tracks': insert_hashes, 'direct_order': list(track_paths),
                  'buses': return_keys,
                  'master_gain_db': project.config['master_gain_db'], 'range': [first, last],
                  'renderer': renderer_identity, 'routing_implementation': implementation})
    start = project.frame_at_bar(first)
    end = project.frame_at_bar(last + 1)
    crop = f'atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS'
    master_gain = 10 ** (project.config['master_gain_db'] / 20)
    inputs = []
    for path in [*track_paths.values(), *return_paths.values()]:
        inputs += ['-i', str(path)]
    filters, members = [], []
    for index in range(len(track_paths)):
        members.append(f'[{index}:a]')
    for index, bus_id in enumerate(return_paths, start=len(track_paths)):
        gain = return_gains[bus_id]
        filters.append(f'[{index}:a]volume={gain:.17g}[return{index}]')
        members.append(f'[return{index}]')
    filters.append(''.join(members) + f'amix=inputs={len(members)}:normalize=0:'
                   f'dropout_transition=0,volume={master_gain},{crop}[mix]')
    mix_path = cache / f'mix-{key}.wav'
    _audio_cache(mix_path, refresh,
                 [*_ffmpeg(), *inputs, '-filter_complex_threads', '1', '-filter_complex',
                  ';'.join(filters), '-map', '[mix]', '-c:a', 'pcm_f32le'])
    stem_paths, bus_stem_paths = {}, {}
    if stems:
        for track_id, path in track_paths.items():
            stem_path = cache / f'stem-{insert_hashes[track_id]}-{key}.wav'
            _audio_cache(stem_path, refresh,
                         [*_ffmpeg(), '-i', str(path), '-af', f'volume={master_gain},{crop}',
                          '-c:a', 'pcm_f32le'])
            stem_paths[track_id] = str(stem_path)
        for bus_id, path in return_paths.items():
            stem_path = cache / f'bus-stem-{bus_id}-{bus_hashes[bus_id]}-{key}.wav'
            gain = return_gains[bus_id]
            _audio_cache(stem_path, refresh,
                         [*_ffmpeg(), '-i', str(path), '-af',
                          f'volume={gain:.17g},volume={master_gain},{crop}', '-c:a', 'pcm_f32le'])
            bus_stem_paths[bus_id] = str(stem_path)
    if output:
        target = Path(output).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if target != mix_path:
            shutil.copyfile(mix_path, target)
        mix_path = target
    result = {
        'schema_version': 4, 'source_schema_version': project.config['schema_version'],
        'render_hash': key, 'project_hash': project.identity, 'backend': backend_identity,
        'bars': [first, last], 'tempo': project.config['tempo'],
        'beats_per_bar': project.config['beats_per_bar'], 'sample_rate': rate,
        'frames': end - start, 'mix': str(mix_path), 'stems': stem_paths,
        'bus_stems': bus_stem_paths, 'track_cache': track_hashes, 'insert_cache': insert_hashes,
        'bus_input_cache': input_hashes, 'bus_cache': bus_hashes,
        'track_effects': insert_specs, 'track_processor': track_processor_identity,
        'bus_processor': processor_identity, 'master_gain_db': project.config['master_gain_db'],
        'master_effects': [], 'dry_mix': str(mix_path), 'pre_master_mix': str(mix_path),
        'stem_stage': STEM_STAGE, 'bus_stem_stage': BUS_STEM_STAGE,
        'stem_sum_members': ['stems', 'bus_stems'], 'stem_sum_target': 'dry_mix',
        'stem_sum_to_mix_guaranteed': True, 'stem_sum_to_pre_master_mix_guaranteed': True,
        'track_stems_alone_sum_to_pre_master_mix_guaranteed': not bus_paths,
        'active_buses': list(bus_paths), 'routing': routing,
    }
    if project.config['schema_version'] >= 7:
        result.update(automation_cache={'sends': gain_cache.sends, 'returns': gain_cache.returns},
                      gain_automation_processor=gain_cache.identity)
    manifest = cache / f'mix-{key}-{project.identity}.json'
    manifest.write_text(json.dumps(result, indent=2) + '\n')
    result['manifest'] = str(manifest)
    return result
