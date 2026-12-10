"""Durable preparation and content-only handoff from saved masters to S3.

The physical worker supplies its existing converter, picture encoder, owned
Volume commit and scoped SDK client. The caller reserves the delivery budget.
No encoding job is submitted here.
"""

import hashlib
import json
from pathlib import Path
import re
import uuid

from balag import jobs
from balag.authoring import _directory
from balag.bounded_io import read_json
from balag.render_artifact_cache import publish_closed
from scripts.aws_atmos_content import ContentNotFound, put_content
from scripts import master_programme_atmos_source as source

CONTRACT = "saved-master-atmos-upload-v1"


def make_picture(frames, path):
    """Encode a complete24fpscarrier remotely; no musical audio is processed."""
    from balag.spatial_binaural import _guard
    _guard()
    import os
    import subprocess
    source.wave_header(frames)
    path = Path(path)
    _directory(path.parent)
    if path.exists() or path.is_symlink():
        raise ValueError('Picture output must be new.')
    count = (frames*24+47999)//48000
    env = {k:os.environ[k] for k in ('PATH','HOME','LANG','LC_ALL','TMPDIR') if k in os.environ}
    subprocess.run(['nice','-n','10','ffmpeg','-hide_banner','-nostdin','-loglevel','error',
        '-threads','1','-filter_threads','1','-n','-f','lavfi','-i',
        'color=c=0x182a38:s=320x180:r=24','-frames:v',str(count),'-an','-c:v','libx264',
        '-preset','ultrafast','-threads:v','1','-pix_fmt','yuv420p','-map_metadata','-1',
        '-fflags','+bitexact','-flags:v','+bitexact','-movflags','+faststart',str(path)],
        check=True,capture_output=True,timeout=180,env=env)
    observed = subprocess.run(['ffprobe','-v','error','-count_frames','-show_entries',
        'stream=codec_type,width,height,avg_frame_rate,nb_read_frames','-of','json',str(path)],
        check=True,capture_output=True,timeout=120,env=env)
    streams = json.loads(observed.stdout)['streams']
    if (len(streams) != 1 or streams[0] != {'codec_type':'video','width':320,'height':180,
                                         'avg_frame_rate':'24/1','nb_read_frames':str(count)}):
        raise ValueError('Picture encoding differs from the declared full clock.')
    return {'frames':count,'fps':24,'file':jobs._hash_file(path,maximum=16*1024**2)}


def request(programme_id, expected, bucket, *, official=False):
    if (not isinstance(programme_id, str) or re.fullmatch('[a-f0-9]{64}', programme_id) is None
            or not isinstance(bucket, str) or re.fullmatch(r'balag-atmos-[0-9]{12}-us-east-2', bucket) is None
            or not isinstance(expected, dict) or set(expected) != {'source_id','scene_id','intent_id','selection'}
            or any(not isinstance(expected[k], str) or re.fullmatch('[a-f0-9]{64}', expected[k]) is None
                   for k in ('source_id','scene_id','intent_id'))):
        raise ValueError('Invalid saved-master Atmos request binding.')
    selection = expected['selection']
    if (not isinstance(selection, list) or len(selection) != 2
            or any(type(x) is not int for x in selection) or not 0 <= selection[0] < selection[1]):
        raise ValueError('Expected an exact original-frame selection.')
    source.wave_header(selection[1]-selection[0])
    if type(official) is not bool:
        raise ValueError('Select an explicit boolean official encoding policy.')
    if official:
        from balag.spatial_review_policy import TRILOGY_DEMO_FULL_INTENTS
        if (expected['intent_id'] not in TRILOGY_DEMO_FULL_INTENTS
                or selection != [0,TRILOGY_DEMO_FULL_INTENTS[expected['intent_id']][1]]):
            raise ValueError('Official beta delivery requires one admitted complete movement.')
    return jobs._seal({'contract':CONTRACT, 'programme_id':programme_id, 'expected':expected,
        'delivery':'official-atmos' if official else 'source-inputs',
        'bucket':bucket, 'converter_sha256':hashlib.sha256(Path(source.__file__).read_bytes()).hexdigest(),
        'delivery_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'dependencies_sha256':hashlib.sha256((Path(__file__).resolve().parents[1]/'uv.lock').read_bytes()).hexdigest(),
        'upload_dependencies_sha256':hashlib.sha256(Path(__file__).with_name('atmos_upload_requirements.txt').read_bytes()).hexdigest(),
        'encoder_sha256':hashlib.sha256(Path(__file__).with_name('programme_atmos_encoding.py').read_bytes()).hexdigest(),
        'picture_recipe':'black-320x180-24fps-v1'}, 'id')


