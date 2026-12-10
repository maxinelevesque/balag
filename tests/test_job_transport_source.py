"""Checkpoint transfer tests use synthetic fixture bytes, not a DSP worker."""
import hashlib
import io
import json
import tarfile
import unittest

import test_jobs_source as fixtures
from balag import jobs, job_transport
from balag.errors import BalagError


class CheckpointTests(unittest.TestCase):
    setUp = fixtures.JobTests.setUp
    publish_render = fixtures.JobTests.publish_render

    def export(self, name='transfer.tar.gz'):
        path = self.root / name
        receipt = job_transport.export_job(self.job, path)
        return path, receipt

    def test_ready_and_completed_stage_roundtrip_preserve_identity(self):
        for render in (False, True):
            if render:
                self.publish_render()
            path, receipt = self.export(str(render) + '.tar.gz')
            restored = self.root / ('restored-' + str(render))
            result = job_transport.import_job(path, restored,
                expected_job_id=self.created['job_id'], expected_sha256=receipt['sha256'])
            self.assertEqual(result['job_id'], self.created['job_id'])
            self.assertEqual(result['state'], 'partial' if render else 'ready')
            self.assertEqual(result['verified_stages'], jobs.status(self.job)['verified_stages'])

    def test_stage_return_adoption_requires_unchanged_dispatch_prefix(self):
        self.publish_render()
        path, receipt = self.export()
        worker = self.root / 'worker'
        job_transport.import_job(path, worker, expected_job_id=self.created['job_id'], expected_sha256=receipt['sha256'])
        dispatched = {k:v['receipt_id'] for k,v in jobs.status(self.job)['verified_stages'].items()}
        jobs.publish_stage(worker, 'analysis', {'analysis.json': self.metrics}, runtime=self.runtime)
        returned = self.root / 'returned.tar.gz'
        final = job_transport.export_job(worker, returned)
        result = job_transport.adopt_checkpoint(self.job, returned, expected_sha256=final['sha256'], dispatched_receipts=dispatched)
        self.assertEqual(result['next_stage'], 'audition')
        with self.assertRaisesRegex(BalagError, 'advanced'):
            job_transport.adopt_checkpoint(self.job, returned, expected_sha256=final['sha256'], dispatched_receipts=dispatched)

    def test_archive_and_inventory_corruption_cannot_publish(self):
        path, receipt = self.export()
        output = self.root / 'bad'
        with self.assertRaisesRegex(BalagError, 'receipt'):
            job_transport.import_job(path, output, expected_job_id=self.created['job_id'], expected_sha256='0'*64)
        self.assertFalse(output.exists())
        with self.assertRaises(BalagError):
            job_transport.import_job(path, output, expected_job_id='0'*64, expected_sha256=receipt['sha256'])
        self.assertFalse(output.exists())

    def test_unsafe_tar_members_are_rejected_before_extraction(self):
        for index, (name, kind) in enumerate((('../escape', tarfile.REGTYPE), ('source/a', tarfile.SYMTYPE), ('huge-name', tarfile.GNUTYPE_LONGNAME))):
            path = self.root / (str(index) + '.tar.gz')
            with tarfile.open(path, 'w:gz', format=tarfile.USTAR_FORMAT) as archive:
                info = tarfile.TarInfo(name)
                info.type, info.size, info.mode = kind, 1, 0o600
                archive.addfile(info, io.BytesIO(b'x'))
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            with self.assertRaises(BalagError):
                job_transport.import_job(path, self.root / ('out'+str(index)), expected_job_id=self.created['job_id'], expected_sha256=sha)
        self.assertFalse((self.root / 'escape').exists())

    def test_corrupt_stage_is_omitted_not_reused_on_transfer(self):
        self.publish_render()
        name = jobs.artifacts(self.job)['artifacts'][0]['path']
        (self.job / name).write_bytes(b'corrupt')
        path, receipt = self.export()
        restored = self.root / 'restored'
        result = job_transport.import_job(path, restored, expected_job_id=self.created['job_id'], expected_sha256=receipt['sha256'])
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['verified_stages'], {})

    def test_worker_requires_explicit_worker_context_before_dsp(self):
        from unittest.mock import patch
        from balag.job_worker import execute
        with patch.dict('os.environ', {'BALAG_AUDIO_WORKER': '0'}):
            with self.assertRaisesRegex(BalagError, 'worker-only'):
                execute(self.job)

    def test_crop_geometry_uses_absolute_rounded_frame_boundaries(self):
        path = self.source / 'balag.toml'
        path.write_text(path.read_text().replace('tempo=120', 'tempo=132').replace('bars=1', 'bars=3'))
        directory = self.root / 'fractional'
        jobs.create_job(self.source, directory, bars='2-2')
        request = jobs._request(directory)
        expected = round(2 * 4 * 60 / 132 * 8000) - round(4 * 60 / 132 * 8000)
        self.assertEqual(expected, 14546)
        self.assertEqual(request['geometry']['frames'], expected)

    def sample_job(self, *, candidate=False):
        from balag.assets import add_candidate, import_sample
        record = (add_candidate if candidate else import_sample)(self.source, self.wave,
            provenance={'note': 'private provenance fixture never sent to worker'})
        (self.source / 'instruments/kick.toml').write_text(
            'id="kick"\nsample="' + record['id'] + '"\n[envelope]\nattack=0.001\ndecay=0.1\n')
        return record

    def test_promoted_sample_checkpoint_preserves_content_without_private_provenance(self):
        record = self.sample_job()
        sample_job = self.root / 'sample-job'
        created = jobs.create_job(self.source, sample_job)
        private = json.loads((sample_job / 'private-assets.json').read_text())
        self.assertEqual(private['assets'][record['id']], record)
        portable = (sample_job / 'source/.balag-cache/manifest.json').read_text()
        self.assertNotIn('private provenance fixture', portable)
        self.assertNotIn(str(self.root), portable)
        path = self.root / 'sample-checkpoint.tar.gz'
        exported = job_transport.export_job(sample_job, path)
        restored = self.root / 'sample-restored'
        job_transport.import_job(path, restored, expected_job_id=created['job_id'], expected_sha256=exported['sha256'])
        self.assertFalse((restored / 'private-assets.json').exists())
        from balag.assets import load_asset
        loaded = load_asset(restored / 'source', record['id'])
        self.assertEqual(loaded['sha256'], record['sha256'])
        (restored / 'source' / loaded['path']).write_bytes(b'corrupt')
        with self.assertRaisesRegex(BalagError, 'sample bytes'):
            jobs.status(restored)

    def test_candidates_and_reference_bytes_cannot_enter_job_snapshot(self):
        record = self.sample_job(candidate=True)
        with self.assertRaisesRegex(BalagError, 'promoted'):
            jobs.create_job(self.source, self.root / 'scratch-job')
        from balag.assets import add_reference, import_sample, ReferenceAudioError
        promoted = import_sample(self.source, self.wave)
        path = self.source / 'instruments/kick.toml'
        path.write_text(path.read_text().replace(record['id'], promoted['id']))
        add_reference(self.source, self.wave)
        with self.assertRaises(ReferenceAudioError):
            jobs.create_job(self.source, self.root / 'reference-job')

    def test_v1_graph_request_remains_inspectable(self):
        value = json.loads((self.job / 'request.json').read_text())
        value.pop('asset_files_sha256')
        value.pop('job_id')
        value['schema_version'] = 1
        (self.job / 'request.json').write_bytes(jobs._json(jobs._seal(value, 'job_id')))
        self.assertEqual(jobs.status(self.job)['state'], 'ready')

    def test_raw_node_transfer_rechecks_bytes_and_rejects_stale_dispatch(self):
        from balag.job_cache import journal, dispatch_identity
        from balag.project import load
        from balag import job_cache
        request = jobs._request(self.job)
        cache = journal(self.job, request, self.runtime, 'a' * 40)
        name = 'a' * 64 + '.wav'
        import shutil
        shutil.copyfile(self.wave, cache.cache_directory / name)
        cache.record({'schema_version': 1, 'phase': 'synthesis', 'state': 'complete'}, cache.cache_directory / name)
        token = dispatch_identity(self.job)
        path, exported = self.export('raw-transfer.tar.gz')
        restored = self.root / 'raw-restored'
        job_transport.import_job(path, restored, expected_job_id=request['job_id'], expected_sha256=exported['sha256'])
        restored_journal = journal(restored, request, self.runtime, 'a' * 40)
        self.assertEqual(restored_journal.snapshot()['cache']['entries'], 1)
        with self.assertRaisesRegex(BalagError, 'runtime'):
            journal(restored, request, {'different': 'runtime'}, 'a' * 40)
        with self.assertRaisesRegex(BalagError, 'raw cache advanced'):
            job_transport.adopt_checkpoint(self.job, path, expected_sha256=exported['sha256'], dispatched_receipts={})
        self.assertIsNotNone(token)
        (self.job / 'render-cache' / name).write_bytes(b'corrupt')
        frozen = self.root / 'raw-frozen'
        frozen.mkdir()
        self.assertEqual(job_cache.freeze(self.job, request, frozen, maximum=jobs.MAX_TOTAL), [])
        self.assertEqual((self.job / 'render-cache' / name).read_bytes(), b'corrupt')
        self.assertEqual(load(restored / 'source').identity, request['source_id'])

    def test_completed_render_raw_retention_is_opt_in_verified_and_adoptable(self):
        import shutil
        from balag.job_cache import journal, dispatch_identity
        request = jobs._request(self.job)
        cache = journal(self.job, request, self.runtime, 'a' * 40)
        name = 'a' * 64 + '.wav'
        shutil.copyfile(self.wave, cache.cache_directory / name)
        cache.record({'schema_version': 1, 'phase': 'synthesis', 'state': 'complete'},
                     cache.cache_directory / name)
        self.publish_render()
        default, _ = self.export('default-complete.tar.gz')
        with tarfile.open(default) as packed:
            self.assertNotIn('cache-binding.json', packed.getnames())
        retained = self.root / 'retained.tar.gz'
        receipt = job_transport.export_job(self.job, retained, retain_raw=True)
        with tarfile.open(retained) as packed:
            self.assertIn('render-cache/' + name, packed.getnames())
        target = self.root / 'receiver'
        jobs.create_job(self.source, target)
        job_transport.adopt_checkpoint(target, retained, expected_sha256=receipt['sha256'],
                                       dispatched_receipts={}, dispatched_cache=dispatch_identity(target))
        self.assertEqual(jobs.status(target)['verified_stages'], jobs.status(self.job)['verified_stages'])
        self.assertEqual((target / 'render-cache' / name).read_bytes(), self.wave.read_bytes())
        self.assertEqual(journal(target, request, self.runtime, 'a' * 40).snapshot()['cache']['entries'], 1)

    def test_optional_completed_raw_nodes_yield_to_canonical_member_budget(self):
        import shutil
        from unittest.mock import patch
        from balag.job_cache import journal
        request = jobs._request(self.job)
        cache = journal(self.job, request, self.runtime, 'a' * 40)
        name = 'a' * 64 + '.wav'
        shutil.copyfile(self.wave, cache.cache_directory / name)
        cache.record({'schema_version': 1, 'phase': 'synthesis', 'state': 'complete'},
                     cache.cache_directory / name)
        self.publish_render()
        path = self.root / 'bounded-raw.tar.gz'
        # Seven mandatory files plus bundle.json; optional cache has no room.
        with patch.object(job_transport, 'MAX_MEMBERS', 8):
            job_transport.export_job(self.job, path, retain_raw=True)
        with tarfile.open(path) as packed:
            self.assertNotIn('cache-binding.json', packed.getnames())
            self.assertTrue(any(name.endswith('/mix.wav') for name in packed.getnames()))
