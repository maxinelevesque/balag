"""Bounded streaming source-v8 effect controls; static chains retain their old backend."""
import importlib.metadata
import math
import shutil
import tempfile
from pathlib import Path
from typing import Protocol

from .errors import BalagError
from .project import digest, number
from .runtime import limit_threads, require_memory, serial_audio_job
from .track_effects import validate_track_effects

BLOCK_FRAMES = 8192
FILTER_CONTROL_FRAMES = 64
AUTOMATABLE = {'highpass': {'frequency': (10, 20000)},
               'lowpass': {'frequency': (10, 20000)},
               'saturate': {'drive_db': (0, 36), 'output_gain_db': (-60, 12)},
               'delay': {'wet': (0, 1), 'decay': (0, 1)}}


class AutomatedEffectProcessor(Protocol):
    def identity(self) -> dict: ...
    def process(self, source: Path, output: Path, resolved_chain: list, sample_rate: int,
                tempo: float, frames: int) -> None: ...


def validate_resolved_chain(chain, sample_rate, tempo, frames):
    """Check the processor boundary using only standard-library/source dependencies."""
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise BalagError('Effect automation needs an integer sample rate within 8000..96000.')
    number(tempo, 'tempo', 30, 300)
    if type(frames) is not int or frames < 1:
        raise BalagError('Effect automation needs a positive integer project frame count.')
    if not isinstance(chain, list) or len(chain) > 8:
        raise BalagError('Resolved effects must be an array of at most eight effects.')
    static = []
    for effect in chain:
        if not isinstance(effect, dict):
            raise BalagError('Resolved effects must be tables.')
        metadata = {'automation'} | ({'delay_frames', 'time_seconds', 'beat_delay'}
                                    if effect.get('op') == 'delay' else set())
        static.append({key: value for key, value in effect.items() if key not in metadata})
    canonical = validate_track_effects(static, sample_rate)
    result = []
    for original, effect in zip(chain, canonical):
        if effect['op'] == 'delay':
            if 'beat_delay' in original:
                if 'delay_frames' in original or 'time_seconds' in original:
                    raise BalagError('Beat-coordinate delay cannot also declare a fixed sample delay.')
                from .tempo_delay15 import validate as validate_beat_delay
                validate_beat_delay(original['beat_delay'], sample_rate, tempo, frames)
                effect['beat_delay'] = original['beat_delay']
            else:
                delay = original.get('delay_frames')
                expected = round(effect['time_beats'] * 60 / tempo * sample_rate)
                if type(delay) is not int or delay != expected or delay < 1:
                    raise BalagError('Resolved delay_frames must match the rounded tempo/sample delay.')
                effect['delay_frames'] = delay
        automation = original.get('automation', {})
        allowed = AUTOMATABLE[effect['op']]
        if not isinstance(automation, dict) or automation.keys() - allowed.keys():
            raise BalagError(f'Unsupported automated fields for {effect["op"]}; choose {sorted(allowed)}.')
        resolved = {}
        for field, lane in automation.items():
            if not isinstance(lane, dict) or not isinstance(lane.get('points'), list):
                raise BalagError('Effect controls require frame-resolved automation lanes.')
            if not 1 <= len(lane['points']) <= 64:
                raise BalagError('Effect controls require 1..64 automation points.')
            previous, points = -1, []
            for point in lane['points']:
                if not isinstance(point, dict):
                    raise BalagError('Resolved automation points must be tables.')
                frame = point.get('frame')
                if type(frame) is not int or not previous < frame <= frames:
                    raise BalagError('Automation sample frames must increase strictly within the project.')
                value = float(number(point.get('value'), field, *allowed[field]))
                if field == 'frequency' and value >= sample_rate / 2:
                    raise BalagError('Automated filter frequency must be below project Nyquist.')
                number(point.get('bar'), 'automation bar', 1, 257)
                points.append({**point, 'value': value})
                previous = frame
            resolved[field] = {**lane, 'points': points}
        effect['automation'] = resolved
        result.append(effect)
    return result


def _values(effect, field, start, count, np):
    lane = effect['automation'].get(field)
    if lane is None:
        return np.full(count, effect[field], dtype='float64')
    points = lane['points']
    return np.interp(np.arange(start, start + count, dtype='float64'),
                     [point['frame'] for point in points], [point['value'] for point in points])


def _biquad(op, frequency, sample_rate):
    """RBJ second-order Butterworth coefficients; state uses transposed DF-II."""
    omega = 2 * math.pi * frequency / sample_rate
    cosine = math.cos(omega)
    alpha = math.sin(omega) / math.sqrt(2)
    divisor = 1 + alpha
    if op == 'lowpass':
        b = [(1 - cosine) / 2, 1 - cosine, (1 - cosine) / 2]
    else:
        b = [(1 + cosine) / 2, -(1 + cosine), (1 + cosine) / 2]
    return [value / divisor for value in b], [1, -2 * cosine / divisor, (1 - alpha) / divisor]


