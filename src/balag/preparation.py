"""Bounded, offline listener audio preparation. No numerical imports at module load."""
import hashlib
import importlib.metadata
import io
import json
import math
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest, number
from .runtime import executable, limit_threads, require_memory, run_audio, serial_audio_job

VERSION = 'listener-mono-v1'
RATE = 24000
MAX_FRAMES = RATE * 16
MIN_FRAMES = RATE // 2
MAX_SOURCE_BYTES = 64 * 1024 * 1024


def file_sha256(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def _settings(target_lufs, peak_ceiling_dbtp, quiet_gain_db):
    if any(not _finite(value) for value in (target_lufs, peak_ceiling_dbtp, quiet_gain_db)):
        raise BalagError('Preparation level settings must be finite numbers, not booleans.')
    return {'sample_rate': RATE, 'channels': 1, 'sample_width': 2,
            'target_lufs': float(number(target_lufs, 'target_lufs', -36, -8)),
            'peak_ceiling_dbtp': float(number(peak_ceiling_dbtp, 'peak_ceiling_dbtp', -12, 0)),
            'quiet_gain_db': float(number(quiet_gain_db, 'quiet_gain_db', -24, -0.5)),
            'lufs_tolerance_db': 0.25, 'maximum_duration_seconds': 16,
            'downmix': 'arithmetic mean of stereo channels; mono unchanged',
            'resample': 'ffmpeg swresample to 24 kHz; nearest frame, at most one boundary sample adjusted',
            'quantization': 'PCM16, dither disabled',
            'gain': 'constant linear loudness gain; no limiter, compression or automatic peak repair'}


def _identity():
    try:
        version = subprocess.run([executable('ffmpeg'), '-version'], capture_output=True,
                                 text=True, timeout=10, check=True).stdout
        packages = {name: importlib.metadata.version(name)
                    for name in ('numpy', 'scipy', 'soundfile', 'pyloudnorm')}
    except (OSError, subprocess.SubprocessError, importlib.metadata.PackageNotFoundError) as exc:
        raise BalagError('Preparation needs ffmpeg and the locked numerical dependencies; run bootstrap/uv sync.') from exc
    return {'preparer': VERSION, 'ffmpeg': version.splitlines()[0],
            'ffmpeg_build_sha256': hashlib.sha256(version.encode()).hexdigest(),
            'implementation_sha256': file_sha256(Path(__file__)),
            'analysis_sha256': file_sha256(Path(__file__).with_name('analysis.py')),
            'packages': packages}


def pcm_info(path):
    """Inspect exact canonical PCM with stdlib only; never resample or infer hearing."""
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FRAMES * 2 + 4096:
        raise BalagError('Prepared audio must be a bounded regular WAV, not a symlink.')
    raw = read_regular(path, MAX_FRAMES * 2 + 4096)
    try:
        with wave.open(io.BytesIO(raw), 'rb') as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                    source.getcomptype()) != (1, 2, RATE, 'NONE'):
                raise BalagError('Prepared audio must be mono PCM16 WAV at 24 kHz.')
            frames = source.getnframes()
            if not MIN_FRAMES <= frames <= MAX_FRAMES:
                raise BalagError('Prepared audio must be between 0.5 and 16 seconds.')
            pcm = source.readframes(frames)
            if len(pcm) != frames * 2:
                raise BalagError('Prepared WAV has truncated PCM.')
    except (wave.Error, EOFError) as exc:
        raise BalagError('Cannot read canonical prepared WAV.') from exc
    return {'file_sha256': hashlib.sha256(raw).hexdigest(), 'pcm_sha256': hashlib.sha256(pcm).hexdigest(),
            'frames': frames, 'bytes': len(pcm), 'sample_rate': RATE,
            'channels': 1, 'sample_width': 2, 'sample_format': 's16le',
            'duration_seconds': frames / RATE}


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _check_levels(metrics, settings, target, name):
    lufs, peak = metrics.get('integrated_lufs'), metrics.get('true_peak_dbtp')
    sample_peak = metrics.get('sample_peak')
    if not _finite(lufs) or abs(lufs - target) > settings['lufs_tolerance_db']:
        raise BalagError(f'{name} LUFS {lufs!r} misses target {target} +/- {settings["lufs_tolerance_db"]}; fix the source/preparation plan.')
    if (not _finite(peak) or peak > settings['peak_ceiling_dbtp']
            or not _finite(sample_peak) or not 0 < sample_peak < 1):
        raise BalagError(f'{name} true peak {peak!r} exceeds peak ceiling {settings["peak_ceiling_dbtp"]} or has unsafe sample peak {sample_peak!r}; no limiter or peak normalization was applied.')


