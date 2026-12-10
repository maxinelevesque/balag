"""Session pointers over real jobs and protected variants; no DSP or provider calls."""
import copy
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs, production_session as session
from balag.authoring import _dump_toml, read_source
from balag.errors import BalagError

ROOT = Path(__file__).resolve().parents[1]


class SessionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source'
        shutil.copytree(ROOT / 'examples/performance-source15', self.source)
        self.job = self.root / 'job'
        jobs.create_job(self.source, self.job)
        self.directory = self.root / 'session'
        self.declaration = {'schema_version': 1, 'id': 'new-answer',
                            'reason': 'Source-only control; no listening claim.',
                            'protect': [{'bars': [1, 2], 'tracks': ['lead', 'pulse']}]}

    def create(self):
        return session.create(self.job, self.directory, id='fixture', title='Session control')

    def candidate(self):
        path = self.root / 'candidate'
        shutil.copytree(self.source, path)
        data = read_source(path)
        data['tracks'][0]['notes'][-1]['pitch'] = 'B4'
        (path / 'arrangement.toml').write_text(_dump_toml({'tracks': data['tracks']}))
        return path

    def test_create_inspect_and_fresh_cli_never_launch_or_duplicate_original(self):
        before = jobs.status(self.job)
        with patch('balag.production_remote.create', side_effect=AssertionError('must not submit')):
            result = self.create()
            self.assertEqual(result['job_state'], 'ready')
            self.assertEqual(result['next_action'], 'submit_existing_job')
            self.assertEqual(session.inspect(self.directory)['session_receipt_id'], result['session_receipt_id'])
        self.assertEqual(jobs.status(self.job), before)
        self.assertFalse((self.directory / 'job').exists())
        command = [sys.executable, '-m', 'balag.cli', 'production', 'session-inspect',
                   str(self.directory), '--max-bytes', '6000', '--json']
        run = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(json.loads(run.stdout)['session_receipt_id'], result['session_receipt_id'])
        self.assertLessEqual(len(run.stdout.encode()), 6000)
        with self.assertRaises(BalagError):
            self.create()

    def test_revise_uses_existing_protection_and_keeps_history(self):
        original = self.create()
        result = session.revise(self.directory, self.candidate(), self.declaration)
        self.assertEqual(result['active'], 'new-answer')
        self.assertEqual([r['id'] for r in result['entries']], ['original', 'new-answer'])
        self.assertEqual(result['entries'][0]['job_id'], original['entries'][0]['job_id'])
        self.assertEqual(result['revision']['parent_evidence_status'], 'current')
        self.assertNotEqual(result['entries'][0]['source_id'], result['entries'][1]['source_id'])
        self.assertFalse((self.directory / 'remote').exists())
        self.assertEqual(result['revision']['raw_input_comparison']['unchanged_inputs'], ['pulse'])
        retained = (self.directory / 'session.json').read_bytes()
        with self.assertRaisesRegex(BalagError, 'already exists'):
            session.revise(self.directory, self.source, self.declaration)
        self.assertEqual((self.directory / 'session.json').read_bytes(), retained)

    def test_protected_edit_rejects_without_advancing_session(self):
        self.create()
        before = (self.directory / 'session.json').read_bytes()
        candidate = self.candidate()
        data = read_source(candidate)
        data['tracks'][0]['notes'][0]['pitch'] = 'Eb4'
        (candidate / 'arrangement.toml').write_text(_dump_toml({'tracks': data['tracks']}))
        with self.assertRaisesRegex(BalagError, 'Protected'):
            session.revise(self.directory, candidate, self.declaration)
        self.assertEqual((self.directory / 'session.json').read_bytes(), before)
        self.assertFalse((self.directory / 'variants/new-answer').exists())

    def test_corrupt_manifest_wrong_job_and_unknown_lineage_refuse(self):
        self.create()
        path = self.directory / 'session.json'
        original = json.loads(path.read_text())
        for corrupt in ('unsealed', 'different-job', 'lineage', 'unknown-field'):
            value = copy.deepcopy(original)
            if corrupt == 'unsealed':
                value['title'] = 'tamper'
            elif corrupt == 'different-job':
                value['entries'][0]['job_id'] = 'a' * 64
            elif corrupt == 'lineage':
                value['entries'][0]['parent'] = 'missing'
            else:
                value['future'] = True
            if corrupt != 'unsealed':
                value = jobs._seal({k: v for k, v in value.items() if k != 'session_receipt_id'},
                                   'session_receipt_id')
            path.write_text(json.dumps(value))
            with self.subTest(corrupt=corrupt), self.assertRaises(BalagError):
                session.inspect(self.directory)
        path.write_text(json.dumps(original))

    def test_existing_unknown_remote_handle_never_creates_a_duplicate(self):
        self.create()
        target = self.directory / 'remote/original'
        target.mkdir(parents=True)
        with patch('balag.production_remote.create', side_effect=AssertionError('duplicate')):
            with self.assertRaises((BalagError, OSError)):
                session.resume(self.directory)
        self.assertTrue(target.exists())

    def test_complete_old_source_session_is_a_noop_without_provider_or_dsp(self):
        request = jobs._request(self.job)
        frames, rate = request['geometry']['frames'], request['geometry']['sample_rate']
        pcm = bytes(frames * 8)
        wave = self.root / 'declared-silent.wav'
        wave.write_bytes(b'RIFF' + struct.pack('<I', len(pcm) + 36) + b'WAVEfmt ' +
            struct.pack('<IHHIIHH', 16, 3, 2, rate, rate * 8, 8, 32) + b'data' + struct.pack('<I', len(pcm)) + pcm)
        analysis = self.root / 'declared-analysis.json'
        analysis.write_text('{"fixture":"control-plane only; no measured audio claim"}')
        mp3 = self.root / 'declared-listening.mp3'
        mp3.write_bytes(b'control-plane fixture, not playable audio')
        runtime = {'fixture': 'declared silent serialization, no renderer invoked'}
        for name, files in (('render', {'mix.wav': wave}), ('analysis', {'analysis.json': analysis}),
                            ('audition', {'listening.mp3': mp3})):
            jobs.publish_stage(self.job, name, files, runtime=runtime)
        self.create()
        with patch.object(jobs, 'implementation_identity', return_value={'fixture': 'new source implementation'}), \
                patch('balag.production_remote.create') as create, patch('balag.production_remote.resume') as resume:
            self.assertFalse(session.inspect(self.directory)['implementation_matches_current'])
            result = session.resume(self.directory)
        self.assertEqual(result['execution'], 'not_started_complete_job')
        create.assert_not_called()
        resume.assert_not_called()

    def test_resume_delegates_to_existing_controller_and_retains_one_location(self):
        self.create()
        def create(job, target, **options):
            self.assertEqual(Path(job).resolve(), self.job.resolve())
            self.assertEqual(options['stop_after'], 'render')
            # No invented remote or audio evidence. The real controller's source
            # tests cover the durable handle; this fixture only observes delegation.
            return {'fixture': 'no_execution'}
        with patch('balag.production_remote.create', side_effect=create) as delegated:
            result = session.resume(self.directory, stop_after='render')
            self.assertEqual(delegated.call_count, 1)
            self.assertEqual(result['remote_result'], {'fixture': 'no_execution'})
            self.assertEqual(result['session']['next_action'], 'restore_missing_remote_handle')
            with self.assertRaisesRegex(BalagError, 'missing'):
                session.resume(self.directory)
            self.assertEqual(delegated.call_count, 1)

    def test_relocation_of_job_and_session_together_keeps_relative_binding(self):
        before = self.create()
        moved = self.root / 'moved'
        moved.mkdir()
        shutil.move(str(self.job), moved / 'job')
        shutil.move(str(self.directory), moved / 'session')
        after = session.inspect(moved / 'session')
        self.assertEqual(before['session_receipt_id'], after['session_receipt_id'])
        self.assertEqual(after['entries'], before['entries'])

    def test_published_variant_survives_index_failure_and_can_be_adopted(self):
        self.create()
        candidate = self.candidate()
        with patch.object(session, '_save', side_effect=OSError('declared index write failure')):
            with self.assertRaises(OSError):
                session.revise(self.directory, candidate, self.declaration)
        view = session.inspect(self.directory)
        self.assertEqual(view['active'], 'original')
        self.assertEqual(view['unregistered_variants'], ['new-answer'])
        self.assertEqual(view['next_action'], 'inspect_and_adopt_retained_variant')
        with self.assertRaisesRegex(BalagError, 'Unregistered'):
            session.resume(self.directory)
        view = session.adopt(self.directory, 'new-answer', parent='original')
        self.assertEqual(view['active'], 'new-answer')
        self.assertEqual(view['unregistered_variants'], [])
        self.assertEqual(session.select(self.directory, 'original')['active'], 'original')
        self.assertEqual(session.select(self.directory, 'new-answer')['active'], 'new-answer')

    def test_attach_existing_restored_handle_checks_exact_job_source(self):
        remote = self.root / 'restored-handle'
        remote.mkdir()
        state = jobs.status(self.job)
        bound = {key: state[key] for key in ('job_id', 'source_id')}
        bound['job'] = str(self.job)
        bound['contract'] = 'production-remote-status-v1'
        with patch('balag.production_remote.inspect', return_value=bound):
            view = session.create(self.job, self.directory, id='restored', remote=remote)
            self.assertEqual(view['remote'], bound)
            self.assertEqual(view['next_action'], 'resume_existing_handle')
        wrong = {**bound, 'job_id': 'f' * 64}
        with patch('balag.production_remote.inspect', return_value=wrong), \
                self.assertRaisesRegex(BalagError, 'another job/source'):
            session.create(self.job, self.root / 'wrong', id='wrong', remote=remote)
        self.assertFalse((self.root / 'wrong').exists())
        derivative = {**bound, 'contract': 'production-field-remote-status-v1'}
        with patch('balag.production_remote.inspect', return_value=derivative), \
                self.assertRaisesRegex(BalagError, 'another job/source'):
            session.create(self.job, self.root / 'derivative', id='derivative', remote=remote)
        self.assertFalse((self.root / 'derivative').exists())

    def test_lock_bound_and_import_are_lightweight(self):
        self.create()
        with session._control(self.directory), self.assertRaisesRegex(BalagError, 'Another session'):
            session.resume(self.directory)
        with self.assertRaisesRegex(BalagError, 'max-bytes'):
            session.inspect(self.directory, max_bytes=10)
        script = "import sys;from balag import production_session;assert not ({'numpy','scipy','supriya','soundfile','modal'} & sys.modules.keys())"
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True,
                                env={**os.environ}, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
