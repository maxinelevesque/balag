"""Backend-neutral per-track inserts, lowered as bounded streaming ffmpeg filters."""
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Protocol

from .errors import BalagError
from .mix import validate_master_effects
from .project import digest, fields, identifier, number
from .runtime import executable, run_audio, serial_audio_job

STAGE = 'post_event_gain_pan_pre_master_gain'
TAIL_POLICY = 'continue_across_bars_truncate_at_project_end'
STEM_STAGE = 'post_track_inserts_post_master_gain_pre_master_effects'


class TrackProcessor(Protocol):
    def identity(self) -> dict: ...
    def process(self, source: Path, output: Path, effects: list, sample_rate: int,
                tempo: float, frames: int) -> None: ...


def validate_track_effects(effects, sample_rate):
    """Canonicalize only explicit chains; no numerical/audio imports or source mutation."""
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise BalagError('Track processing needs an integer sample_rate within 8000..96000.')
    if not isinstance(effects, list) or len(effects) > 8:
        raise BalagError('Track effects must be an array of at most eight effects.')
    result, ids = [], set()
    for effect in effects:
        if not isinstance(effect, dict):
            raise BalagError('Each track effect must be a table with id and op.')
        if effect.get('op') == 'delay':
            fields(effect, {'id', 'op', 'time_beats', 'taps', 'decay', 'wet'},
                   {'id', 'op', 'time_beats'}, 'track delay')
            taps = effect.get('taps', 3)
            if type(taps) is not int or not 1 <= taps <= 8:
                raise BalagError('Delay taps must be an integer within 1..8.')
            normalized = {'id': effect['id'], 'op': 'delay',
                          'time_beats': float(number(effect['time_beats'], 'time_beats', 0.125, 8)),
                          'taps': taps,
                          'decay': float(number(effect.get('decay', 0.5), 'decay', 0, 1)),
                          'wet': float(number(effect.get('wet', 0.25), 'wet', 0, 1))}
            identifier(effect['id'], 'track effect ID')
        elif effect.get('op') in ('highpass', 'lowpass', 'saturate'):
            normalized = validate_master_effects([effect], sample_rate)[0]
        else:
            raise BalagError('Unknown track effect; supported ops: highpass, lowpass, saturate, delay.')
        if effect['id'] in ids:
            raise BalagError(f"Duplicate track effect ID {effect['id']}.")
        ids.add(effect['id'])
        result.append(normalized)
    return result


def track_effect_specs(effects, tempo, sample_rate):
    """Score/cache timing is the actual rounded delay, in quarter-note beats."""
    number(tempo, 'tempo', 30, 300)
    chain = validate_track_effects(effects, sample_rate)
    resolved = []
    for effect in chain:
        item = dict(effect)
        if effect['op'] == 'delay':
            frames = round(effect['time_beats'] * 60 / tempo * sample_rate)
            item.update(delay_frames=frames, time_seconds=frames / sample_rate)
        resolved.append(item)
    return {'chain': chain, 'resolved_chain': resolved, 'stage': STAGE,
            'tail_policy': TAIL_POLICY, 'time_origin': 'project_start',
            'delay_mode': 'finite_feedforward_same_channel'}


def filter_graph(effects, sample_rate, tempo, frames):
    """At most nine streams per delay; no long impulse array or feedback state."""
    if type(frames) is not int or frames < 1:
        raise BalagError('Track processing frames must be a positive integer.')
    resolved = track_effect_specs(effects, tempo, sample_rate)['resolved_chain']
    graph = ['[0:a]aformat=sample_fmts=dbl:channel_layouts=stereo[in0]']
    for index, effect in enumerate(resolved):
        source, target = f'in{index}', f'in{index + 1}'
        op = effect['op']
        if op in ('highpass', 'lowpass'):
            graph.append(f'[{source}]{op}=f={effect["frequency"]:.17g}:p=2:t=q:'
                         f'w=0.7071067811865476:r=f64[{target}]')
        elif op == 'saturate':
            drive = 10 ** (effect['drive_db'] / 20)
            gain = 10 ** (effect['output_gain_db'] / 20)
            channels = '|'.join(f'tanh(val({channel})*{drive:.17g})*{gain:.17g}'
                                for channel in (0, 1))
            graph.append(f'[{source}]aeval=exprs={channels}:channel_layout=stereo[{target}]')
        else:
            taps, wet = effect['taps'], effect['wet']
            graph.append(f'[{source}]asplit=2[d{index}_0][next{index}_1]')
            graph.append(f'[d{index}_0]volume={1 - wet:.17g}:precision=double[v{index}_0]')
            # Share each one-step delay with later taps rather than allocating k*D
            # samples independently for every tap. Only taps*D stereo state is live.
            for tap in range(1, taps + 1):
                delayed = f'[next{index}_{tap}]adelay={effect["delay_frames"]}S:all=1'
                if tap < taps:
                    graph.append(f'{delayed},asplit=2[d{index}_{tap}][next{index}_{tap + 1}]')
                else:
                    graph.append(f'{delayed}[d{index}_{tap}]')
                gain = wet * effect['decay'] ** (tap - 1)
                graph.append(f'[d{index}_{tap}]volume={gain:.17g}:precision=double[v{index}_{tap}]')
            inputs = ''.join(f'[v{index}_{tap}]' for tap in range(taps + 1))
            graph.append(f'{inputs}amix=inputs={taps + 1}:normalize=0:dropout_transition=0,'
                         f'atrim=end_sample={frames}[{target}]')
    graph.append(f'[in{len(resolved)}]apad=whole_len={frames},atrim=end_sample={frames},'
                 'asetpts=PTS-STARTPTS[out]')
    return ';'.join(graph)


class FfmpegTrackProcessor:
    def identity(self):
        try:
            version = subprocess.run([executable('ffmpeg'), '-version'], capture_output=True,
                                     text=True, timeout=10, check=True).stdout.splitlines()[0]
        except (subprocess.SubprocessError, IndexError, OSError) as exc:
            raise BalagError('Cannot identify ffmpeg for the track-insert cache.') from exc
        return {'name': 'ffmpeg-track-inserts-v1', 'ffmpeg': version,
                'implementation': digest(Path(__file__).read_text()),
                'master_vocabulary': digest(Path(__file__).with_name('mix.py').read_text())}

    @serial_audio_job
    def process(self, source, output, effects, sample_rate, tempo, frames):
        effects = validate_track_effects(effects, sample_rate)
        if not effects:
            shutil.copyfile(source, output)
            return
        # Each stage is streamed separately to bound memory regardless of chain length.
        # Intermediate double PCM avoids rounding between operations; the final file
        # uses the same float32 contribution format as backend tracks and master audio.
        with tempfile.TemporaryDirectory(prefix='balag-inserts-', dir=output.parent) as directory:
            current = source
            for index, effect in enumerate(effects):
                final = index == len(effects) - 1
                target = output if final else Path(directory) / f'{index}.wav'
                graph = filter_graph([effect], sample_rate, tempo, frames)
                run_audio([executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1',
                           '-filter_complex_threads', '1', '-protocol_whitelist', 'file',
                           '-i', str(current), '-filter_complex', graph, '-map', '[out]', '-vn',
                           '-ar', str(sample_rate), '-ac', '2',
                           '-c:a', 'pcm_f32le' if final else 'pcm_f64le',
                           '-map_metadata', '-1', str(target)])
                if current != source:
                    current.unlink()
                current = target