def _stage(source, output, effect, sample_rate, frames, final, np, sf, signal):
    op = effect['op']
    if op == 'delay' and 'beat_delay' in effect:
        from .tempo_delay15 import stage
        return stage(source, output, effect, sample_rate, frames, final, np, sf)
    filter_state = np.zeros((2, 2), dtype='float64')
    history = None
    if op == 'delay':
        history = np.zeros((min(effect['taps'] * effect['delay_frames'], frames), 2), dtype='float64')
    with sf.SoundFile(source) as reader:
        if (reader.samplerate, reader.channels, len(reader)) != (sample_rate, 2, frames):
            raise BalagError('Automated effects require a complete fixed-length stereo project file.')
        with sf.SoundFile(output, mode='w', samplerate=sample_rate, channels=2,
                          format='WAV', subtype='FLOAT' if final else 'DOUBLE') as writer:
            for start in range(0, frames, BLOCK_FRAMES):
                block = reader.read(min(BLOCK_FRAMES, frames - start), dtype='float64', always_2d=True)
                if len(block) != min(BLOCK_FRAMES, frames - start):
                    raise BalagError('Source audio ended before its declared frame count.')
                count = len(block)
                if op == 'saturate':
                    drive = 10 ** (_values(effect, 'drive_db', start, count, np) / 20)
                    gain = 10 ** (_values(effect, 'output_gain_db', start, count, np) / 20)
                    result = np.tanh(block * drive[:, None]) * gain[:, None]
                elif op == 'delay':
                    wet = _values(effect, 'wet', start, count, np)
                    decay = _values(effect, 'decay', start, count, np)
                    result = block * (1 - wet[:, None])
                    positions = np.arange(start, start + count, dtype='int64')
                    for tap in range(1, effect['taps'] + 1):
                        wanted = positions - tap * effect['delay_frames']
                        delayed = np.zeros_like(block)
                        previous = (wanted >= 0) & (wanted < start)
                        current = wanted >= start
                        delayed[previous] = history[wanted[previous] % len(history)]
                        delayed[current] = block[wanted[current] - start]
                        coefficient = wet * decay ** (tap - 1)
                        result += delayed * coefficient[:, None]
                    # Write only the latest unique ring positions when a block exceeds history.
                    retained = min(count, len(history))
                    history[positions[-retained:] % len(history)] = block[-retained:]
                else:
                    result = np.empty_like(block)
                    for offset in range(0, count, FILTER_CONTROL_FRAMES):
                        frequency = float(_values(effect, 'frequency', start + offset, 1, np)[0])
                        b, a = _biquad(op, frequency, sample_rate)
                        stop = min(offset + FILTER_CONTROL_FRAMES, count)
                        result[offset:stop], filter_state = signal.lfilter(
                            b, a, block[offset:stop], axis=0, zi=filter_state)
                writer.write(result)


class StreamingEffectProcessor:
    def identity(self):
        try:
            versions = {name: importlib.metadata.version(name)
                        for name in ('numpy', 'scipy', 'soundfile')}
        except importlib.metadata.PackageNotFoundError as exc:
            raise BalagError('Install the declared numerical dependencies for automated effects.') from exc
        return {'name': 'streaming-automated-effects-v1', 'libraries': versions,
                'implementation': digest(Path(__file__).read_text()),
                'automation': digest(Path(__file__).with_name('automation8.py').read_text()),
                'beat_delay': digest([Path(__file__).with_name('tempo_delay15.py').read_text(),
                                      Path(__file__).with_name('musical_time.py').read_text()]),
                'block_frames': BLOCK_FRAMES, 'filter_control_frames': FILTER_CONTROL_FRAMES,
                'filter_state': 'transposed_df_ii_preserved'}

    @serial_audio_job
    def process(self, source, output, resolved_chain, sample_rate, tempo, frames):
        chain = validate_resolved_chain(resolved_chain, sample_rate, tempo, frames)
        source, output = Path(source), Path(output)
        if not chain:
            if source.resolve() != output.resolve():
                shutil.copyfile(source, output)
            return
        require_memory()
        limit_threads()
        import numpy as np
        import soundfile as sf
        from scipy import signal
        try:
            with tempfile.TemporaryDirectory(prefix='balag-effect-controls-', dir=output.parent) as folder:
                current = source
                for index, effect in enumerate(chain):
                    final = index == len(chain) - 1
                    target = Path(folder) / f'{index}.wav'
                    _stage(current, target, effect, sample_rate, frames, final, np, sf, signal)
                    if current != source:
                        current.unlink()
                    current = target
                current.replace(output)
        except (OSError, RuntimeError) as exc:
            raise BalagError(f'Cannot stream automated effects: {exc}') from exc
