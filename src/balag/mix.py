"""Backend-neutral master-effect vocabulary and an offline ffmpeg lowering."""
import shutil
import subprocess
from pathlib import Path
from typing import Protocol

from .errors import BalagError
from .project import digest, fields, identifier, number
from .runtime import executable, run_audio, serial_audio_job


class MixProcessor(Protocol):
    def identity(self) -> dict: ...
    def process(self, source: Path, output: Path, effects: list, sample_rate: int) -> None: ...


def validate_master_effects(effects, sample_rate):
    """Return canonical effects without importing an audio engine or numeric stack."""
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise BalagError('Master processing needs an integer sample_rate within 8000..96000.')
    if not isinstance(effects, list) or len(effects) > 8:
        raise BalagError('master_effects must be an array of at most eight effects.')
    result, ids = [], set()
    for effect in effects:
        if not isinstance(effect, dict):
            raise BalagError('Each master effect must be a table with id and op.')
        op = effect.get('op')
        if op in ('highpass', 'lowpass'):
            fields(effect, {'id', 'op', 'frequency'}, {'id', 'op', 'frequency'}, 'master effect')
            frequency = float(number(effect['frequency'], 'master filter frequency', 10, 20000))
            if frequency >= sample_rate / 2:
                raise BalagError('Master filter frequency must be below the project Nyquist frequency.')
            normalized = {'id': effect['id'], 'op': op, 'frequency': frequency}
        elif op == 'saturate':
            fields(effect, {'id', 'op', 'drive_db', 'output_gain_db'}, {'id', 'op'}, 'master effect')
            normalized = {'id': effect['id'], 'op': op,
                          'drive_db': float(number(effect.get('drive_db', 0), 'drive_db', 0, 36)),
                          'output_gain_db': float(number(effect.get('output_gain_db', 0),
                                                         'output_gain_db', -60, 12))}
        else:
            raise BalagError('Unknown master effect; supported ops: highpass, lowpass, saturate.')
        identifier(effect['id'], 'master effect ID')
        if effect['id'] in ids:
            raise BalagError(f"Duplicate master effect ID {effect['id']}.")
        ids.add(effect['id'])
        result.append(normalized)
    return result


class FfmpegMixProcessor:
    """Causal stereo filters; tanh acts independently on each channel, with no normalization."""

    def identity(self):
        try:
            version = subprocess.run([executable('ffmpeg'), '-version'], capture_output=True,
                                     text=True, timeout=10, check=True).stdout.splitlines()[0]
        except (subprocess.SubprocessError, IndexError, OSError) as exc:
            raise BalagError('Cannot identify ffmpeg for the master-processing cache.') from exc
        return {'name': 'ffmpeg-master-v1', 'ffmpeg': version,
                'implementation': digest(Path(__file__).read_text())}

    @serial_audio_job
    def process(self, source, output, effects, sample_rate):
        effects = validate_master_effects(effects, sample_rate)
        if not effects:
            shutil.copyfile(source, output)
            return
        filters = ['aformat=sample_fmts=dbl:channel_layouts=stereo']
        for effect in effects:
            if effect['op'] in ('highpass', 'lowpass'):
                filters.append(f"{effect['op']}=f={effect['frequency']:.17g}:p=2:t=q:w=0.7071067811865476:r=f64")
            else:
                drive = 10 ** (effect['drive_db'] / 20)
                gain = 10 ** (effect['output_gain_db'] / 20)
                channels = [f'tanh(val({channel})*{drive:.17g})*{gain:.17g}' for channel in (0, 1)]
                filters.append('aeval=exprs=' + '|'.join(channels) + ':channel_layout=stereo')
        run_audio([executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1',
                   '-filter_threads', '1', '-protocol_whitelist', 'file', '-i', str(source),
                   '-map', '0:a:0', '-vn', '-af', ','.join(filters), '-ar', str(sample_rate),
                   '-ac', '2', '-c:a', 'pcm_f32le', '-map_metadata', '-1', str(output)])
