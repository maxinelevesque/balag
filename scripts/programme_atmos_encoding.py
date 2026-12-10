"""Official encoding node for the existing saved-master export handle.

Clients, budget/ownership and durable commits belong to the physical export
worker. This module submits at most once and reconciles uncertain submissions.
It does not render audio or treat an encoder result as device/height acceptance.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import time

from balag import jobs
from balag.authoring import _directory
from balag.spatial_review_policy import TRILOGY_DEMO_FULL_INTENTS
from scripts import aws_atmos_pilot as pilot, programme_atmos_upload as inputs
from scripts.aws_atmos_content import put_content


def request(spec, uploaded):
    """Reuse the audible pilot's static CBI16 profile with exact owned inputs."""
    if spec.get('delivery') != 'official-atmos' or uploaded.get('request_id') != spec['id']:
        raise ValueError('Official encoding requires its explicit captured delivery request.')
    intent = spec['expected']['intent_id']
    if intent not in TRILOGY_DEMO_FULL_INTENTS:
        raise ValueError('Official demo encoding requires an admitted complete movement.')
    movement, frames = TRILOGY_DEMO_FULL_INTENTS[intent]
    if spec['expected']['selection'] != [0,frames]:
        raise ValueError('Official demo encoding requires its complete original clock.')
    inputs._check_prepared(uploaded['prepared'],spec)
    account = spec['bucket'].split('-')[2]
    job, bucket = pilot.request(account)
    if bucket != spec['bucket']:
        raise ValueError('Official encoding bucket differs from the captured owner.')
    objects = uploaded['objects']
    for role, format in (('source','cbi16-pcm24-v1'),('picture','picture-mp4-v1')):
        row = objects[role]
        fact = {k:uploaded['prepared'][role]['file'][k] for k in ('bytes','sha256')}
        name = 'cbi16.wav' if role == 'source' else 'picture.mp4'
        if (row['file'] != fact or row['format'] != format or row['uri'] !=
                's3://'+bucket+'/input/content/'+fact['sha256']+'/'+name):
            raise ValueError('Official input differs from its prepared content address.')
    item = job['Settings']['Inputs'][0]
    item['FileInput'] = objects['picture']['uri']
    item['AudioSelectors']['Immersive']['ExternalAudioFileInput'] = objects['source']['uri']
    last = (frames*24+47999)//48000-1
    item['InputClippings'][0]['EndTimecode'] = f'00:{last//1440:02}:{last//24%60:02}:{last%24:02}'
    destination = ('s3://'+bucket+'/output/programme-'+spec['id']
                   +'/Copper-and-Air-'+movement+'-beta1-Atmos')
    job['Settings']['OutputGroups'][0]['OutputGroupSettings']['FileGroupSettings']['Destination'] = destination
    token = jobs.digest(job['Settings'])
    job.update(ClientRequestToken=token,UserMetadata={'balag_intent':token,
        'balag_request':spec['id'],'balag_programme':spec['programme_id'],
        'balag_pcm':objects['source']['file']['sha256']})
    return job, destination+'.mp4'


def _job_reference(job, expected):
    key = job.get('Id')
    if (not isinstance(key,str) or re.fullmatch('[A-Za-z0-9-]{1,80}',key) is None
            or job.get('UserMetadata') != expected['UserMetadata']):
        raise ValueError('Service job differs from the exact captured request.')
    return {'job_id':key,'request_token':expected['ClientRequestToken']}


def _projection(actual, expected):
    """AWS may add defaults; every declared setting must remain unchanged."""
    if isinstance(expected,dict):
        return isinstance(actual,dict) and all(k in actual and _projection(actual[k],v)
                                             for k,v in expected.items())
    if isinstance(expected,list):
        return isinstance(actual,list) and len(actual)==len(expected) and all(
            _projection(a,b) for a,b in zip(actual,expected))
    return type(actual) is type(expected) and actual == expected


