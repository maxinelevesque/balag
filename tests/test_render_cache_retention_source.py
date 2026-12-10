"""Reference-aware cache deletion, stale plans and interrupted sweeps; no DSP."""
import json
import shutil
import unittest
from unittest.mock import patch

from balag import jobs, render_cache_retention as retention, render_calls as calls
from balag.errors import BalagError
from balag.render_node_cache import Cache
from balag.render_plan import lower
from scripts.master_programme_export_child import cached_programme


class RetentionTests(unittest.TestCase):
    def setUp(self):
        from test_compiled_production_public_source import CompiledProgrammeTests
        self.fixture = CompiledProgrammeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.storage = self.fixture.fixture.storage
        self.key = self.fixture.published['programme_id']
        self.programme, _ = cached_programme(self.storage/'programmes', self.key, self.fixture.output)
        self.execution = '1'*32
        self.base = self.storage/'compiled-executions'/self.execution
        self.base.mkdir(parents=True)
        self.request = jobs._seal({'contract':'compiled-production-execution-v1',
            'source_commit':'2'*40,'plan_id':self.fixture.compiled.plan.identity,
            'handle_id':'3'*64,'dispatch_id':'4'*64}, 'id')
        calls.save(self.base/'request.json', self.request)
        for index, call in enumerate(lower(self.fixture.compiled.plan)):
            leaf = self.base/'calls'/call.id.replace(':','-')/f'{index:032x}'
            leaf.mkdir(parents=True)
            shutil.copytree(self.storage/f'saved-task-{index}', leaf/'input')
            shutil.copytree(self.storage/f'saved-output-{index}', leaf/'output')
        self.orphan = self.storage/'orphan.json'
        self.orphan.write_text('{"neutral_control":"unreferenced metadata"}')
        self.orphan_path, self.orphan_fact = Cache(self.storage).promote_file(self.orphan, metadata=True)
        self.unknown = self.storage/'renderer-stages/unknown-future-file'
        self.unknown.write_bytes(b'preserve unknown storage')
        self.empty_unknown = self.storage/'renderer-stages/unknown-empty-directory'
        self.empty_unknown.mkdir()

    def complete(self):
        result = jobs._seal({'complete':True,'contract':'production-graph-result-v1','render_mode':'compiled',
            'handle_id':self.request['handle_id'],'dispatch_id':self.request['dispatch_id'],'compiled_execution':self.execution,
            'compiled_request_id':self.request['id'],'compiled_plan_id':self.request['plan_id'],
            'source_commit':self.request['source_commit'],'programme':{'programme_id':self.key}}, 'id')
        calls.save(self.base/'completion.json', jobs._seal({'contract':retention.COMPLETION,
            'execution':self.execution,'request_id':self.request['id'],'result':result}, 'id'))

    def planned(self):
        value = retention.plan(self.storage)
        folder = self.storage/'retention/plans'
        folder.mkdir(parents=True, exist_ok=True)
        calls.save(folder/(value['id']+'.json'), value)
        return value

    def test_resumable_computations_survive_while_unreferenced_metadata_is_collectable(self):
        value = self.planned()
        self.assertEqual(value['executions'][self.execution], 'resumable')
        self.assertIn(self.orphan_path.relative_to(self.storage).as_posix(), value['delete'])
        self.assertFalse(any('/compiled-node-index-' in p for p in value['delete']))
        result = retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.assertGreater(result['removed_bytes'], 0)
        self.assertFalse(self.orphan_path.exists())
        self.assertTrue(self.unknown.exists())
        self.assertTrue(self.empty_unknown.is_dir())
        self.assertTrue(list((self.storage/'renderer-stages/compiled-node-index-v2').glob('*.ready.json')))
        self.assertEqual(retention.apply(self.storage, value['id'], exclusive=lambda: True), result)

    def test_planning_does_not_read_protected_pcm_but_consumers_still_authenticate_it(self):
        original = jobs._hash_file
        def guarded(path, **kwargs):
            if path.suffix == '.wav' and path.is_relative_to(self.storage/'renderer-stages'):
                raise AssertionError('Planner read protected PCM')
            return original(path, **kwargs)
        with patch.object(jobs,'_hash_file',side_effect=guarded):
            value = retention.plan(self.storage)
        self.assertEqual(value['candidate_pcm_bytes'], 0)
        cache = Cache(self.storage)
        path = next(cache.blobs.directory.glob('*/obj-*.wav'))
        raw = path.read_bytes()
        fact = original(path)
        path.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        with self.assertRaisesRegex(BalagError,'bytes changed'):
            cache.object(fact)

    def test_unreferenced_candidates_are_chosen_by_reference_not_rehashed(self):
        # Approved 2026-12-09: a same-size corrupt candidate that nothing references is
        # deleted like any other garbage; the saved master and its chunks stay intact.
        self.complete()
        before = {p.name: jobs._hash_file(p) for p in (self.programme/'chunks').glob('*.wav')}
        path = next(Cache(self.storage).blobs.directory.glob('*/obj-*.wav'))
        raw = path.read_bytes()
        path.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        value = self.planned()
        retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.assertEqual(before, {p.name: jobs._hash_file(p) for p in (self.programme/'chunks').glob('*.wav')})

    def test_size_changed_candidate_is_still_preserved(self):
        self.complete()
        path = next(Cache(self.storage).blobs.directory.glob('*/obj-*.wav'))
        path.write_bytes(path.read_bytes() + b"x")
        with self.assertRaisesRegex(BalagError, 'recorded size|bytes changed'):
            retention.plan(self.storage)
        self.assertTrue(self.orphan_path.exists())

    def test_completed_cache_can_be_evicted_without_removing_saved_master(self):
        self.complete()
        before = {p.name:jobs._hash_file(p) for p in (self.programme/'chunks').glob('*.wav')}
        value = self.planned()
        self.assertEqual(value['executions'][self.execution], 'complete')
        self.assertTrue(any('/compiled-node-index-' in p for p in value['delete']))
        retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.assertEqual(before, {p.name:jobs._hash_file(p) for p in (self.programme/'chunks').glob('*.wav')})
        self.assertEqual(cached_programme(self.storage/'programmes', self.key)[0], self.programme)
        self.assertTrue((self.base/'completion.json').exists())

    def test_foreign_completion_cannot_make_resumable_results_collectable(self):
        self.complete()
        path = self.base/'completion.json'
        value = jobs._unseal(json.loads(path.read_text()), 'id')
        result = value['result']
        value['result'] = jobs._seal({**{k:v for k,v in result.items() if k != 'id'},
                                     'compiled_plan_id':'0'*64}, 'id')
        value = jobs._seal({k:v for k,v in value.items() if k != 'id'}, 'id')
        path.write_text(json.dumps(value))
        with self.assertRaisesRegex(BalagError,'completion'):
            retention.plan(self.storage)
        self.assertTrue(self.orphan_path.exists())

    def test_linked_retention_registry_is_refused_before_writes(self):
        outside = self.fixture.fixture.root/'outside-pin-store'
        outside.mkdir()
        (self.storage/'retention').symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(BalagError, 'symlink'):
            retention.pin(self.storage, programmes=[self.key])
        self.assertEqual(list(outside.iterdir()), [])

    def test_working_pin_keeps_completed_intermediates_and_unpin_invalidates_old_plan(self):
        self.complete()
        pin = retention.pin(self.storage, programmes=[self.key], executions=[self.execution])
        self.assertEqual(retention.pin(self.storage, programmes=[self.key], executions=[self.execution]), pin)
        value = self.planned()
        self.assertEqual(value['executions'][self.execution], 'pinned')
        self.assertFalse(any('/compiled-node-index-' in p for p in value['delete']))
        retention.unpin(self.storage, pin['id'])
        with self.assertRaisesRegex(BalagError, 'changed'):
            retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.assertTrue(self.orphan_path.exists())

    def test_interrupted_sweep_resumes_after_index_removal_before_blob_removal(self):
        self.interrupted_sweep(2)

    def test_interrupted_sweep_resumes_after_blob_markers_before_payload_removal(self):
        self.interrupted_sweep(3)

    def interrupted_sweep(self, stop):
        self.complete()
        value = self.planned()
        checkpoints = []
        def interrupted():
            checkpoints.append(True)
            if len(checkpoints) == stop:
                raise OSError('owned interruption after index removal')
        with self.assertRaisesRegex(OSError, 'owned interruption'):
            retention.apply(self.storage, value['id'], exclusive=lambda: True, checkpoint=interrupted)
        self.assertFalse(list((self.storage/'renderer-stages/compiled-node-index-v2').glob('*.ready.json')))
        self.assertTrue(self.orphan_path.exists())
        result = retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.assertEqual(result['removed_files'], len(value['delete']))
        self.assertFalse(self.orphan_path.exists())

    def test_conflicting_same_key_entries_are_preserved_instead_of_collected(self):
        self.complete()
        index = self.storage/'renderer-stages/compiled-node-index-v2'
        old = jobs._unseal(json.loads(next(index.glob('*.ready.json')).read_text()), 'id')
        cache = Cache(self.storage)
        entry = jobs._unseal(json.loads(cache.object(old['entry'], metadata=True).read_text()), 'id')
        entry['identities']['conflicting-control'] = '0'*64
        entry = jobs._seal({k:v for k,v in entry.items() if k != 'id'}, 'id')
        source = self.storage/'conflicting-entry.json'
        calls.save(source, entry)
        _, fact = cache.promote_file(source, metadata=True)
        slot = 'f'*32
        row = jobs._seal({**{k:v for k,v in old.items() if k != 'id'}, 'entry':fact, 'slot':slot}, 'id')
        calls.save(index/(row['key']+'-'+slot+'.ready.json'), row)
        with self.assertRaisesRegex(BalagError, 'Conflicting'):
            retention.plan(self.storage)
        self.assertTrue(self.orphan_path.exists())

    def test_deletion_plan_cannot_escape_the_managed_cache(self):
        value = self.planned()
        changed = {**{k:v for k,v in value.items() if k != 'id'}, 'delete':['../outside']}
        changed['inventory']['../outside'] = {'bytes':1,'sha256':'0'*64}
        changed = jobs._seal(changed, 'id')
        calls.save(self.storage/'retention/plans'/(changed['id']+'.json'), changed)
        with self.assertRaisesRegex(BalagError, 'escapes'):
            retention.apply(self.storage, changed['id'], exclusive=lambda: True)
        self.assertTrue(self.orphan_path.exists())

    def test_cli_returns_bounded_summary_and_keeps_full_plan_outside_storage(self):
        from balag.cli import parser, dispatch
        target = self.fixture.fixture.root/'inspected-plan.json'
        result = dispatch(parser().parse_args(['cache','plan',str(self.storage),'--output',str(target),'--json']))
        value = json.loads(target.read_text())
        self.assertEqual(result['plan_id'], value['id'])
        self.assertLess(len(json.dumps(result)), 2000)
        self.assertNotIn('delete', result)
        with self.assertRaisesRegex(BalagError,'outside'):
            dispatch(parser().parse_args(['cache','plan',str(self.storage),'--output',str(self.storage/'bad.json')]))

    def test_changed_roots_block_resuming_an_interrupted_sweep(self):
        self.complete()
        value = self.planned()
        def interrupted():
            raise OSError('stop after durable intent')
        with self.assertRaises(OSError):
            retention.apply(self.storage, value['id'], exclusive=lambda: True, checkpoint=interrupted)
        retention.pin(self.storage, programmes=[self.key])
        with self.assertRaisesRegex(BalagError, 'roots changed'):
            retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.assertTrue(self.orphan_path.exists())

    def test_corrupt_missing_and_linked_content_refuse_before_deletion(self):
        value = self.planned()
        raw = self.orphan_path.read_bytes()
        self.orphan_path.write_bytes(raw[:-1]+b'x')
        with self.assertRaisesRegex(BalagError, 'bytes changed'):
            retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.orphan_path.write_bytes(raw)
        self.orphan_path.unlink()
        with self.assertRaises(BalagError):
            retention.plan(self.storage)
        self.orphan_path.symlink_to(self.orphan)
        with self.assertRaisesRegex(BalagError, 'regular unlinked'):
            retention.plan(self.storage)

    def test_exclusivity_is_required_before_any_apply_and_rechecked_between_phases(self):
        value = self.planned()
        with self.assertRaisesRegex(BalagError, 'exclusive'):
            retention.apply(self.storage, value['id'], exclusive=lambda: False)
        checks = iter([True, False])
        with self.assertRaisesRegex(BalagError, 'exclusive'):
            retention.apply(self.storage, value['id'], exclusive=lambda: next(checks))
        self.assertTrue(self.orphan_path.exists())

    def test_unfinished_objects_and_provenance_hashes_do_not_become_storage_edges(self):
        partial = self.orphan_path.parent.parent/'unfinished-object'/'.unfinished.partial'
        partial.parent.mkdir()
        partial.write_bytes(b'incomplete writer evidence')
        request = {**{k:v for k,v in self.request.items() if k != 'id'}, 'provenance_hash':self.orphan_fact['sha256']}
        (self.base/'request.json').write_text(json.dumps(jobs._seal(request,'id')))
        value = self.planned()
        retention.apply(self.storage, value['id'], exclusive=lambda: True)
        self.assertTrue(partial.exists())
        self.assertFalse(self.orphan_path.exists())


if __name__ == '__main__':
    unittest.main()
