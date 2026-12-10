"""Durable stage byte/namespace controls; no local DSP or numerical imports."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs
from balag.errors import BalagError
from balag.project import digest
from balag.render_artifact_cache import Store, Reservations, publication_budget, MAX_CACHE_BYTES


class CacheTests(unittest.TestCase):
    def test_approved_full_render_capacity_stops_at_32_gib_without_audio_allocation(self):
        class Atomic:
            def __init__(self):
                self.rows = {}
            def get(self, key):
                return self.rows.get(key)
            def put(self, key, value, *, skip_if_exists=False):
                if skip_if_exists and key in self.rows:
                    return False
                self.rows[key] = value
                return True
        store = Atomic()
        gib = 1024**3
        self.assertEqual(MAX_CACHE_BYTES, 32*gib)
        from balag.render_journal import MAX_CACHE_BYTES as legacy_pool_limit
        self.assertEqual(legacy_pool_limit, 20*gib)
        budget = Reservations.start(store, 'b'*32, 31*gib)
        budget.reserve(gib)
        with self.assertRaises(BalagError):
            budget.reserve(1)
        with self.assertRaises(BalagError):
            Reservations.start(store, 'c'*32, 32*gib+1)
        self.assertNotIn('render-cache-budget:'+'c'*32+':0', store.rows)

    def test_concurrent_reservations_cannot_exceed_shared_byte_limit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Lock
        class Atomic:
            def __init__(self):
                self.rows, self.lock = {}, Lock()
            def get(self, key):
                with self.lock:
                    return self.rows.get(key)
            def put(self, key, value, *, skip_if_exists=False):
                with self.lock:
                    if skip_if_exists and key in self.rows:
                        return False
                    self.rows[key] = value
                    return True
        store = Atomic()
        scope = 'a'*32
        Reservations.start(store, scope, MAX_CACHE_BYTES-100)
        def reserve(_):
            try:
                Reservations(store, scope).reserve(8)
                return True
            except BalagError:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(reserve, range(32)))
        self.assertEqual(sum(results), 12)
        self.assertEqual(max(v['used'] for k, v in store.rows.items() if not k.endswith('head')), MAX_CACHE_BYTES-4)

    def test_worker_grants_account_exact_writes_without_whole_cache_inventory(self):
        grants = []
        with publication_budget(self.store.root, grants.append), patch.object(Path, 'rglob', side_effect=AssertionError('cache inventory')):
            self.store.publish(self.name, {self.name: self.audio})
        actual = sum(p.stat().st_size for p in self.store.root.rglob('*') if p.is_file())
        self.assertEqual(sum(grants), actual)

    def test_public_cached_worker_refuses_local_dsp_before_cache_creation(self):
        import os
        from balag import processed_cached_worker
        from balag.cli import parser

        source = Path(__file__).resolve().parents[1] / "examples/spatial-processed-output-study"
        job = self.root / "job"
        jobs.create_job(source, job, bars="1-3", stems=True)
        cache = self.root / "never-created"
        with patch.dict(os.environ, {"BALAG_AUDIO_WORKER": "0"}):
            with self.assertRaisesRegex(BalagError, "remote audio worker"):
                processed_cached_worker.execute(job, self.root / "pool", cache)
        self.assertFalse(cache.exists())
        args = parser().parse_args(
            [
                "production",
                "processed-cached-work",
                str(job),
                "--pool",
                "private",
                "--cache",
                "durable",
                "--json",
            ]
        )
        self.assertEqual(args.cache, "durable")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(
            self.root / "durable", {"runtime": {"backend": "owned"}, "frames": 16, "rate": 48000}
        )
        self.name = "a" * 64 + ".wav"
        self.audio = self.root / "input.wav"
        # Store authenticates stage bytes; wave geometry is checked by the Pool.
        self.audio.write_bytes(b"closed stage bytes")

    def test_new_instance_reuses_actual_bytes_and_refuses_same_key_different_content(self):
        self.assertTrue(self.store.publish(self.name, {self.name: self.audio}))
        other = Store(self.root / "durable", deepcopy(self.store.binding))
        destination = self.root / "next"
        destination.mkdir()
        self.assertEqual(other.hydrate(destination, raw_keys={"a" * 64}), [self.name])
        self.assertEqual((destination / self.name).read_bytes(), self.audio.read_bytes())
        self.assertFalse(other.publish(self.name, {self.name: self.audio}))
        self.audio.write_bytes(b"different")
        with self.assertRaisesRegex(BalagError, "different content"):
            other.publish(self.name, {self.name: self.audio})

    def test_runtime_geometry_change_misses_and_unrelated_raw_is_not_copied(self):
        self.store.publish(self.name, {self.name: self.audio})
        destination = self.root / "next"
        destination.mkdir()
        self.assertEqual(self.store.hydrate(destination, raw_keys={"b" * 64}), [])
        for binding in (
            {**self.store.binding, "frames": 32},
            {**self.store.binding, "runtime": {"backend": "changed"}},
        ):
            self.assertIsNone(Store(self.root / "durable", binding).lookup(self.name))

    def test_paired_depth_audio_and_trace_are_one_closed_artifact(self):
        name = "fx8-" + "b" * 64 + ".wav"
        receipt = "fx14-" + "b" * 64 + ".receipt.json"
        trace = "fx14-" + "b" * 64 + ".gain.json"
        meta = self.root / "meta"
        meta.write_text("{}")
        self.store.publish(name, {name: self.audio, receipt: meta, trace: meta})
        destination = self.root / "next"
        destination.mkdir()
        self.assertEqual(set(self.store.hydrate(destination)), {name, receipt, trace})
        folder, _ = self.store.lookup(name)
        (folder / trace).write_text("changed")
        with self.assertRaisesRegex(BalagError, "bytes changed"):
            self.store.lookup(name)

    def test_unknown_missing_symlink_and_corrupt_members_are_refused(self):
        self.store.publish(self.name, {self.name: self.audio})
        folder, _ = self.store.lookup(self.name)
        for mode in ("unknown", "missing", "link", "corrupt"):
            with self.subTest(mode=mode):
                target = folder / self.name
                original = target.read_bytes()
                if mode == "unknown":
                    (folder / "unknown").write_text("x")
                if mode == "missing":
                    target.unlink()
                if mode == "link":
                    target.unlink()
                    target.symlink_to(self.audio)
                if mode == "corrupt":
                    target.write_bytes(b"bad")
                with self.assertRaises((BalagError, OSError)):
                    self.store.lookup(self.name)
                (folder / "unknown").unlink(missing_ok=True)
                target.unlink(missing_ok=True)
                target.write_bytes(original)

    def test_unpublished_objects_do_not_count_as_hits_and_budget_precedes_publication(self):
        (self.store.directory / (digest(self.name) + "-" + "0" * 32)).mkdir()
        self.assertIsNone(self.store.lookup(self.name))
        with patch("balag.render_artifact_cache.MAX_CACHE_BYTES", 1):
            with self.assertRaisesRegex(BalagError, "budget"):
                self.store.publish(self.name, {self.name: self.audio})
        self.assertFalse(list(self.store.directory.glob("*.ready.json")))

    def test_conflicting_closed_duplicate_is_refused_without_replacing_either(self):
        self.store.publish(self.name, {self.name: self.audio})
        folder, value = self.store.lookup(self.name)
        slot = digest(self.name) + "-" + "f" * 32
        duplicate = self.store.directory / slot
        duplicate.mkdir()
        (duplicate / self.name).write_bytes(b"conflicting bytes")
        value["files"][self.name] = jobs._hash_file(duplicate / self.name)
        value = jobs._seal({k: v for k, v in value.items() if k != "id"}, "id")
        (duplicate / "artifact.json").write_text(json.dumps(value))
        ready = jobs._seal(
            {
                "contract": "render-artifact-publication-v1",
                "key": digest(self.name),
                "slot": slot,
                "artifact_id": value["id"],
            },
            "id",
        )
        (self.store.directory / (slot + ".ready.json")).write_text(json.dumps(ready))
        with self.assertRaisesRegex(BalagError, "conflicting"):
            self.store.lookup(self.name)
        self.assertEqual((folder / self.name).read_bytes(), b"closed stage bytes")

    def test_foreign_metadata_and_member_paths_are_refused(self):
        with self.assertRaises(BalagError):
            self.store.publish("../outside.wav", {"../outside.wav": self.audio})
        with self.assertRaises(BalagError):
            self.store.publish(self.name, {self.name: self.audio, "other.json": self.audio})
        self.store.publish(self.name, {self.name: self.audio})
        ready = next(self.store.directory.glob("*.ready.json"))
        value = json.loads(ready.read_text())
        value["slot"] = "../outside"
        ready.write_text(
            json.dumps(jobs._seal({k: v for k, v in value.items() if k != "id"}, "id"))
        )
        destination = self.root / "next"
        destination.mkdir()
        with self.assertRaises(BalagError):
            self.store.hydrate(destination)