def _matching_jobs(client, expected):
    matches = {}
    # Explicit statuses avoid relying on ListJobs' default status selection.
    for status in ('SUBMITTED','PROGRESSING','COMPLETE','ERROR','CANCELED'):
        token = None
        seen = set()
        for _ in range(10):
            args = {'Queue':expected['Queue'],'Status':status,'MaxResults':20,'Order':'DESCENDING'}
            if token is not None:
                args['NextToken'] = token
            page = client.list_jobs(**args)
            for row in page.get('Jobs',[]):
                if row.get('UserMetadata',{}).get('balag_intent') == expected['ClientRequestToken']:
                    ref = _job_reference(row,expected)
                    matches[ref['job_id']] = ref
            token = page.get('NextToken')
            if not token:
                break
            if not isinstance(token,str) or token in seen:
                raise ValueError('Job-history pagination did not advance; preserve the submission.')
            seen.add(token)
        else:
            raise ValueError('Job history exceeds its bounded recovery scan; never resubmit.')
    if len(matches)>1:
        raise ValueError('Multiple jobs bind one request; preserve both and do not submit.')
    return next(iter(matches.values()),None)


def recorded_inputs(spec, cache):
    """Recover a submitted job before touching masters or expired S3 inputs."""
    root = _directory(cache)/spec['id']
    if not root.exists():
        return None
    _directory(root)
    if (inputs._read(root,'encoding-started',spec) is None
            and inputs._read(root,'encoding-job',spec) is None):
        return None
    prepared = inputs._read(root,'prepared',spec)
    objects = inputs._read(root,'uploaded',spec)
    inputs._check_prepared(prepared,spec)
    if objects is None:
        raise ValueError('Submitted job lacks its durable input references; preserve it.')
    value = {'request_id':spec['id'],'programme_id':spec['programme_id'],'prepared':prepared,
        'objects':objects,'cache_hits':{'source':None,'picture':None},
        'scope':'Retained submitted-job inputs, not current S3 existence; no master read or reupload.'}
    request(spec,value)
    return value


def encode(spec, uploaded, cache, client, s3, *, commit, wait=time.sleep, clock=time.monotonic):
    """One durable submission, bounded polling, and same-job recovery on resume."""
    expected, output = request(spec,uploaded)
    root = _directory(cache)/spec['id']
    root.mkdir(exist_ok=True)
    _directory(root)
    inputs._publish(root,'encoding-request',expected,spec)
    commit()
    ref = inputs._read(root,'encoding-job',spec)
    if ref is None:
        ref = _matching_jobs(client,expected)
        if ref is None:
            if inputs._read(root,'encoding-started',spec) is not None:
                raise ValueError('Submission remains unknown; no matching job found and no retry authorized.')
            for status in ('SUBMITTED','PROGRESSING'):
                if client.list_jobs(Queue=expected['Queue'],Status=status,MaxResults=20).get('Jobs'):
                    raise ValueError('Dedicated encoder queue is busy; recover its existing job first.')
            for role in ('source','picture'):
                row = uploaded['objects'][role]
                put_content(None,row['file'],s3,bucket=spec['bucket'],format=row['format'])
            inputs._publish(root,'encoding-started',{'request_token':expected['ClientRequestToken']},spec)
            commit()  # Durable before the billable side effect, including lost responses.
            ref = _job_reference(client.create_job(**expected)['Job'],expected)
        inputs._publish(root,'encoding-job',ref,spec)
        commit()
    if (set(ref) != {'job_id','request_token'} or ref['request_token'] != expected['ClientRequestToken']):
        raise ValueError('Retained job identity differs from the frozen request.')
    deadline = clock()+600
    while True:
        current = client.get_job(Id=ref['job_id'])['Job']
        if (_job_reference(current,expected) != ref or current.get('Queue') != expected['Queue']
                or current.get('Role') != expected['Role']
                or not _projection(current.get('Settings'),expected['Settings'])):
            raise ValueError('Service returned altered input, output or encoder settings.')
        status = current.get('Status')
        print('BALAG_ATMOS_JOB='+json.dumps({'request_id':spec['id'],'job_id':ref['job_id'],
                                            'status':status}),flush=True)
        if status in ('ERROR','CANCELED'):
            inputs._publish(root,'encoding-terminal',{'job':ref,'status':status},spec)
            commit()
            raise ValueError('Official encoding is terminal '+status+'; recover diagnostics, never resubmit.')
        if status == 'COMPLETE':
            result = jobs._seal({'contract':'saved-master-official-atmos-v1','request_id':spec['id'],
                'programme_id':spec['programme_id'],'job':ref,'status':status,'output_uri':output,
                'source_content_sha256':uploaded['objects']['source']['file']['sha256'],
                'original_frames':spec['expected']['selection'],
                'scope':'Official static7.1.4CBI16encoding complete; decoded levels, independent object/height fidelity and device listening remain separate.'},'id')
            inputs._publish(root,'encoding-complete',result,spec)
            commit()
            return result
        if status not in ('SUBMITTED','PROGRESSING'):
            raise ValueError('Unexpected encoder status; preserve the existing job.')
        if clock()>=deadline:
            raise TimeoutError('Official job remains active; resume this same handle after provider stop.')
        wait(5)


