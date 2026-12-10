"""Durable stage-control tests use synthetic headers, never an audio backend."""
import copy
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs
from balag.errors import BalagError
from balag.project import digest

ROOT = Path(__file__).resolve().parents[1]


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        (self.source / 'instruments').mkdir(parents=True)
        (self.source / 'balag.toml').write_text('schema_version=1\ntempo=120\nbars=1\nsample_rate=8000\nseed=1\n')
        (self.source / 'patterns.toml').write_text('a="C4"\n')
        (self.source / 'arrangement.toml').write_text('[[tracks]]\nid="tone"\ninstrument="kick"\nregions=[{bars=[1,1],pattern="a"}]\n')
        shutil.copyfile(ROOT / 'examples/techno/instruments/kick.toml', self.source / 'instruments/kick.toml')
        self.job = self.root / 'job'
        self.created = jobs.create_job(self.source, self.job)
        self.wave = self.root / 'mix.wav'
        payload = bytes(16000 * 8)
        fmt = struct.pack('<HHIIHH', 3, 2, 8000, 64000, 8, 32)
        self.wave.write_bytes(b'RIFF' + struct.pack('<I', 36 + len(payload)) + b'WAVEfmt ' + struct.pack('<I', 16) + fmt + b'data' + struct.pack('<I', len(payload)) + payload)
        self.metrics = self.root / 'analysis.json'
        self.metrics.write_text('{"fixture":"synthetic test metadata, not measured audio"}')
        self.mp3 = self.root / 'listening.mp3'
        self.mp3.write_bytes(b'test-only worker byte publication fixture')
        self.runtime = {'backend': {'name': 'synthetic-test-only'}, 'sample_rate': 8000}

    def publish_render(self):
        return jobs.publish_stage(self.job, 'render', {'mix.wav': self.wave}, runtime=self.runtime)

    def test_identity_is_location_independent_and_snapshot_is_immutable(self):
        other = self.root / 'other'
        request = jobs.create_job(self.source, other)
        self.assertEqual(request['job_id'], self.created['job_id'])
        (self.source / 'patterns.toml').write_text('a="D4"\n')
        self.assertEqual(jobs.status(self.job)['state'], 'ready')
        (self.job / 'source/patterns.toml').write_text('a="D4"\n')
        with self.assertRaisesRegex(BalagError, 'snapshot'):
            jobs.status(self.job)

    def test_fresh_process_reads_partial_receipts_and_published_artifacts(self):
        receipt = self.publish_render()
        code = 'import json,sys; from balag.jobs import status; print(json.dumps(status(sys.argv[1])))'
        output = subprocess.check_output([sys.executable, '-c', code, str(self.job)], text=True)
        value = json.loads(output)
        self.assertEqual(value['state'], 'partial')
        self.assertEqual(value['next_stage'], 'analysis')
        self.assertEqual(value['process_liveness'], 'unknown')
        self.assertEqual(value['verified_stages']['render']['receipt_id'], receipt['receipt_id'])
        artifact = jobs.artifacts(self.job)['artifacts'][0]
        self.assertEqual((self.job / artifact['path']).read_bytes(), self.wave.read_bytes())

    def test_corruption_is_invalid_and_repair_makes_old_descendants_stale(self):
        self.publish_render()
        jobs.publish_stage(self.job, 'analysis', {'analysis.json': self.metrics}, runtime=self.runtime)
        jobs.publish_stage(self.job, 'audition', {'listening.mp3': self.mp3}, runtime=self.runtime)
        self.assertEqual(jobs.status(self.job)['state'], 'complete')
        path = self.job / jobs.artifacts(self.job)['artifacts'][0]['path']
        path.write_bytes(path.read_bytes()[:-1] + b'1')
        result = jobs.status(self.job)
        self.assertEqual(result['state'], 'invalid')
        self.assertEqual(result['next_stage'], 'render')
        self.assertEqual(result['verified_stages'], {})
        self.publish_render()
        result = jobs.status(self.job)
        self.assertEqual(result['state'], 'invalid')
        self.assertEqual(result['invalid']['stage'], 'analysis')
        jobs.publish_stage(self.job, 'analysis', {'analysis.json': self.metrics}, runtime=self.runtime)
        jobs.publish_stage(self.job, 'audition', {'listening.mp3': self.mp3}, runtime=self.runtime)
        self.assertEqual(jobs.status(self.job)['state'], 'complete')

    def test_stale_implementation_and_runtime_cannot_be_reused(self):
        self.publish_render()
        with self.assertRaisesRegex(BalagError, 'runtime'):
            jobs.publish_stage(self.job, 'analysis', {'analysis.json': self.metrics}, runtime={'backend': 'different'})
        changed = copy.deepcopy(jobs.implementation_identity())
        changed['identity'] = '0' * 64
        with patch('balag.jobs.implementation_identity', return_value=changed):
            self.assertFalse(jobs.status(self.job)['implementation_matches'])
            with self.assertRaisesRegex(BalagError, 'stale'):
                jobs.execution_plan(self.job)
            with self.assertRaisesRegex(BalagError, 'implementation'):
                self.publish_render()

    def test_wrong_geometry_and_missing_parents_refuse_publication(self):
        with self.assertRaisesRegex(BalagError, 'preceding'):
            jobs.publish_stage(self.job, 'analysis', {'analysis.json': self.metrics}, runtime=self.runtime)
        truncated = self.root / 'truncated.wav'
        truncated.write_bytes(self.wave.read_bytes()[:-100])
        with self.assertRaises(BalagError):
            jobs.publish_stage(self.job, 'render', {'mix.wav': truncated}, runtime=self.runtime)
        request = json.loads((self.job / 'request.json').read_text())
        request['geometry']['frames'] = 12
        request['job_id'] = digest({k: v for k, v in request.items() if k != 'job_id'})
        (self.job / 'request.json').write_text(json.dumps(request))
        with self.assertRaisesRegex(BalagError, 'geometry'):
            jobs.status(self.job)

    def test_symlinks_and_overwrites_are_rejected_without_mutating_prior_output(self):
        with self.assertRaises(BalagError):
            jobs.create_job(self.source, self.job)
        link = self.root / 'linked.wav'
        link.symlink_to(self.wave)
        with self.assertRaises(OSError):
            jobs.publish_stage(self.job, 'render', {'mix.wav': link}, runtime=self.runtime)
        with self.assertRaises(BalagError):
            jobs.publish_stage(self.job, 'render', {'../mix.wav': self.wave}, runtime=self.runtime)
        self.assertEqual(jobs.status(self.job)['state'], 'ready')
        (self.job / 'stages').rmdir()
        (self.job / 'stages').symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(BalagError):
            jobs.status(self.job)

    def test_cli_remains_source_only_and_plan_cannot_claim_execution(self):
        code = '''
import builtins,sys
original=builtins.__import__
def guard(name,*args,**kwargs):
    if name.split('.')[0] in {'numpy','scipy','supriya','soundfile','matplotlib'}:
        raise AssertionError(name)
    return original(name,*args,**kwargs)
builtins.__import__=guard
from balag.cli import main
raise SystemExit(main())
'''
        result = subprocess.run([sys.executable, '-c', code, 'job', 'plan', str(self.job), '--json'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)['execution'], 'plan_only')
