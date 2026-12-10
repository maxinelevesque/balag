"""Closed call transport and recovery controls, with no audio/numerical backend."""

from copy import deepcopy
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

from balag import render_calls as calls
from balag.errors import BalagError
from balag.project import load
from balag.render_compile import source
from balag.render_plan import lower
from balag.render_source_ops import SourceOps, Weighted
from balag.spatial_stream_wave import header

ROOT = Path(__file__).resolve().parents[1]


class Backend:
    def identity(self):
        return {"fixture": "no-DSP-byte-control"}

    def render_track(self, view, track, output):
        frames = round(view.duration_seconds * view.config["sample_rate"])
        output.write_bytes(header(frames) + struct.pack("<ff", 0.01, 0.02) * frames)


class ByteOps(SourceOps):
    def execute(self, node, inputs, gates):
        if node.operation in ("effects/v1", "contribution/v1"):
            return inputs["audio"]
        if node.operation == "sum-senders/v1":
            return next(iter(inputs.values())).audio
        if node.operation == "send/v1":
            return Weighted(inputs["audio"], node.parameters["send"]["gain"])
        return super().execute(node, inputs, gates)


class CompiledCallTests(unittest.TestCase):
    def test_interrupted_metadata_publication_never_exposes_a_closed_result(self):
        target = self.root/'result.json'
        value = {'owned': 'complete metadata'}
        with patch('balag.render_artifact_cache.os.rename', side_effect=OSError('interrupted publication')):
            with self.assertRaisesRegex(OSError, 'interrupted publication'):
                calls.save(target, value)
        self.assertFalse(target.exists())
        partial = target.with_name('.result.json.partial')
        self.assertTrue(partial.exists())
        retained = partial.read_bytes()
        with self.assertRaises(BalagError):
            calls._sealed(target)
        with self.assertRaises(FileExistsError):
            calls.save(target, {'replacement': True})
        self.assertEqual(partial.read_bytes(), retained)
        # A distinct physical attempt can close normally without erasing the
        # interrupted attempt's evidence or exposing its partial marker.
        fresh = self.root/'fresh.json'
        calls.save(fresh, value)
        self.assertEqual(fresh.read_bytes(), retained)

    def test_closed_metadata_cannot_be_overwritten_or_redirected(self):
        target = self.root/'closed.json'
        calls.save(target, {'original': True})
        original = target.read_bytes()
        with self.assertRaises(FileExistsError):
            calls.save(target, {'replacement': True})
        self.assertEqual(target.read_bytes(), original)
        link = self.root/'link.json'
        link.symlink_to(target)
        with self.assertRaises(FileExistsError):
            calls.save(link, {'replacement': True})
        self.assertEqual(target.read_bytes(), original)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.storage = self.root / "storage"
        self.storage.mkdir()
        project = load(ROOT / "examples/spatial-processed-output-study")
        self.compiled = source(project, backend_identity=Backend().identity(), runtime_id="byte-control")
        calls.write_compiled(self.compiled, self.storage / "compiled")
        self.compiled = calls.read_compiled(self.storage / "compiled", expected_id=self.compiled.plan.identity)
        self.order = lower(self.compiled.plan)
        self.values = {}
        self.assets = self.root / "no-source"
        self.assets.mkdir()
        self.context = patch("balag.render_calls.SourceOps", ByteOps)
        self.context.start()
        self.addCleanup(self.context.stop)

    def execute(self, call, index):
        task_dir = self.storage / ("task-" + str(index))
        task = calls.capture(self.compiled, call.id, self.values, task_dir)
        output = self.storage / ("result-" + str(index))
        result = calls.execute(self.compiled, task_dir, expected_id=task["id"], storage=self.storage,
                               output=output, work=self.root / ("work-" + str(index)), backend=Backend(),
                               runtime_id="byte-control", asset_root=self.assets)
        return task, result, task_dir, output

    def admit(self, task, result, task_dir, output):
        value = calls.read_result(self.compiled, output, task_directory=task_dir,
            expected_task_id=task["id"], expected_result_id=result["id"], storage=self.storage)
        self.values.update(value["outputs"])

    def test_calls_reuse_shared_references_and_revalidate_receipts_after_root_relocation(self):
        events = []
        for index, call in enumerate(self.order):
            task, result, task_dir, output = self.execute(call, index)
            events.extend(result["events"])
            self.admit(task, result, task_dir, output)
            if index == 1:
                before = self.storage
                self.storage = self.root / "relocated"
                shutil.copytree(before, self.storage)
                shutil.rmtree(before)
                self.compiled = calls.read_compiled(self.storage / "compiled", expected_id=self.compiled.plan.identity)
        self.assertEqual(len(self.values), len(self.compiled.plan.nodes))
        self.assertTrue(any(e["event"] == "materialization-revalidated" for e in events))
        # Only the two independent raw calls create PCM; downstream no-op probes
        # retain locators into those calls instead of copying the inherited bytes.
        self.assertEqual(len(list(self.storage.glob("result-*/*.wav"))), 2)

    def test_changed_audio_extra_members_and_wrong_expected_result_refuse(self):
        task, result, task_dir, output = self.execute(self.order[0], 0)
        audio = next(output.glob("*.wav"))
        original = audio.read_bytes()
        audio.write_bytes(original[:-1] + b"x")
        with self.assertRaisesRegex(BalagError, "bytes differ"):
            self.admit(task, result, task_dir, output)
        audio.write_bytes(original)
        (output / "extra").write_text("unregistered")
        with self.assertRaisesRegex(BalagError, "Unregistered"):
            self.admit(task, result, task_dir, output)
        (output / "extra").unlink()
        with self.assertRaises(BalagError):
            calls.read_result(self.compiled, output, task_directory=task_dir, expected_task_id=task["id"],
                              expected_result_id="0" * 64, storage=self.storage)

    def test_a_persisted_passed_receipt_cannot_authorize_changed_content(self):
        for index, call in enumerate(self.order[:2]):
            self.admit(*self.execute(call, index))
        changed = deepcopy(self.values)
        for row in changed.values():
            if row["kind"] == "receipt" and "content" in row["value"] and isinstance(row["value"]["content"], dict):
                row["value"]["content"]["sha256"] = "0" * 64
        task_dir = self.storage / "changed-task"
        task = calls.capture(self.compiled, self.order[2].id, changed, task_dir)
        with self.assertRaisesRegex(BalagError, "freshly checked content"):
            calls.execute(self.compiled, task_dir, expected_id=task["id"], storage=self.storage,
                          output=self.storage / "changed-result", work=self.root / "changed-work",
                          backend=Backend(), runtime_id="byte-control", asset_root=self.assets)
        self.assertFalse((self.storage / "changed-result/result.json").exists())

    def test_symlink_and_escape_locators_never_read_foreign_files(self):
        for name in ("../outside.wav", "/tmp/outside.wav", "x//a", "./a"):
            with self.subTest(name=name), self.assertRaises(BalagError):
                calls._path(self.storage, name)
        (self.storage / "link").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(BalagError):
            calls._path(self.storage, "link/outside.wav")

    def test_rpc_documents_match_file_contract_without_artifact_reads(self):
        task, result, task_dir, output = self.execute(self.order[0], 0)
        self.assertEqual(calls.task_document(self.compiled, self.order[0].id, {}), task)
        publication = calls.publish_result(self.compiled, output, task_directory=task_dir,
            expected_task_id=task['id'], expected_result_id=result['id'], storage=self.storage, asset_root=self.assets)
        kwargs = dict(expected_task_id=task['id'], expected_result_id=result['id'], expected_publication_id=publication['id'])
        with patch.object(calls, 'read_json', side_effect=AssertionError('RPC file read')), patch(
                'balag.jobs._hash_file', side_effect=AssertionError('RPC audio read')):
            checked = calls.check_published_documents(self.compiled, task, result, publication, **kwargs)
        self.assertEqual(checked, publication)
        tampered = deepcopy(publication)
        tampered['outputs'] = {}
        from balag import jobs
        tampered = jobs._seal({k: v for k, v in tampered.items() if k != 'id'}, 'id')
        with self.assertRaisesRegex(BalagError, 'Foreign worker publication'):
            calls.check_published_documents(self.compiled, task, result, tampered,
                **{**kwargs, 'expected_publication_id': tampered['id']})

    def test_dispatch_wave_binds_the_task_slot_and_shared_byte_budget(self):
        from balag import jobs
        task = calls.task_document(self.compiled, self.order[0].id, {})
        wave = jobs._seal({'contract': 'compiled-dispatch-wave-v1', 'attempt': 'a'*32,
            'execution': 'b'*32, 'request_id': 'c'*64,
            'tasks': {self.order[0].id: {'slot': 'd'*32, 'task': task}}}, 'id')
        args = dict(expected_id=wave['id'], execution='b'*32, request_id='c'*64,
                    call_id=self.order[0].id, slot='d'*32, attempt='a'*32)
        self.assertEqual(calls.check_dispatch_wave(wave, task, **args), wave)
        for changed in ({'slot': 'e'*32}, {'attempt': 'e'*32}, {'request_id': 'e'*64}):
            with self.assertRaisesRegex(BalagError, 'dispatch wave'):
                calls.check_dispatch_wave(wave, task, **{**args, **changed})


if __name__ == "__main__":
    unittest.main()
