"""Durable Atmos preparation and exact-key recovery; fake conversion and S3."""

import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

from balag import jobs
from scripts import programme_atmos_upload as upload
from scripts import master_programme_atmos_source as source
from test_aws_atmos_content_source import BUCKET, Client


class ManyObjects(Client):
    def __init__(self, committed):
        super().__init__()
        self.objects = {}
        self.committed = committed
        self.lose_source_response = False

    def head_object(self, **kwargs):
        self.saved = self.objects.get(kwargs['Key'])
        return super().head_object(**kwargs)

    def put_object(self, **kwargs):
        assert self.committed, 'Preparation must commit before any S3 write'
        row = super().put_object(**kwargs)
        self.objects[kwargs['Key']] = self.saved
        if self.lose_source_response and kwargs['Key'].endswith('cbi16.wav'):
            self.lose_source_response = False
            raise TimeoutError('Source uploaded, response lost')
        return row


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache, self.scratch = self.root/'cache', self.root/'scratch'
        self.cache.mkdir()
        self.scratch.mkdir()
        self.commits = []
        self.client = ManyObjects(self.commits)
        self.expected = {'source_id':'a'*64, 'scene_id':'b'*64, 'intent_id':'c'*64, 'selection':[0,8]}
        self.spec = upload.request('d'*64, self.expected, BUCKET)
        self.converted, self.pictures = 0, 0

    def convert(self, programme_id, destination):
        self.converted += 1
        destination.mkdir()
        raw = source.wave_header(8)+b'\0'*8*48
        (destination/'cbi16.wav').write_bytes(raw)
        return jobs._seal({'contract':source.CONTRACT, 'programme_id':programme_id,
            **{k:v for k,v in self.expected.items() if k!='selection'},
            'original_frames':[0,8], 'frames':8, 'sample_rate':48000, 'channels':16, 'bits':24,
            'mapping_from_master':list(source.MAP), 'implementation':self.spec['converter_sha256'],
            'file':{'name':'cbi16.wav','bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}}, 'id')

    def picture(self, frames, path):
        self.pictures += 1
        raw = b'owned synthetic picture transport'
        path.write_bytes(raw)
        return {'frames':1,'fps':24,'file':{'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}}

    def run_upload(self):
        return upload.upload(self.spec,self.cache,self.scratch,self.client,
            convert=self.convert,picture=self.picture,commit=lambda:self.commits.append('commit'))

    def lose_scratch(self):
        shutil.rmtree(self.scratch)
        self.scratch.mkdir()

    def test_cold_upload_then_warm_resume_needs_no_master_or_local_audio(self):
        first = self.run_upload()
        self.assertEqual(first['cache_hits'], {'source':False,'picture':False})
        self.lose_scratch()
        second = self.run_upload()
        self.assertEqual(second['cache_hits'], {'source':True,'picture':True})
        self.assertEqual(first['objects'],second['objects'])
        self.assertEqual((self.converted,self.pictures),(1,1))
        self.assertEqual(len(list(self.cache.rglob('prepared-*.json'))),1)
        self.assertEqual(len(list(self.cache.rglob('uploaded-*.json'))),1)

    def test_lost_source_response_reuses_it_and_regenerates_only_missing_picture(self):
        self.client.lose_source_response = True
        with self.assertRaises(TimeoutError):
            self.run_upload()
        self.lose_scratch()
        result = self.run_upload()
        self.assertEqual(result['cache_hits'], {'source':True,'picture':False})
        self.assertEqual((self.converted,self.pictures),(1,2))
        self.assertEqual(sum(n=='put' for n,_ in self.client.calls),2)

    def test_expired_s3_source_regenerates_from_master_without_replacing_metadata(self):
        first = self.run_upload()
        del self.client.objects[next(k for k in self.client.objects if k.endswith('cbi16.wav'))]
        self.lose_scratch()
        result = self.run_upload()
        self.assertEqual(first['objects'],result['objects'])
        self.assertEqual((self.converted,self.pictures),(2,1))

    def test_foreign_preparation_and_changed_request_refuse_before_client_calls(self):
        self.spec['expected']['selection'] = [0,9]
        with self.assertRaisesRegex(ValueError,'request implementation'):
            self.run_upload()
        self.assertEqual(self.client.calls,[])
