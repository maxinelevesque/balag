"""Per-node invalidation and content promotion without numerical/audio imports."""

from copy import deepcopy
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs, render_calls as calls
from balag.errors import BalagError
from balag.project import digest, load
from balag.render_compile import source
from balag.render_compile import runtime_binding
from balag.render_node_cache import Cache
from balag.render_plan import lower
from balag.render_source_ops import Audio
from test_render_calls_source import Backend, ByteOps

ROOT = Path(__file__).resolve().parents[1]


class NodeCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.storage = self.root / "storage"
        self.storage.mkdir()
        self.assets = self.root / "no-source"
        self.assets.mkdir()
        context = patch("balag.render_calls.SourceOps", ByteOps)
        context.start()
        self.addCleanup(context.stop)

    def run_case(self, name, project=None, allowed=None):
        project = project or load(ROOT / "examples/spatial-processed-output-study")
        compiled = source(project, backend_identity=Backend().identity(), runtime_id="byte-control")
        values, records = {}, {}
        for index, call in enumerate(lower(compiled.plan)):
            task_dir = self.storage / (name + "-task-" + str(index))
            output = self.storage / (name + "-result-" + str(index))
            task = calls.capture(compiled, call.id, values, task_dir, cache_policy={"allowed_misses": allowed})
            result = calls.execute(compiled, task_dir, expected_id=task["id"], storage=self.storage,
                output=output, work=self.root / (name + "-work-" + str(index)), backend=Backend(),
                runtime_id="byte-control", asset_root=self.assets)
            kwargs = dict(task_directory=task_dir, expected_task_id=task["id"], expected_result_id=result["id"], storage=self.storage)
            canonical = calls.promote_result(compiled, output, asset_root=self.assets, **kwargs)
            self.assertFalse(list(output.glob("*.wav")))
            # The same closed result remains independently readable after private
            # bytes are replaced by exact canonical content, including a restart.
            self.assertEqual(calls.read_result(compiled, output, **kwargs)["id"], result["id"])
            values.update(canonical)
            records.update(result["cache_records"])
        return compiled, records, values

    def test_cold_warm_fader_and_patch_use_actual_projected_computation_keys(self):
        _, cold, _ = self.run_case("cold")
        self.assertTrue(all(r["status"] == "miss" for r in cold.values()))
        _, warm, _ = self.run_case("warm", allowed=[])
        self.assertTrue(all(r["status"] == "hit" for r in warm.values()))
        p = load(ROOT / "examples/spatial-processed-output-study")
        p.config["buses"][0]["gain_db"] += 3
        _, fader, _ = self.run_case("fader", p, ["contribution/bus/room"])
        self.assertEqual([n for n, r in fader.items() if r["status"] == "miss"], ["contribution/bus/room"])
        p = load(ROOT / "examples/spatial-processed-output-study")
        p.instruments["held"]["nodes"][0]["op"] = "saw"
        _, changed, _ = self.run_case("patch", p)
        self.assertEqual([n for n, r in changed.items() if n.startswith("raw/") and r["status"] == "miss"], ["raw/harmony"])
        self.assertEqual(changed["raw/kick"]["status"], "hit")

    def test_missing_required_cache_entry_refuses_before_a_producer_runs(self):
        with self.assertRaisesRegex(BalagError, "Required compiled node"):
            self.run_case("no-cold-fallback", allowed=[])
        self.assertFalse(list(self.storage.glob("*-result-*/result.json")))

    def test_corrupt_canonical_content_cannot_be_reused_or_silently_regenerated(self):
        _, _, values = self.run_case("cold")
        audio = next(v for v in values.values() if v.get("kind") == "audio")
        path = calls._decode(audio, self.storage, None, {}).path
        data = path.read_bytes()
        path.write_bytes(data[:-1] + b"x")
        with self.assertRaisesRegex(BalagError, "bytes (changed|differ)"):
            self.run_case("corrupt", allowed=[])

    def test_fresh_lookup_hashes_bytes_even_if_a_same_size_edit_restores_mtime(self):
        path = self.root/'owned-data'
        path.write_bytes(b'original canonical data')
        canonical, fact = Cache(self.storage).promote_file(path)
        self.assertEqual(Cache(self.storage).object(fact), canonical)
        info = canonical.stat()
        canonical.write_bytes(b'modified canonical data')
        os.utime(canonical, ns=(info.st_atime_ns, info.st_mtime_ns))
        # Some filesystem adapters retain ctime as well within an invocation.
        # A fresh trust boundary must read content, not inherit a stat-only pass.
        with self.assertRaisesRegex(BalagError, 'bytes changed'):
            Cache(self.storage).object(fact)

    def test_repeated_promotion_reauthenticates_inputs_despite_unchanged_receipts(self):
        compiled, _, values = self.run_case('promotion-seed')
        call = lower(compiled.plan)[2]
        task_dir, output = self.storage/'promotion-task', self.storage/'promotion-output'
        task = calls.capture(compiled, call.id, values, task_dir, cache_policy={'allowed_misses': []})
        result = calls.execute(compiled, task_dir, expected_id=task['id'], storage=self.storage,
            output=output, work=self.root/'promotion-work', backend=Backend(),
            runtime_id='byte-control', asset_root=self.assets)
        kwargs = dict(task_directory=task_dir, expected_task_id=task['id'],
                      expected_result_id=result['id'], storage=self.storage, asset_root=self.assets)
        calls.promote_result(compiled, output, **kwargs)
        audio = next(row for row in task['inputs'].values() if row.get('kind') == 'audio')
        path = calls._decode(audio, self.storage, None, {}).path
        info, data = path.stat(), path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        # No typed values/content facts from the prior admission may survive a
        # fresh invocation, even with the same task, result and passed receipts.
        with self.assertRaisesRegex(BalagError, 'bytes (changed|differ)'):
            calls.promote_result(compiled, output, **kwargs)

    def test_worker_publication_handoff_is_metadata_only_and_consumer_checks_content(self):
        project = load(ROOT/'examples/spatial-processed-output-study')
        compiled = source(project, backend_identity=Backend().identity(), runtime_id='byte-control')
        call = lower(compiled.plan)[0]
        task_dir, output = self.storage/'task', self.storage/'output'
        task = calls.capture(compiled, call.id, {}, task_dir, cache_policy={'allowed_misses': None})
        result = calls.execute(compiled, task_dir, expected_id=task['id'], storage=self.storage,
            output=output, work=self.root/'work', backend=Backend(), runtime_id='byte-control', asset_root=self.assets)
        kwargs = dict(task_directory=task_dir, expected_task_id=task['id'], expected_result_id=result['id'])
        publication = calls.publish_result(compiled, output, storage=self.storage, asset_root=self.assets, **kwargs)
        with patch.object(jobs, '_hash_file', side_effect=AssertionError('coordinator opened content')):
            accepted = calls.read_published(compiled, output, expected_publication_id=publication['id'], **kwargs)
        self.assertEqual(accepted['outputs'], publication['outputs'])
        wrong = deepcopy(publication)
        row = next(v for v in wrong['outputs'].values() if v['kind'] == 'audio')
        row['fact']['sha256'] = '0'*64
        (output.parent/'publication.json').unlink()
        wrong = jobs._seal({k: v for k, v in wrong.items() if k != 'id'}, 'id')
        calls.save(output.parent/'publication.json', wrong)
        with self.assertRaisesRegex(BalagError, 'Foreign worker publication'):
            calls.read_published(compiled, output, expected_publication_id=wrong['id'], **kwargs)
        audio = next(v for v in publication['outputs'].values() if v['kind'] == 'audio')
        path = calls._decode(audio, self.storage, compiled, {}).path
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with self.assertRaisesRegex(BalagError, 'bytes changed'):
            calls._decode(audio, self.storage, compiled, {})

    def test_parallel_identical_workers_publish_one_content_identity_without_conflict(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Lock
        from balag.render_artifact_cache import publication_budget
        project = load(ROOT/'examples/spatial-processed-output-study')
        compiled = source(project, backend_identity=Backend().identity(), runtime_id='byte-control')
        call = lower(compiled.plan)[0]
        grants, lock = [], Lock()
        def reserve(size):
            with lock:
                grants.append(size)
        def worker(index):
            task_dir, output = self.storage/f'worker-{index}'/'input', self.storage/f'worker-{index}'/'output'
            task = calls.capture(compiled, call.id, {}, task_dir, cache_policy={'allowed_misses': None})
            result = calls.execute(compiled, task_dir, expected_id=task['id'], storage=self.storage,
                output=output, work=self.root/f'work-{index}', backend=Backend(), runtime_id='byte-control', asset_root=self.assets)
            with publication_budget(self.storage/'renderer-stages', reserve):
                return calls.publish_result(compiled, output, task_directory=task_dir, expected_task_id=task['id'],
                    expected_result_id=result['id'], storage=self.storage, asset_root=self.assets)
        with ThreadPoolExecutor(max_workers=8) as pool:
            published = list(pool.map(worker, range(8)))
        # Receipt path bindings belong to each invocation; audio references must
        # be identical, including their stable content locator.
        def audio_outputs(row):
            return {k: v for k, v in row['outputs'].items() if v['kind'] == 'audio'}
        expected = audio_outputs(published[0])
        self.assertTrue(all(audio_outputs(row) == expected for row in published))
        cache = Cache(self.storage)
        node = next(n for n in compiled.plan.nodes if n.id.startswith('raw/') and n.id in call.nodes)
        ready = next(cache.index.glob('*.ready.json'))
        from balag.bounded_io import read_json
        key = read_json(ready, 4096)['key']
        self.assertIsNotNone(cache.lookup(node, key))
        actual = sum(p.stat().st_size for p in cache.root.rglob('*') if p.is_file())
        self.assertEqual(sum(grants), actual)

    def test_bounded_snapshot_follows_only_selected_computation_references(self):
        compiled, records, _ = self.run_case('snapshot-source')
        cache = Cache(self.storage)
        unrelated = self.root/'unrelated'
        unrelated.write_bytes(b'not part of the selected render')
        _, fact = cache.promote_file(unrelated)
        nodes = {n.id: n for n in compiled.plan.nodes}
        selected = [(nodes[name], record['key']) for name, record in records.items()]
        target = self.root/'snapshot'
        target.mkdir()
        report = cache.snapshot(target, selected)
        copied = Cache(target)
        self.assertEqual(report['computations'], 11)
        self.assertIsNone(copied.object(fact))
        for node, key in selected:
            self.assertIsNotNone(copied.lookup(node, key))
        self.assertIsNotNone(cache.object(fact))
        too_small = self.root/'too-small'
        too_small.mkdir()
        with self.assertRaisesRegex(BalagError, 'byte budget'):
            cache.snapshot(too_small, selected, max_bytes=1)
        self.assertFalse(list(too_small.iterdir()))

    def test_content_dedup_and_changed_admitted_file_are_bound_before_publication(self):
        cache = Cache(self.storage)
        path = self.root / "bytes"
        path.write_bytes(b"constant immutable content")
        first, fact = cache.promote_file(path)
        other = self.root / "same"
        other.write_bytes(path.read_bytes())
        self.assertEqual(cache.promote_file(other), (first, fact))
        value = Audio(path, "a"*64, deepcopy(fact))
        path.write_bytes(b"changed after admission")
        with self.assertRaisesRegex(BalagError, "changed after admission"):
            cache.canonical(value)
        wrong = "obj-" + "0"*64 + ".wav"
        with self.assertRaisesRegex(BalagError, "name differs"):
            cache.blobs.publish(wrong, {wrong: path})
        expected = jobs._hash_file(other)
        other.write_bytes(b"changed")
        name = "a"*64 + ".wav"
        with self.assertRaisesRegex(BalagError, "admitted content"):
            cache.blobs.publish(name, {name: other}, expected_facts={name: expected})

    def test_effect_diagnostics_and_portable_trace_names_survive_cached_reuse(self):
        class TracedOps(ByteOps):
            def execute(self, node, inputs, gates):
                if node.id == "insert/harmony":
                    key = digest([node.id, inputs["audio"].key])
                    gain = self.work / ("fx14-" + key + ".gain.json")
                    gain.write_text('{"fixture":"actual sidecar byte control"}')
                    (self.work / ("fx14-" + key + ".receipt.json")).write_text('{}')
                    self.traces["track:harmony/fake"] = {"cache_key": key, "trace_artifact": "gain-" + key[:24] + ".json",
                                                        "trace_path": str(gain), "summary": {"fixture": True}}
                return super().execute(node, inputs, gates)

        with patch("balag.render_calls.SourceOps", TracedOps):
            _, cold, _ = self.run_case("traced-cold")
            _, warm, _ = self.run_case("traced-warm", allowed=[])
        self.assertEqual(cold["insert/harmony"]["sidecars"], warm["insert/harmony"]["sidecars"])
        self.assertEqual(len(warm["insert/harmony"]["sidecars"]), 2)
        self.assertTrue(all(name.startswith("fx14-") for name in warm["insert/harmony"]["sidecars"]))

    def test_linked_library_versions_and_gain_policy_are_explicit_cache_dependencies(self):
        p = load(ROOT / "examples/spatial-processed-output-study")
        baseline = runtime_binding(Backend().identity(), "declared-ffmpeg-control")
        changed = deepcopy(baseline)
        changed["libraries"]["numpy"] = "different-declared-runtime"
        a = source(p, backend_identity=Backend().identity(), runtime_id=digest(baseline), runtime=baseline)
        b = source(p, backend_identity=Backend().identity(), runtime_id=digest(changed), runtime=changed)
        n1 = next(n for n in a.plan.nodes if n.id == "raw/harmony")
        n2 = next(n for n in b.plan.nodes if n.id == "raw/harmony")
        voice1 = a.fragments[next(n for n in a.plan.nodes if n.id == "ir/harmony").parameters["fragment_id"]]
        voice2 = b.fragments[next(n for n in b.plan.nodes if n.id == "ir/harmony").parameters["fragment_id"]]
        cache = Cache(self.storage, asset_root=self.assets)
        self.assertEqual(voice1["raw_key"], voice2["raw_key"])
        self.assertNotEqual(cache.key(n1, {"voice": voice1}), cache.key(n2, {"voice": voice2}))
        c = source(p, backend_identity=Backend().identity(), runtime_id=digest(baseline), runtime=baseline, gain_backend="streaming")
        ffmpeg = next(n for n in a.plan.nodes if n.id == "contribution/track/harmony")
        streaming = next(n for n in c.plan.nodes if n.id == "contribution/track/harmony")
        self.assertNotEqual(ffmpeg.parameters["gain_backend"], streaming.parameters["gain_backend"])


if __name__ == "__main__":
    unittest.main()
