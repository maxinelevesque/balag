"""Official job planning/recovery with fake clients; no credentials or API calls."""

import base64
import copy
import hashlib
import io
from pathlib import Path
import tempfile
import unittest

from balag import jobs
from balag.spatial_review_policy import TRILOGY_DEMO_FULL_INTENTS
from scripts import programme_atmos_upload as upload, programme_atmos_encoding as encoding
from scripts import master_programme_atmos_source as source
from test_aws_atmos_content_source import BUCKET, Error


def fixture(intent=None, frames=None):
    if intent is None:
        intent = next(iter(TRILOGY_DEMO_FULL_INTENTS))
        frames = TRILOGY_DEMO_FULL_INTENTS[intent][1]
    spec = upload.request('d'*64,{'source_id':'a'*64,'scene_id':'b'*64,
        'intent_id':intent,'selection':[0,frames]},BUCKET,official=True)
    audio = jobs._seal({'contract':source.CONTRACT,'programme_id':spec['programme_id'],
        **{k:v for k,v in spec['expected'].items() if k!='selection'},
        'original_frames':[0,frames],'frames':frames,'sample_rate':48000,'channels':16,'bits':24,
        'mapping_from_master':list(source.MAP),'implementation':spec['converter_sha256'],
        'file':{'name':'cbi16.wav','bytes':44+frames*48,'sha256':'e'*64}},'id')
    prepared = {'source':audio,'picture':{'frames':(frames*24+47999)//48000,'fps':24,
        'file':{'bytes':10000,'sha256':'f'*64}}}
    objects = {}
    for role, format, name in (('source','cbi16-pcm24-v1','cbi16.wav'),
                               ('picture','picture-mp4-v1','picture.mp4')):
        fact = {k:prepared[role]['file'][k] for k in ('bytes','sha256')}
        objects[role] = {'file':fact,'format':format,
            'uri':'s3://'+BUCKET+'/input/content/'+fact['sha256']+'/'+name}
    return spec, {'request_id':spec['id'],'programme_id':spec['programme_id'],
                  'prepared':prepared,'objects':objects}


class Store:
    def __init__(self, objects):
        self.objects = objects
        self.calls = []
        self.expired = False

    def head_object(self, **kwargs):
        self.calls.append(kwargs)
        if self.expired:
            raise Error(404)
        row = next(row for row in self.objects.values() if row['uri'].endswith(kwargs['Key']))
        return {'ContentLength':row['file']['bytes'],'ServerSideEncryption':'AES256',
            'ChecksumSHA256':base64.b64encode(bytes.fromhex(row['file']['sha256'])).decode(),
            'Metadata':{'sha256':row['file']['sha256'],'balag-format':row['format']}}


class Encoder:
    def __init__(self, commits):
        self.commits = commits
        self.jobs = {}
        self.creates = 0
        self.lose_response = False
        self.drop_submission = False
        self.status = 'COMPLETE'
        self.changed_settings = False

    def list_jobs(self, **kwargs):
        return {'Jobs':[row for row in self.jobs.values() if row['Status']==kwargs['Status']]}

    def create_job(self, **kwargs):
        assert self.commits and self.commits[-1]=='commit-before-create'
        self.creates += 1
        row = {**copy.deepcopy(kwargs),'Id':'1234567890123-owned','Status':self.status}
        if not self.drop_submission:
            self.jobs[row['Id']] = row
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError('CreateJob response lost')
        return {'Job':row}

    def get_job(self, **kwargs):
        row = copy.deepcopy(self.jobs[kwargs['Id']])
        row['Status'] = self.status
        if self.changed_settings:
            row['Settings']['Inputs'][0]['FileInput'] = 's3://foreign/input.mp4'
        return {'Job':row}


class EncodingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cache = Path(self.temporary.name)
        self.spec, self.upload = fixture()
        self.commits = []
        self.client = Encoder(self.commits)
        self.store = Store(self.upload['objects'])

    def commit(self):
        started = list(self.cache.rglob('encoding-started-*.json'))
        self.commits.append('commit-before-create' if started else 'metadata-only-commit')

    def encode(self, **kwargs):
        return encoding.encode(self.spec,self.upload,self.cache,self.client,self.store,
                               commit=self.commit,wait=lambda seconds:None,**kwargs)

    def test_request_reuses_pilot_profile_and_binds_full_clock_and_content_uris(self):
        request, uri = encoding.request(self.spec,self.upload)
        item = request['Settings']['Inputs'][0]
        self.assertEqual(item['InputClippings'],[{'StartTimecode':'00:00:00:00','EndTimecode':'00:06:59:23'}])
        self.assertEqual(item['AudioSelectors']['Immersive']['Tracks'],[1])
        self.assertEqual(item['FileInput'],self.upload['objects']['picture']['uri'])
        settings = request['Settings']['OutputGroups'][0]['Outputs'][0]['AudioDescriptions'][0]['CodecSettings']
        self.assertEqual(settings['Codec'],'EAC3_ATMOS')
        self.assertEqual(settings['Eac3AtmosSettings']['CodingMode'],'CODING_MODE_7_1_4')
        self.assertIn(self.spec['id'],uri)
        self.assertEqual(request['UserMetadata']['balag_programme'],self.spec['programme_id'])

    def test_custom_programme_and_confluence_use_their_own_clocks(self):
        confluence = "d1c3b96ed30ebf6a9728cb8f57330251f45c4dc535f9a3e906830510f9ac7741"
        for intent, frames, name, end in (
            (confluence, 10240000, "Cathedral-of-Light-Confluence-Atmos.mp4", "00:03:33:07"),
            ("c"*64, 48001, "Balag-" + "d"*64 + "-Atmos.mp4", "00:00:01:00"),
        ):
            self.spec, self.upload = fixture(intent, frames)
            self.store = Store(self.upload["objects"])
            self.client.jobs.clear()
            job, uri = encoding.request(self.spec, self.upload)
            self.assertTrue(uri.endswith("/" + name))
            self.assertEqual(job["Settings"]["Inputs"][0]["InputClippings"][0]["EndTimecode"], end)
            self.assertEqual(self.encode()["output_uri"], uri)
        self.assertEqual(self.client.creates, 2)
        for intent, selection in ((confluence, [0, 8960000]), ("c"*64, [1, 48000]),
                                  ("c"*64, [0, 28800000])):
            with self.assertRaises(ValueError):
                upload.request("d"*64, {**self.spec["expected"], "intent_id": intent,
                                       "selection": selection}, BUCKET, official=True)

    def test_success_and_warm_resume_create_once_and_need_no_local_audio(self):
        first = self.encode()
        self.store.expired = True
        second = self.encode()
        self.assertEqual(first,second)
        self.assertEqual(first['status'],'COMPLETE')
        self.assertEqual(self.client.creates,1)
        self.assertEqual(len(self.store.calls),2)
        jobs._unseal(first,'id')

    def test_lost_create_response_recovers_same_service_job_without_resubmission(self):
        self.client.lose_response = True
        with self.assertRaises(TimeoutError):
            self.encode()
        self.assertTrue(list(self.cache.rglob('encoding-started-*.json')))
        result = self.encode()
        self.assertEqual(result['job']['job_id'],'1234567890123-owned')
        self.assertEqual(self.client.creates,1)

    def test_unknown_submission_without_matching_job_never_retries(self):
        self.client.lose_response = self.client.drop_submission = True
        with self.assertRaises(TimeoutError):
            self.encode()
        with self.assertRaisesRegex(ValueError,'remains unknown'):
            self.encode()
        self.assertEqual(self.client.creates,1)

    def test_poll_timeout_then_completion_reuses_the_existing_job(self):
        self.client.status = 'PROGRESSING'
        ticks = iter([0,1000])
        with self.assertRaisesRegex(TimeoutError,'remains active'):
            self.encode(clock=lambda:next(ticks))
        self.client.status = 'COMPLETE'
        self.assertEqual(self.encode()['status'],'COMPLETE')
        self.assertEqual(self.client.creates,1)

    def test_terminal_error_is_retained_and_cannot_be_resubmitted(self):
        self.client.status = 'ERROR'
        for _ in range(2):
            with self.assertRaisesRegex(ValueError,'terminal ERROR'):
                self.encode()
        self.assertEqual(self.client.creates,1)
        self.assertTrue(list(self.cache.rglob('encoding-terminal-*.json')))

    def test_service_setting_changes_are_refused(self):
        self.client.changed_settings = True
        with self.assertRaisesRegex(ValueError,'altered input'):
            self.encode()

    def test_expired_input_stops_before_billable_submission(self):
        self.store.expired = True
        with self.assertRaises(FileNotFoundError):
            self.encode()
        self.assertEqual(self.client.creates,0)
        self.assertFalse(list(self.cache.rglob('encoding-started-*.json')))

    def test_busy_queue_stops_before_inputs_or_create(self):
        self.client.jobs['foreign'] = {'Id':'foreign','Status':'PROGRESSING','UserMetadata':{}}
        with self.assertRaisesRegex(ValueError,'queue is busy'):
            self.encode()
        self.assertEqual(self.client.creates,0)
        self.assertEqual(self.store.calls,[])

    def test_submitted_job_recovers_input_metadata_without_materializing_audio(self):
        root = self.cache/self.spec['id']
        root.mkdir()
        upload._publish(root,'prepared',self.upload['prepared'],self.spec)
        upload._publish(root,'uploaded',self.upload['objects'],self.spec)
        self.assertIsNone(encoding.recorded_inputs(self.spec,self.cache))
        self.encode()
        self.store.expired = True
        retained = encoding.recorded_inputs(self.spec,self.cache)
        self.assertEqual(retained['objects'],self.upload['objects'])
        self.assertEqual(retained['cache_hits'],{'source':None,'picture':None})
        self.assertEqual(self.encode()['status'],'COMPLETE')
        self.assertEqual(self.client.creates,1)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.raw = b'Synthetic returned MP4 transport bytes, not an encoded media fixture'
        self.spec, upload_result = fixture()
        _, uri = encoding.request(self.spec,upload_result)
        self.result = jobs._seal({'contract':'saved-master-official-atmos-v1','status':'COMPLETE',
                                 'request_id':self.spec['id'],'output_uri':uri},'id')
        self.output = Path(self.temporary.name)/uri.rsplit('/',1)[1]
        self.size = len(self.raw)
        self.etag = '"owned-etag"'
        self.returned_etag = self.etag
        self.returned_checksum = base64.b64encode(hashlib.sha256(self.raw).digest()).decode()
        self.gets = 0

    def head_object(self, **kwargs):
        self.assertEqual(kwargs['ExpectedBucketOwner'],'000000000000')
        return {'ContentLength':self.size,'ETag':self.etag}

    def get_object(self, **kwargs):
        self.gets += 1
        self.assertEqual(kwargs['IfMatch'],self.etag)
        self.body = io.BytesIO(self.raw)
        return {'ContentLength':len(self.raw),'ETag':self.returned_etag,
                'Body':self.body,'ChecksumSHA256':self.returned_checksum}

    def download(self):
        return encoding.download(self.result,self.output,self,bucket=BUCKET)

    def test_exact_conditional_read_returns_only_final_file_and_hash(self):
        value = self.download()
        self.assertEqual(self.output.read_bytes(),self.raw)
        self.assertEqual(value['sha256'],hashlib.sha256(self.raw).hexdigest())
        self.assertTrue(self.body.closed)

    def test_oversized_output_stops_before_get(self):
        self.size = 64*1024**2+1
        with self.assertRaisesRegex(ValueError,'compact64MiBbound'):
            self.download()
        self.assertEqual(self.gets,0)

    def test_changed_etag_refuses_and_closes_body_without_final_file(self):
        self.returned_etag = 'changed'
        with self.assertRaisesRegex(ValueError,'changed before download'):
            self.download()
        self.assertTrue(self.body.closed)
        self.assertFalse(self.output.exists())

    def test_wrong_server_checksum_never_publishes_final_file(self):
        self.returned_checksum = 'wrong'
        with self.assertRaisesRegex(ValueError,'server checksum'):
            self.download()
        self.assertTrue(self.body.closed)
        self.assertFalse(self.output.exists())
