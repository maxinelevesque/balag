"""Preempted physical attempts and closed replay with real byte contracts."""
from copy import deepcopy
import shutil
import unittest
from unittest.mock import patch

from balag import jobs, render_calls as calls
from balag.errors import BalagError
from scripts import compiled_worker_attempt as attempts


class AttemptTests(unittest.TestCase):
    def setUp(self):
        from test_render_calls_source import CompiledCallTests, Backend
        self.fixture = CompiledCallTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.backend = Backend()
        self.call = self.fixture.order[0]
        self.slot = 'a'*32
        self.base = self.fixture.storage/'calls'/self.call.id.replace(':','-')/self.slot
        self.task = calls.task_document(self.fixture.compiled,self.call.id,{},cache_policy={'allowed_misses':None})
        self.wave = jobs._seal({'contract':'compiled-dispatch-wave-v1','attempt':'b'*32,
            'execution':'c'*32,'request_id':'d'*64,
            'tasks':{self.call.id:{'slot':self.slot,'task':self.task}}},'id')
        calls.check_dispatch_wave(self.wave,self.task,expected_id=self.wave['id'],execution='c'*32,
            request_id='d'*64,call_id=self.call.id,slot=self.slot,attempt='b'*32)

    def close(self,leaf):
        result = calls.execute(self.fixture.compiled,leaf/'input',expected_id=self.task['id'],
            storage=self.fixture.storage,output=leaf/'output',work=self.fixture.root/('work-'+leaf.name),
            backend=self.backend,runtime_id='byte-control',asset_root=self.fixture.assets)
        pub = calls.publish_result(self.fixture.compiled,leaf/'output',task_directory=leaf/'input',
            expected_task_id=self.task['id'],expected_result_id=result['id'],storage=self.fixture.storage,
            asset_root=self.fixture.assets)
        calls.release_private(leaf/'output',storage=self.fixture.storage,expected_result_id=result['id'])
        return result,pub

    def test_partial_retry_uses_new_directory_and_keeps_original_bytes(self):
        first,old = attempts.create(self.base,self.task,self.wave,calls)
        (old/'output').mkdir()
        partial = old/'output/audio-0.wav'
        partial.write_bytes(b'preempted incomplete audio')
        self.assertIsNone(attempts.replay(self.fixture.compiled,self.base,self.task,self.wave,calls))
        second,fresh = attempts.create(self.base,self.task,self.wave,calls)
        self.assertNotEqual(first,second)
        result,pub = self.close(fresh)
        self.assertEqual(partial.read_bytes(),b'preempted incomplete audio')
        recovered = attempts.replay(self.fixture.compiled,self.base,self.task,self.wave,calls)
        self.assertEqual((recovered[0],recovered[2]['id'],recovered[3]['id']),(second,result['id'],pub['id']))
        self.assertEqual(attempts.closed_results(self.base.parent),[(self.slot,second,fresh/'output/result.json')])

    def test_completed_publication_replays_without_new_producer_or_private_pcm(self):
        identity,leaf = attempts.create(self.base,self.task,self.wave,calls)
        result,pub = self.close(leaf)
        self.assertFalse(list((leaf/'output').glob('audio-*.wav')))
        with patch.object(calls,'execute',side_effect=AssertionError('No repeated producer')):
            replay = attempts.replay(self.fixture.compiled,self.base,self.task,self.wave,calls)
        self.assertEqual((replay[0],replay[2]['id'],replay[3]['id']),(identity,result['id'],pub['id']))

    def test_legacy_closed_layout_is_still_readable(self):
        (self.base/'input').mkdir(parents=True)
        calls.save(self.base/'input/task.json',self.task)
        calls.save(self.base/'wave.json',self.wave)
        result,pub = self.close(self.base)
        replay = attempts.replay(self.fixture.compiled,self.base,self.task,self.wave,calls)
        self.assertIsNone(replay[0])
        self.assertEqual(replay[2]['id'],result['id'])
        self.assertEqual(attempts.closed_results(self.base.parent),[(self.slot,None,self.base/'output/result.json')])

    def test_identical_closed_attempts_allow_local_receipt_bindings_to_differ(self):
        first,old = attempts.create(self.base,self.task,self.wave,calls)
        original,_ = self.close(old)
        second,new = attempts.create(self.base,self.task,self.wave,calls)
        other,_ = self.close(new)
        self.assertNotEqual(original['id'],other['id'])
        replay = attempts.replay(self.fixture.compiled,self.base,self.task,self.wave,calls)
        self.assertIn(replay[0],(first,second))
        self.assertNotEqual(attempts.content({'binding':'first'}),attempts.content({'binding':'second'}))

    def test_foreign_task_wave_or_publication_never_authorize_replay(self):
        identity,leaf = attempts.create(self.base,self.task,self.wave,calls)
        self.close(leaf)
        changed = deepcopy(self.task)
        changed['id'] = '0'*64
        with self.assertRaises((BalagError,ValueError)):
            attempts.replay(self.fixture.compiled,self.base,changed,self.wave,calls)
        changed = deepcopy(self.wave)
        changed['id'] = '0'*64
        with self.assertRaises((BalagError,ValueError)):
            attempts.replay(self.fixture.compiled,self.base,self.task,changed,calls)
        (leaf/'publication.json').write_text('{}')
        with self.assertRaises((BalagError,ValueError)):
            attempts.replay(self.fixture.compiled,self.base,self.task,self.wave,calls)

    def test_links_invalid_locators_and_attempt_exhaustion_refuse(self):
        identity,leaf = attempts.create(self.base,self.task,self.wave,calls)
        link = self.base/'attempts'/('0'*32)
        link.symlink_to(leaf,target_is_directory=True)
        with self.assertRaises((BalagError,ValueError)):
            attempts.locations(self.base)
        link.unlink()
        for number in range(15):
            (self.base/'attempts'/f'{number:032x}').mkdir()
        with self.assertRaisesRegex(ValueError,'16physical'):
            attempts.create(self.base,self.task,self.wave,calls)
        for invalid in ('../escape','0'*31,False):
            with self.assertRaises(ValueError):
                attempts.directory(self.base,invalid)
        self.assertTrue((leaf/'input/task.json').is_file())

    def test_nested_attempt_roots_preserve_the_same_resumable_cache(self):
        from test_render_cache_retention_source import RetentionTests
        from balag import render_cache_retention as retention
        fixture = RetentionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        before = retention.plan(fixture.storage)
        for index,logical in enumerate(sorted((fixture.base/'calls').glob('*/*'))):
            temporary = fixture.storage/f'relocate-{index}'
            logical.rename(temporary)
            (logical/'attempts').mkdir(parents=True)
            shutil.move(temporary,logical/'attempts'/('e'*32))
        after = retention.plan(fixture.storage)
        self.assertEqual(before['delete'],after['delete'])
        self.assertEqual(before['executions'],after['executions'])
