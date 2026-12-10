"""Optional bounded vectorized gain processor; existing rendering defaults are unchanged."""
import importlib.metadata
import tempfile
from pathlib import Path

from .errors import BalagError
from .gain_automation import POLICY, gain_filter
from .project import digest
from .runtime import limit_threads, require_memory, serial_audio_job

BLOCK_FRAMES = 8192


def validate_stream_lane(lane, sample_rate, frames):
    """Use the existing public gain bounds/point checks without importing DSP libraries."""
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise BalagError('Sample gain processing needs an integer sample rate within 8000..96000.')
    if type(frames) is not int or frames < 1:
        raise BalagError('Sample gain processing needs a positive integer frame count.')
    gain_filter(lane)
    points = tuple((point['frame'], float(point['gain_db'])) for point in lane['points'])
    if points[-1][0] > frames:
        raise BalagError('Gain automation sample frames must lie within the complete project.')
    return points


class StreamingGainProcessor:
    """Interpolate one float64 curve per block and share it between stereo channels."""

    def identity(self):
        try:
            versions = {name: importlib.metadata.version(name) for name in ('numpy', 'soundfile')}
        except importlib.metadata.PackageNotFoundError as exc:
            raise BalagError('Install the declared dependencies for streaming sample gain.') from exc
        return {'name': 'streaming-sample-gain-v1', 'libraries': versions,
                'implementation': digest(Path(__file__).read_text()),
                'gain_contract': digest(Path(__file__).with_name('gain_automation.py').read_text()),
                'policy': dict(POLICY), 'block_frames': BLOCK_FRAMES,
                'interpolation_precision': 'float64', 'output_precision': 'float32'}

    @serial_audio_job
    def process(self, source, output, lane, sample_rate, frames):
        points = validate_stream_lane(lane, sample_rate, frames)
        source, output = Path(source), Path(output)
        require_memory()
        limit_threads()
        import numpy as np
        import soundfile as sf
        try:
            with sf.SoundFile(source) as reader:
                if (reader.samplerate, reader.channels, len(reader)) != (sample_rate, 2, frames):
                    raise BalagError('Streaming gain requires a complete fixed-length stereo project file.')
                positions = np.asarray([point[0] for point in points], dtype='float64')
                values = np.asarray([point[1] for point in points], dtype='float64')
                output_limit = np.finfo(np.float32).max
                with tempfile.TemporaryDirectory(prefix='balag-streaming-gain-', dir=output.parent) as folder:
                    temporary = Path(folder) / 'gain.wav'
                    with sf.SoundFile(temporary, mode='w', samplerate=sample_rate, channels=2,
                                      format='WAV', subtype='FLOAT') as writer:
                        for start in range(0, frames, BLOCK_FRAMES):
                            count = min(BLOCK_FRAMES, frames - start)
                            block = reader.read(count, dtype='float64', always_2d=True)
                            if len(block) != count:
                                raise BalagError('Source gain audio ended before its declared frame count.')
                            curve = np.interp(np.arange(start, start + count, dtype='float64'),
                                              positions, values)
                            curve /= 20.0
                            np.power(10.0, curve, out=curve)
                            with np.errstate(over='ignore', invalid='ignore'):
                                block *= curve[:, None]
                            if not np.isfinite(block).all() or np.max(np.abs(block)) > output_limit:
                                raise BalagError('Streaming gain output must be finite and representable as float32.')
                            writer.write(block)
                    # Close the input before replacement, including for source==output.
                    reader.close()
                    temporary.replace(output)
        except (OSError, RuntimeError) as exc:
            raise BalagError(f'Cannot stream sample gain: {exc}') from exc
