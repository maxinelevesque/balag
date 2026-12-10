"""Frame-resolved gain curves and a replaceable streaming sample-gain processor."""
import subprocess
from pathlib import Path
from typing import Protocol

from .errors import BalagError
from .project import digest, number
from .runtime import executable, run_audio, serial_audio_job

POLICY = {'interpolation': 'linear_db', 'endpoint_policy': 'hold',
          'time_origin': 'project_start', 'evaluation': 'per_sample',
          'overrides': 'static_gain_db'}


def compile_gain_lane(points, *, bars, bar_seconds, sample_rate, low, high,
                      musical_time=None, beats_per_bar=None):
    if type(bars) is not int or not 1 <= bars <= 256:
        raise BalagError('Gain automation needs an integer project length within 1..256 bars.')
    if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
        raise BalagError('Gain automation needs an integer sample rate within 8000..96000.')
    number(bar_seconds, 'bar_seconds', 0.2, 24)
    if musical_time is not None:
        from .musical_time import MusicalTime
        if (not isinstance(musical_time, MusicalTime) or type(beats_per_bar) is not int
                or not 1 <= beats_per_bar <= 12 or musical_time.length != bars * beats_per_bar):
            raise BalagError('Automation time map must match project bars and meter.')
    elif beats_per_bar is not None:
        raise BalagError('Automation meter requires an explicit musical time map.')
    if not isinstance(points, list) or not 1 <= len(points) <= 64:
        raise BalagError('Gain automation must contain 1..64 [bar_coordinate, absolute_gain_db] points.')
    result, previous_bar, previous_frame = [], 0, -1
    for point in points:
        if not isinstance(point, list) or len(point) != 2:
            raise BalagError('Gain automation points are [bar_coordinate, absolute_gain_db] pairs.')
        bar = float(number(point[0], 'gain automation bar', 1, bars + 1))
        gain = float(number(point[1], 'absolute gain automation dB', low, high))
        frame = (round((bar - 1) * bar_seconds * sample_rate) if musical_time is None
                 else musical_time.frame_at((bar - 1) * beats_per_bar, sample_rate))
        if bar <= previous_bar:
            raise BalagError('Gain automation coordinates must increase strictly.')
        if frame <= previous_frame:
            raise BalagError('Gain automation points must resolve to strictly increasing sample frames.')
        result.append({'bar': bar, 'frame': frame, 'gain_db': gain})
        previous_bar, previous_frame = bar, frame
    return {**POLICY, 'points': result}


def gain_filter(lane):
    """Sum clamped ramps to avoid deep nested expressions at the 64-point bound."""
    if not isinstance(lane, dict) or not isinstance(lane.get('points'), list):
        raise BalagError('Sample gain processing requires a frame-resolved lane.')
    points = lane['points']
    if not 1 <= len(points) <= 64:
        raise BalagError('Resolved gain automation must contain 1..64 points.')
    previous = -1
    for point in points:
        if not isinstance(point, dict) or type(point.get('frame')) is not int or point['frame'] < 0:
            raise BalagError('Resolved gain automation needs nonnegative integer sample frames.')
        number(point.get('gain_db'), 'resolved gain dB', -90, 12)
        if point['frame'] <= previous:
            raise BalagError('Resolved gain automation sample frames must increase strictly.')
        previous = point['frame']
    terms = [f"{points[0]['gain_db']:.17g}"]
    for first, last in zip(points, points[1:]):
        delta = last['gain_db'] - first['gain_db']
        span = last['frame'] - first['frame']
        terms.append(f'({delta:.17g})*clip((n-{first["frame"]})/{span},0,1)')
    db = '+'.join(terms)
    channels = '|'.join(f'val({channel})*pow(10,({db})/20)' for channel in (0, 1))
    return f"aformat=sample_fmts=dbl:channel_layouts=stereo,aeval=exprs='{channels}':channel_layout=stereo"


class GainProcessor(Protocol):
    def identity(self) -> dict: ...
    def process(self, source: Path, output: Path, lane: dict, sample_rate: int,
                frames: int) -> None: ...


class FfmpegGainProcessor:
    def identity(self):
        try:
            version = subprocess.run([executable('ffmpeg'), '-version'], capture_output=True,
                                     text=True, timeout=10, check=True).stdout.splitlines()[0]
        except (subprocess.SubprocessError, IndexError, OSError) as exc:
            raise BalagError('Cannot identify ffmpeg for the sample-gain cache.') from exc
        return {'name': 'ffmpeg-sample-gain-v1', 'ffmpeg': version,
                'implementation': digest(Path(__file__).read_text())}

    @serial_audio_job
    def process(self, source, output, lane, sample_rate, frames):
        if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
            raise BalagError('Sample gain processing needs an integer sample rate within 8000..96000.')
        if type(frames) is not int or frames < 1:
            raise BalagError('Sample gain processing needs a positive integer frame count.')
        graph = gain_filter(lane) + (f',apad=whole_len={frames},atrim=end_sample={frames},'
                                    'asetpts=PTS-STARTPTS')
        run_audio([executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1',
                   '-filter_threads', '1', '-protocol_whitelist', 'file', '-i', str(source),
                   '-af', graph, '-ar', str(sample_rate), '-ac', '2', '-c:a', 'pcm_f32le',
                   '-map_metadata', '-1', str(output)])