def inspect_preparation(directory):
    """Check immutable receipt and both files without numerical libraries or source access."""
    directory = Path(directory)
    if directory.is_symlink():
        raise BalagError('Preparation directories must not be symlinks.')
    directory = directory.resolve()
    path = directory / 'preparation.json'
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
            raise BalagError('Preparation receipt must be a bounded regular JSON file.')
        receipt = read_json(path)
        body = {k: v for k, v in receipt.items() if k != 'receipt_hash'}
        if (type(receipt['schema_version']) is not int or receipt['schema_version'] != 1 or receipt['version'] != VERSION
                or receipt['receipt_hash'] != digest(body)
                or receipt['preparation_id'] != digest(receipt['identity'])
                or receipt['status'] != 'numerically-prepared-human-unchecked'):
            raise BalagError('Preparation receipt version/content hash differs; preserve it and rebuild in a new directory.')
        settings = receipt['identity']['settings']
        if digest(settings) != digest(_settings(settings['target_lufs'], settings['peak_ceiling_dbtp'], settings['quiet_gain_db'])):
            raise BalagError('Preparation settings differ from the versioned mono contract.')
        if receipt['source']['file_sha256'] != receipt['identity']['source_sha256']:
            raise BalagError('Preparation source hashes disagree.')
        if set(receipt['assets']) != {'nominal', 'quiet'}:
            raise BalagError('Preparation needs both nominal and quiet assets.')
        for name, entry in receipt['assets'].items():
            if entry['path'] != name + '.wav':
                raise BalagError('Preparation asset paths must be their fixed local filenames.')
            info = pcm_info(directory / entry['path'])
            if digest(entry['pcm']) != digest(info) or info['frames'] != receipt['canonical_frames']:
                raise BalagError('Prepared file/PCM hash or frame count differs; preserve evidence and rebuild.')
            metrics = entry['metrics']
            if (metrics['sample_rate'], metrics['channels'], metrics['frames']) != (RATE, 1, info['frames']):
                raise BalagError('Prepared measurement format differs from its actual WAV.')
            target = settings['target_lufs'] + (settings['quiet_gain_db'] if name == 'quiet' else 0)
            _check_levels(metrics, settings, target, name)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, BalagError):
            raise
        raise BalagError('Cannot validate preparation receipt/files; preserve it and choose a new output directory.') from exc
    return {**receipt, 'manifest': str(path), 'directory': str(directory),
            'audio': {name: str(directory / entry['path']) for name, entry in receipt['assets'].items()}}


def _metrics(path):
    from .analysis import analyze_file
    return {k: v for k, v in analyze_file(path).items() if k != 'path'}


def _ffmpeg(source, output, filters, codec):
    run_audio([executable('ffmpeg'), '-v', 'error', '-nostdin', '-y', '-threads', '1',
               '-filter_threads', '1', '-protocol_whitelist', 'file', '-i', str(source),
               '-map', '0:a:0', '-vn', '-sn', '-dn', '-af', filters, '-ac', '1',
               '-ar', str(RATE), '-c:a', codec, '-map_metadata', '-1', '-bitexact', str(output)])