def download(result, output, client, *, bucket):
    """Return only the compact final MP4, bound to one exact S3 object read."""
    jobs._unseal(result,'id')
    if result.get('contract') != 'saved-master-official-atmos-v1' or result.get('status') != 'COMPLETE':
        raise ValueError('Only a completed official encoding can be downloaded.')
    prefix = 's3://'+bucket+'/output/programme-'+result['request_id']+'/'
    uri = result['output_uri']
    if not uri.startswith(prefix) or '/' in uri[len(prefix):] or not uri.endswith('-Atmos.mp4'):
        raise ValueError('Official output is outside its owned request prefix.')
    output = Path(output)
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.name != uri.rsplit('/',1)[1]:
        raise ValueError('Official MP4 requires its exact new output filename.')
    location = {'Bucket':bucket,'Key':uri.removeprefix('s3://'+bucket+'/'),
                'ExpectedBucketOwner':bucket.split('-')[2]}
    head = client.head_object(**location,ChecksumMode='ENABLED')
    count = head.get('ContentLength')
    if (type(count) is not int or not 0<count<=64*1024**2
            or not isinstance(head.get('ETag'),str) or not head['ETag']):
        raise ValueError('Official output exceeds its compact64MiBbound or lacks object identity.')
    response = client.get_object(**location,IfMatch=head['ETag'],ChecksumMode='ENABLED')
    body = response['Body']
    temporary = output.with_suffix(output.suffix+'.partial')
    size, hashed = 0, hashlib.sha256()
    try:
        if response.get('ContentLength') != count or response.get('ETag') != head['ETag']:
            raise ValueError('Official output changed before download.')
        with temporary.open('xb') as sink:
            while block := body.read(min(65536,count-size+1)):
                size += len(block)
                if size>count:
                    raise ValueError('Official output exceeds its declared byte count.')
                sink.write(block)
                hashed.update(block)
        if size != count:
            raise ValueError('Official output was truncated during download.')
        checksum = response.get('ChecksumSHA256')
        if (checksum and response.get('ChecksumType','FULL_OBJECT') == 'FULL_OBJECT'
                and checksum != base64.b64encode(hashed.digest()).decode()):
            raise ValueError('Official output differs from its server checksum.')
        os.rename(temporary,output)
    finally:
        body.close()
    return {'file':output.name,'bytes':size,'sha256':hashed.hexdigest(),
            'object_etag':head['ETag'],'scope':'Exact returned MP4 bytes; decoding and listening remain separate.'}