def _read(root, stage, spec):
    paths = sorted(root.glob(stage+'-*.json'))
    if len(paths) > 8:
        raise ValueError('Atmos metadata publication count exceeds8; preserve it.')
    found = None
    for path in paths:
        value = jobs._unseal(read_json(path, 256*1024), 'id')
        if (set(value) != {'contract','request','stage','value','id'} or value['contract'] != CONTRACT
                or value['request'] != spec or value['stage'] != stage
                or re.fullmatch(stage+'-'+value['id']+r'-[a-f0-9]{32}\.json', path.name) is None):
            raise ValueError('Foreign Atmos preparation record.')
        if found is not None and found != value['value']:
            raise ValueError('Same Atmos request has conflicting preparation; preserve both.')
        found = value['value']
    return found


def _publish(root, stage, value, spec):
    previous = _read(root, stage, spec)
    if previous is not None:
        if previous != value:
            raise ValueError('Atmos preparation changed; no overwrite.')
        return
    row = jobs._seal({'contract':CONTRACT, 'request':spec,'stage':stage,'value':value}, 'id')
    name = stage+'-'+row['id']+'-'+uuid.uuid4().hex+'.json'
    # Unique physical attempt: an interrupted .partial never blocks another
    # stopped-owner attempt or counts as a completed preparation record.
    publish_closed(root/name, (json.dumps(row, allow_nan=False)+'\n').encode())


def _check_prepared(value, spec):
    if not isinstance(value, dict) or set(value) != {'source','picture'}:
        raise ValueError('Invalid prepared Atmos inputs.')
    audio = jobs._unseal(value['source'], 'id')
    expected = spec['expected']
    frames = expected['selection'][1]-expected['selection'][0]
    if (audio['contract'] != source.CONTRACT or audio['programme_id'] != spec['programme_id']
            or any(audio[k] != expected[k] for k in ('source_id','scene_id','intent_id'))
            or audio['original_frames'] != expected['selection'] or audio['frames'] != frames
            or audio['sample_rate'] != 48000 or audio['channels'] != 16 or audio['bits'] != 24
            or audio['mapping_from_master'] != list(source.MAP)
            or audio['implementation'] != spec['converter_sha256']
            or set(audio['file']) != {'name','bytes','sha256'} or audio['file']['name'] != 'cbi16.wav'
            or audio['file']['bytes'] != 44+frames*48):
        raise ValueError('Atmos source differs from the requested master/clock/converter.')
    picture = value['picture']
    if (set(picture) != {'frames','fps','file'} or picture['frames'] != (frames*24+47999)//48000
            or picture['fps'] != 24 or set(picture['file']) != {'bytes','sha256'}
            or type(picture['file']['bytes']) is not int or not 0 < picture['file']['bytes'] <= 16*1024**2):
        raise ValueError('Atmos picture differs from its complete24fpsclock.')


def upload(spec, cache, scratch, client, *, convert, picture, commit):
    """Prepare once, flush before API writes, and recover by current server hashes."""
    if spec != request(spec['programme_id'], spec['expected'], spec['bucket'],
                       official=spec.get('delivery') == 'official-atmos'):
        raise ValueError('Atmos request implementation or content binding changed.')
    cache, scratch = _directory(cache), _directory(scratch)
    root = cache/spec['id']
    root.mkdir(exist_ok=True)
    _directory(root)
    prepared = _read(root, 'prepared', spec)
    source_path, picture_path = scratch/'source/cbi16.wav', scratch/'picture.mp4'
    frames = spec['expected']['selection'][1]-spec['expected']['selection'][0]
    if prepared is None:
        prepared = {'source':convert(spec['programme_id'], scratch/'source'),
                    'picture':picture(frames, picture_path)}
        _check_prepared(prepared, spec)
        _publish(root, 'prepared', prepared, spec)
        commit()  # Actual converter witnesses survive a lost S3 response.
    else:
        _check_prepared(prepared, spec)
    results = {}
    for role, format, path in (('source','cbi16-pcm24-v1',source_path),
                               ('picture','picture-mp4-v1',picture_path)):
        fact = {k:prepared[role]['file'][k] for k in ('bytes','sha256')}
        try:
            result = put_content(None, fact, client, bucket=spec['bucket'], format=format)
        except ContentNotFound:
            if not path.exists():
                regenerated = (convert(spec['programme_id'], scratch/'source') if role == 'source'
                               else picture(frames, picture_path))
                if regenerated != prepared[role]:
                    raise ValueError('Regenerated Atmos input differs from the closed preparation.')
            result = put_content(path, fact, client, bucket=spec['bucket'], format=format)
        results[role] = result
    closed = {role:{k:v for k,v in row.items() if k != 'cache_hit'} for role,row in results.items()}
    _publish(root, 'uploaded', closed, spec)
    commit()
    return {'request_id':spec['id'], 'programme_id':spec['programme_id'], 'prepared':prepared,
            'objects':closed, 'cache_hits':{role:row['cache_hit'] for role,row in results.items()},
            'scope':'Server-checksummed source/picture content only; no AWS encoding job, second master or Atmos acceptance.'}
