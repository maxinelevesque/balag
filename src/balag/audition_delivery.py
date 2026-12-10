"""Explicit MP3 delivery from verified saved comparison PCM; no synthesis."""
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from . import audition_package, jobs
from .authoring import _directory, _relative
from .bounded_io import read_json
from .errors import BalagError
from .job_transport import _publish_new
from .project import digest

MAX_METADATA = 256*1024


def build(directory, output):
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise BalagError('MP3 package export is worker-only; inspection does not encode.')
    from .runtime import audio_job, executable, require_memory, run_audio
    root = _directory(directory)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(root):
        raise BalagError('MP3 delivery needs a new directory outside its source package.')
    with audio_job():
        require_memory()
        source = audition_package.inspect(root,max_bytes=131072)
        index = read_json(root/'public/index.json',MAX_METADATA)
        if not 1 <= len(index['windows']) <= 9 or len(index['labels']) != 2:
            raise BalagError('MP3 source window/label bounds differ.')
        stage = Path(tempfile.mkdtemp(prefix='.mp3-delivery-',dir=output.parent))
        try:
            clips, files = [], {}
            for window in index['windows']:
                for label,clip in window['clips'].items():
                    if label not in index['labels'] or len(window['clips']) != 2:
                        raise BalagError('MP3 source clip labels differ.')
                    for kind, item in (('native',clip),('matched',clip.get('matched'))):
                        if item is None:
                            continue
                        name = _relative(item['audio'])
                        if name.suffix != '.wav':
                            raise BalagError('MP3 source must be a verified comparison WAV.')
                        input_path = root/'public'/name
                        relative = name.with_suffix('.mp3').as_posix()
                        if relative in files:
                            raise BalagError('MP3 clip paths must be distinct.')
                        destination = stage/relative
                        destination.parent.mkdir(parents=True,exist_ok=True)
                        run_audio([executable('ffmpeg'),'-v','error','-nostdin','-y','-threads','1',
                            '-i',str(input_path),'-map_metadata','-1','-ar','48000','-ac','2',
                            '-c:a','libmp3lame','-b:a','192k',
                            str(destination)],timeout=300)
                        # Read codec/geometry independently of the encoder command.
                        raw = subprocess.check_output([executable('ffprobe'),'-v','error','-of','json',
                            '-show_entries','stream=codec_name,sample_rate,channels,bit_rate:format=duration',
                            str(destination)],timeout=30)
                        if len(raw) > 16384:
                            raise BalagError('MP3 probe metadata exceeds bound.')
                        probe = json.loads(raw)
                        duration = float(probe['format']['duration'])
                        if (len(probe.get('streams',[])) != 1 or probe['streams'][0]['codec_name'] != 'mp3'
                                or int(probe['streams'][0]['channels']) != 2
                                or int(probe['streams'][0]['sample_rate']) != 48000
                                or int(probe['streams'][0]['bit_rate']) != 192000
                                or not math.isfinite(duration)
                                or abs(duration-clip['frames']/clip['sample_rate']) >
                                    0.02+3*1152/int(probe['streams'][0]['sample_rate'])):
                            raise BalagError('Encoded MP3 codec/geometry differs from its source PCM.')
                        files[relative] = jobs._hash_file(destination)
                        clips.append({'window':window['id'],'label':label,'kind':kind,'path':relative,
                                      'source_wav_path':name.as_posix(),
                                      'source_wav_sha256':jobs._hash_file(input_path)['sha256'],
                                      'source_pcm_metrics':item['metrics'],'probe':probe})
            if not clips or len(files) > 64 or sum(v['bytes'] for v in files.values()) > 128*1024**2:
                raise BalagError('MP3 delivery exceeds clip/byte bounds.')
            if audition_package.inspect(root,max_bytes=131072)['package_id'] != source['package_id']:
                raise BalagError('Source package changed during MP3 encoding.')
            record = jobs._seal({'contract':'audition-mp3-delivery-v1','parent_package_id':source['package_id'],
                'inputs':source['inputs'],'clips':clips,'files':files,
                'runtime':{'implementation':digest(Path(__file__).read_text()),
                           'ffmpeg':subprocess.check_output([executable('ffmpeg'),'-version'],text=True,timeout=10).splitlines()[0]},
                'scope':'48kHz stereo192kbps MP3 listening derivatives. Metrics describe the bound source PCM before resampling/lossy encoding. '
                        'No normalization, synthesis, source mutation or listening judgment.'},'delivery_id')
            (stage/'delivery.json').write_bytes(jobs._json(record))
            _publish_new(stage,output)
        finally:
            shutil.rmtree(stage,ignore_errors=True)
    return inspect(output,max_bytes=131072)


def inspect(directory, *, max_bytes=12000):
    root = _directory(directory)
    record = jobs._unseal(read_json(root/'delivery.json',MAX_METADATA),'delivery_id')
    if (set(record) != {'contract','parent_package_id','inputs','clips','files','runtime','scope','delivery_id'}
            or record['contract'] != 'audition-mp3-delivery-v1' or not 1 <= len(record['files']) <= 64):
        raise BalagError('Unknown MP3 delivery contract.')
    observed = set()
    for count,path in enumerate(root.rglob('*'),1):
        if count > 256 or path.is_symlink():
            raise BalagError('MP3 delivery has unexpected paths.')
        if path.is_file():
            observed.add(path.relative_to(root).as_posix())
    if observed != set(record['files']) | {'delivery.json'}:
        raise BalagError('MP3 delivery inventory differs.')
    for name,expected in record['files'].items():
        _relative(name)
        if not name.endswith('.mp3') or jobs._hash_file(root/name) != expected:
            raise BalagError('MP3 delivery bytes differ.')
    if (not isinstance(record['clips'],list) or len(record['clips']) != len(record['files'])
            or {c['path'] for c in record['clips']} != set(record['files'])
            or any(c['kind'] not in ('native','matched') for c in record['clips'])
            or sum(v['bytes'] for v in record['files'].values()) > 128*1024**2):
        raise BalagError('MP3 clip/index bounds differ.')
    result = {'contract':'audition-mp3-inspection-v1','delivery_id':record['delivery_id'],
              'parent_package_id':record['parent_package_id'],
              'clips':[{key:c[key] for key in ('window','label','kind','path')} for c in record['clips']],
              'files':record['files'],'scope':record['scope']}
    return audition_package._bounded(result,max_bytes)