@serial_audio_job
def prepare_audio(source, directory, *, target_lufs=-20, peak_ceiling_dbtp=-1,
                  quiet_gain_db=-3, provenance=None, project_root=None):
    """Atomically publish nominal/quiet clips with post-quantization QA and hashes.

    Reference input paths/content are rejected using the current project's asset
    guard. This preparer is for original clips/renders; reference profiling stays
    under ref targets. No model, network, credentials or human observation here.
    """
    settings = _settings(target_lufs, peak_ceiling_dbtp, quiet_gain_db)
    source = Path(source).resolve()
    directory = Path(directory)
    if directory.is_symlink():
        raise BalagError('Preparation directories must not be symlinks.')
    directory = directory.resolve()
    if not source.is_file() or not 0 < source.stat().st_size <= MAX_SOURCE_BYTES:
        raise BalagError('Preparation source must be a local audio file of at most 64 MiB.')
    from .assets import AssetError, verify_sample_source
    try:
        source_sha = verify_sample_source(project_root or source.parent, source)
    except AssetError as exc:
        raise BalagError('Preparation accepts original non-reference clips only. References stay analysis-only; use ref targets.') from exc
    provenance = {} if provenance is None else provenance
    try:
        encoded = json.dumps(provenance, sort_keys=True, allow_nan=False)
        if not isinstance(provenance, dict) or len(encoded.encode()) > 65536:
            raise ValueError('provenance size/type')
        provenance = json.loads(encoded)
    except (ValueError, TypeError) as exc:
        raise BalagError('Preparation provenance must be a finite JSON object of at most 64 KiB.') from exc
    identity = {'source_sha256': source_sha, 'settings': settings,
                'processor': _identity(), 'provenance': provenance}
    preparation_id = digest(identity)
    if directory.exists():
        cached = inspect_preparation(directory)
        if cached['preparation_id'] != preparation_id:
            raise BalagError('Output belongs to a different preparation; preserve it and choose a new directory.')
        return {**cached, 'cached': True}
    require_memory()
    limit_threads()
    from .analysis import _audio_modules
    _, sf, _ = _audio_modules()
    try:
        header = sf.info(source)
    except (OSError, RuntimeError) as exc:
        raise BalagError('Preparation source must be readable local audio.') from exc
    if (header.channels not in (1, 2) or not 8000 <= header.samplerate <= 96000
            or not 0.5 <= header.frames / header.samplerate <= 16):
        raise BalagError('Preparation accepts mono/stereo, 8..96 kHz, 0.5..16 seconds; render a shorter clip.')
    source_metrics = _metrics(source)  # Also rejects NaN/infinite input before any DSP.
    frames = (header.frames * RATE + header.samplerate // 2) // header.samplerate
    directory.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.balag-prepare-', dir=directory.parent))
    try:
        decoded = temporary / 'decoded.wav'
        downmix = ('pan=mono|c0=0.5*c0+0.5*c1' if header.channels == 2
                   else 'aformat=channel_layouts=mono')
        _ffmpeg(source, decoded, downmix + ',aresample=24000:dither_method=none', 'pcm_f32le')
        raw_frames = sf.info(decoded).frames
        if abs(raw_frames - frames) > 1:
            raise BalagError('Resampling changed duration by more than one boundary sample.')
        if raw_frames != frames:
            adjusted = temporary / 'adjusted.wav'
            _ffmpeg(decoded, adjusted, f'apad=whole_len={frames},atrim=end_sample={frames}', 'pcm_f32le')
            adjusted.replace(decoded)
        mono_metrics = _metrics(decoded)
        loudness = mono_metrics['integrated_lufs']
        if not _finite(loudness):
            raise BalagError('Mono source has no finite LUFS (silence/cancellation/gating); fix the source, not the receipt.')
        gain_db = settings['target_lufs'] - loudness
        if abs(gain_db) > 60:
            raise BalagError('Preparation needs more than 60 dB of gain; choose a usable source.')
        normalized = temporary / 'normalized.wav'
        _ffmpeg(decoded, normalized, f'volume={10 ** (gain_db / 20):.17g}:precision=double', 'pcm_f32le')
        normalized_metrics = _metrics(normalized)
        _check_levels(normalized_metrics, settings, settings['target_lufs'], 'Unquantized nominal')
        assets = {}
        for name, gain in (('nominal', 0), ('quiet', settings['quiet_gain_db'])):
            path = temporary / (name + '.wav')
            _ffmpeg(normalized, path,
                    f'volume={10 ** (gain / 20):.17g}:precision=double,aresample=dither_method=none',
                    'pcm_s16le')
            metrics = _metrics(path)
            _check_levels(metrics, settings, settings['target_lufs'] + gain, name)
            info = pcm_info(path)
            if info['frames'] != frames:
                raise BalagError('Final prepared frame count changed.')
            assets[name] = {'path': path.name, 'pcm': info, 'metrics': metrics}
        if file_sha256(source) != source_sha:
            raise BalagError('Source changed during preparation; no preparation was published.')
        receipt = {'schema_version': 1, 'version': VERSION, 'preparation_id': preparation_id,
                   'identity': identity, 'status': 'numerically-prepared-human-unchecked',
                   'source': {'file_sha256': source_sha, 'metrics': source_metrics},
                   'canonical_frames': frames, 'resampled_frames_before_boundary_adjustment': raw_frames,
                   'boundary_adjustment_frames': frames - raw_frames,
                   'mono_before_gain_metrics': mono_metrics, 'normalization_gain_db': gain_db,
                   'unquantized_nominal_metrics': normalized_metrics, 'assets': assets,
                   'human_qa': 'Not recorded by preparation. Requires a separate observation bound to exact PCM.',
                   'limits': ['Mono downmix may cancel antiphase material; original stereo is not overwritten.',
                              'LUFS/peak QA is numerical, not audibility, listener eligibility or musical quality.',
                              'True peak is measured at the reported meter resolution; no limiter/peak repair.']}
        receipt['receipt_hash'] = digest(receipt)
        (temporary / 'preparation.json').write_text(json.dumps(receipt, indent=2, allow_nan=False) + '\n')
        decoded.unlink()
        normalized.unlink()
        inspect_preparation(temporary)
        temporary.rename(directory)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return {**inspect_preparation(directory), 'cached': False}
