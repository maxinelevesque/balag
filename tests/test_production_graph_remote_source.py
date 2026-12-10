"""Production capture, exact ownership and interrupted return recovery; no DSP."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs, render_ownership as ownership, production_graph_remote as remote
from balag.cli import parser, dispatch
from balag.errors import BalagError
from balag.processed_session_wire import save
from balag.spatial_master_stage import seal


class Store:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def put(self, key, value, *, skip_if_exists):
        assert skip_if_exists
        if key in self.values:
            return False
        self.values[key] = value
        return True


class OwnershipTests(unittest.TestCase):
    def test_existing_window_probe_participates_in_the_same_ownership_chain(self):
        store = Store()
        owner = ownership.claim(store, app_id="ap-" + "a" * 22,
            description="balag-spatial-field", request_id="a" * 64,
            observe=lambda *a, **k: self.fail("First claim needs no old-provider query"))
        self.assertEqual(store.get("render-owner:000000"), owner)
        with self.assertRaisesRegex(BalagError, "live or unknown"):
            self.claim(store, "b", "unknown")

    def claim(self, store, app="a", state="ephemeral"):
        return ownership.claim(store, app_id="ap-" + app * 22,
            description="balag-processed-graph", request_id=app * 64,
            observe=lambda app, **_: {"app_id": app, "state": state, "observed_at": "owned-control"})

    def test_live_unknown_and_foreign_observations_never_release_an_owner(self):
        for state in ("ephemeral", "stopping...", "unknown"):
            store = Store()
            owner = self.claim(store)
            with self.assertRaisesRegex(BalagError, "live or unknown"):
                self.claim(store, "b", state)
            self.assertEqual(store.values, {"render-owner:000000": owner})
        with self.assertRaises(BalagError):
            ownership.claim(store, app_id="ap-" + "b" * 22,
                description="balag-processed-graph", request_id="b" * 64,
                observe=lambda *a, **k: {"app_id": "ap-" + "c" * 22, "state": "stopped"})

    def test_stopped_handover_is_append_only_and_preserves_next_live_owner(self):
        store = Store()
        old = self.claim(store)
        new = self.claim(store, "b", "stopped")
        self.assertEqual(new["epoch"], 1)
        self.assertEqual(store.get("render-owner:000000"), old)
        self.assertEqual(store.get("render-owner:000001"), new)
        self.assertEqual(store.get("render-release:" + old["token"])["owner_id"], old["id"])
        with self.assertRaisesRegex(BalagError, "live or unknown"):
            self.claim(store, "c")
        self.assertEqual(store.get("render-owner:000001"), new)

    def test_atomic_insert_loser_cannot_erase_racing_winner(self):
        winner_store = Store()
        winner = self.claim(winner_store, "b")

        class Race(Store):
            def put(self, key, value, **kwargs):
                if not self.values:
                    self.values[key] = winner
                    return False
                return super().put(key, value, **kwargs)

        store = Race()
        with self.assertRaisesRegex(BalagError, "live or unknown"):
            self.claim(store)
        self.assertEqual(store.values, {"render-owner:000000": winner})

    def test_resealed_foreign_release_refused(self):
        store = Store()
        old = self.claim(store)
        store.values["render-release:" + old["token"]] = seal({
            "contract": ownership.RELEASE, "owner_id": "f" * 64,
            "observation": {"app_id": old["app_id"], "state": "stopped"}})
        with self.assertRaisesRegex(BalagError, "Foreign"):
            self.claim(store, "b", "stopped")

    def test_expired_atomic_history_restores_from_durable_journal_before_claim(self):
        atomic, journal = Store(), Store()
        store = ownership.DurableStore(atomic, journal.get,
            lambda k, v: journal.put(k, v, skip_if_exists=True))
        first = self.claim(store)
        self.claim(store, "b", "stopped")
        saved = dict(journal.values)
        atomic.values.clear()  # Provider entry inactivity expiry, not a stop.
        with self.assertRaisesRegex(BalagError, "live or unknown"):
            self.claim(store, "c")
        # Checkpoints are restored on demand; the scanned owner history is restored now.
        self.assertEqual(atomic.values, {k: v for k, v in saved.items() if not k.startswith("render-checkpoint:")})
        self.assertEqual(journal.values, saved)
        self.assertEqual(atomic.get("render-owner:000000"), first)

    def test_insertion_before_journal_crash_is_repaired_without_stealing_owner(self):
        atomic, journal = Store(), Store()
        first = self.claim(atomic)
        store = ownership.DurableStore(atomic, journal.get,
            lambda k, v: journal.put(k, v, skip_if_exists=True))
        with self.assertRaisesRegex(BalagError, "live or unknown"):
            self.claim(store, "b")
        self.assertEqual(journal.get("render-owner:000000"), first)


class CountingStore(Store):
    """Atomic store with the advisory head hint and a read counter."""
    def __init__(self):
        super().__init__()
        self.reads, self.head_value = [], None

    def get(self, key):
        self.reads.append(key)
        return super().get(key)

    def head(self):
        return self.head_value

    def set_head(self, epoch):
        self.head_value = epoch


class OwnershipCheckpointTests(unittest.TestCase):
    def claim(self, store, app, state="stopped"):
        return ownership.claim(store, app_id="ap-" + app * 22,
            description="balag-processed-graph", request_id=app * 64,
            observe=lambda a, **_: {"app_id": a, "state": state, "observed_at": "owned-control"})

    def chain(self, count):
        store = CountingStore()
        for index in range(count):
            self.claim(store, "0123456789abcdef"[index % 16])
        return store

    def test_checkpoint_starts_the_next_claim_at_the_newest_owner(self):
        store = self.chain(6)
        self.assertEqual(store.head_value, 5)
        checkpoint = store.get("render-checkpoint:000005")
        self.assertEqual(checkpoint["covered_from"], 4)
        store.reads.clear()
        owner = self.claim(store, "e")
        self.assertEqual(owner["epoch"], 6)
        self.assertFalse([k for k in store.reads if k.startswith("render-owner:00000") and k < "render-owner:000005"])
        self.assertEqual(store.get("render-checkpoint:000006")["previous"],
                         store.get("render-checkpoint:000005")["id"])

    def test_missing_hint_or_checkpoint_falls_back_to_the_complete_scan(self):
        for damage in ("hint", "checkpoint", "owner"):
            store = self.chain(4)
            if damage == "hint":
                store.head_value = None
            elif damage == "checkpoint":
                del store.values["render-checkpoint:000003"]
            else:
                del store.values["render-owner:000003"]
            store.reads.clear()
            owner = self.claim(store, "e")
            self.assertIn("render-owner:000000", store.reads, damage)
            # A removed owner record frees that epoch; the scan still verifies all earlier ones.
            self.assertEqual(owner["epoch"], 3 if damage == "owner" else 4)

    def test_live_owner_after_checkpoint_still_blocks(self):
        store = self.chain(3)
        with self.assertRaisesRegex(BalagError, "live or unknown"):
            self.claim(store, "e", "ephemeral")
        self.assertIsNone(store.get("render-owner:000003"))

    def test_foreign_checkpoint_is_refused_not_trusted(self):
        store = self.chain(3)
        bad = dict(store.values["render-checkpoint:000002"])
        bad["owner_id"] = "f" * 64
        store.values["render-checkpoint:000002"] = seal({k: v for k, v in bad.items() if k != "id"})
        with self.assertRaisesRegex(BalagError, "checkpoint"):
            self.claim(store, "e")

    def test_checkpoint_write_failure_never_fails_a_won_claim(self):
        class Failing(CountingStore):
            def put(self, key, value, *, skip_if_exists):
                if key.startswith("render-checkpoint:"):
                    raise OSError("journal unavailable")
                return super().put(key, value, skip_if_exists=skip_if_exists)
        store = Failing()
        self.claim(store, "a")
        owner = self.claim(store, "b")
        self.assertEqual(owner["epoch"], 1)
        self.assertIsNone(store.head_value)

    def test_durable_store_journals_checkpoints_and_keeps_the_hint_advisory(self):
        atomic, journal = Store(), Store()
        atomic.put = lambda key, value, skip_if_exists=False, _p=Store.put, _s=atomic: (
            _s.values.__setitem__(key, value) or True) if not skip_if_exists else _p(_s, key, value, skip_if_exists=True)
        store = ownership.DurableStore(atomic, journal.get, lambda k, v: journal.put(k, v, skip_if_exists=True))
        for app in "abc":
            self.claim(store, app)
        self.assertIn("render-checkpoint:000002", journal.values)
        self.assertNotIn(ownership.HEAD, journal.values)
        self.assertEqual(store.head(), 2)


class RemoteGraphTests(unittest.TestCase):
    def setUp(self):
        from test_spatial_processed_session_source import ProcessedSessionTests

        self.fixture = ProcessedSessionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        from balag import spatial_processed_sequence as sequence, spatial_master as master
        from balag import spatial_processed_session as session

        self.fixture.intent = sequence.plan([self.fixture.job], self.fixture.scene, bars="2-3",
            checkpoint_frames=96000, master_profile=master.immersive_profile())
        self.fixture.intent_path = self.root / "immersive-intent"
        sequence.save(self.fixture.intent, self.fixture.intent_path)
        self.legacy_session = self.fixture.folder
        self.legacy_session_id = self.fixture.session_id
        self.fixture.folder = self.root / "immersive-session"
        status = session.create(self.fixture.intent_path, self.fixture.receiver, self.fixture.folder,
            expected_intent_id=self.fixture.intent["id"])
        self.fixture.session_id = status["session_id"]
        self.handle = self.root / "graph-handle"
        with patch.object(remote.controller, "_committed", return_value="1" * 40), \
                patch.object(remote, "_package", side_effect=self.package):
            self.status = dispatch(parser().parse_args(["production", "graph-create",
                str(self.fixture.folder), "--session-id", self.fixture.session_id,
                "--source-job", str(self.fixture.job), "--output", str(self.handle), "--json"]))
        self.handle_id = self.status["handle_id"]

    def package(self, directory, *args):
        (directory / "engine.tar.gz").write_bytes(b"owned-engine-fixture")
        return jobs._hash_file(directory / "engine.tar.gz")

    def attempt(self):
        value = seal({"contract": remote.ATTEMPT, "index": 1,
                      "handle_id": self.handle_id, "state": "uncertain",
                      "dispatch_started_at": "owned-control", "finished_at": "owned-control"})
        save(self.handle, "attempt-001.json", value)
        save(self.handle, "attempt-001-provider.json", seal({"handle_id": self.handle_id,
            "attempt_index": 1, "app_id": "ap-" + "a" * 22}))
        return value

    def test_frozen_input_restores_without_original_session_and_status_avoids_audio_reads(self):
        from balag import processed_session_transfer as transfer
        import shutil

        root, value = remote._read(self.handle, self.handle_id, verify_input=True)
        shutil.rmtree(self.fixture.folder)
        transfer.restore(root / "input", self.root / "restored", expected_dispatch_id=value["dispatch_id"])
        with patch.object(transfer, "inspect", side_effect=AssertionError("No snapshot hashing in status")), \
                patch.object(remote.controller, "_observe", side_effect=AssertionError("No implicit query")):
            self.assertEqual(remote.inspect(root, expected_id=self.handle_id), self.status)
        with self.assertRaises(BalagError):
            remote.inspect(root, expected_id="0" * 64)

    def test_input_corruption_refused_before_launch(self):
        root, value = remote._read(self.handle, self.handle_id)
        metadata = json.loads((root / "input/dispatch.json").read_text())
        source = next(iter(metadata["source_inputs"].values()))["attachment"]
        with (root / "input" / source).open("ab") as stream:
            stream.write(b"bad")
        with patch.object(remote.controller, "_launch", side_effect=AssertionError("No dispatch")), \
                self.assertRaises(BalagError):
            remote.run(root, expected_id=value["id"])
        events = []
        with self.assertRaises(BalagError):
            remote.transfer.restore(root / "input", self.root / "refused-restore",
                expected_dispatch_id=value["dispatch_id"], progress=events.append)
        self.assertEqual(events, [{"schema_version": 1, "phase": "dispatch-verification", "state": "started"}])

    def test_seed_restore_reports_durable_packet_and_final_verification_separately(self):
        from balag import processed_session_transfer as transfer

        seed = self.fixture.work(max_steps=1)
        count = seed["recorded_packets"]
        value = transfer.prepare(self.fixture.folder, self.root / "seed-input",
            expected_session_id=self.fixture.session_id, handle_id="a" * 64, source_commit="1" * 40)
        events = []
        transfer.restore(self.root / "seed-input", self.root / "seed-restored",
            expected_dispatch_id=value["id"], progress=events.append)
        packets = [e for e in events if e["phase"] == "seed-packet-adoption"]
        self.assertGreater(count, 0)
        self.assertEqual([e["state"] for e in packets], ["started", "complete"] * count)
        self.assertEqual([e["current"] for e in packets],
            [n for index in range(count) for n in (index, index + 1)])
        self.assertTrue(all(e["total"] == count for e in packets))
        last_packet = events.index(packets[-1])
        self.assertEqual(events[last_packet + 1], {"schema_version": 1,
            "phase": "seed-final-verification", "state": "started"})
        self.assertEqual(events[last_packet + 2]["state"], "complete")
        self.assertEqual(events[-1], {"schema_version": 1, "phase": "source-input-check",
            "state": "complete", "current": 1, "total": 1})
        self.assertFalse(any(str(self.root) in str(e) for e in events))

    def test_unsupported_saved_master_profile_refuses_before_capture_or_dispatch(self):
        with patch.object(remote.controller, "_committed", side_effect=AssertionError("No engine capture")), \
                self.assertRaisesRegex(BalagError, "immersive saved masters"):
            remote.create(self.legacy_session, self.root / "unsupported-handle",
                          expected_session_id=self.legacy_session_id, source_jobs=[self.fixture.job])
        self.assertFalse((self.root / "unsupported-handle").exists())

    def test_complete_return_recovers_after_controller_loss_without_observing_or_dispatching(self):
        from scripts.qualification_transport import pack

        self.attempt()
        _, handle = remote._read(self.handle, self.handle_id)
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            output = Path(folder) / "result"
            output.mkdir()
            value = seal({"contract": remote.RESULT, "handle_id": self.handle_id,
                "dispatch_id": handle["dispatch_id"], "source_commit": "1" * 40,
                "session_id": self.fixture.session_id, "intent_id": self.fixture.intent["id"],
                "complete": True, "programme": {"programme_id": "c" * 64}})
            save(output, "attempt.json", value)
            (output / "owned-control.txt").write_text("typed metadata fixture; no audio")
            pack(output, self.handle / "attempt-001-return.tar.gz", "1" * 40)
        with patch.object(remote.controller, "_observe", side_effect=AssertionError("No new provider needed")), \
                patch.object(remote.controller, "_launch", side_effect=AssertionError("Do not redispatch")):
            status = remote.run(self.handle, expected_id=self.handle_id)
        self.assertTrue(status["complete"])
        self.assertEqual(status["attempts"], 1)
        self.assertEqual(status["programme"]["programme_id"], "c" * 64)
        self.assertEqual(remote.run(self.handle, expected_id=self.handle_id), status)
        with (self.handle / "attempt-001-return.tar.gz").open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(BalagError, "changed"):
            remote.inspect(self.handle, expected_id=self.handle_id)

    def test_live_or_unknown_provider_refuses_replacement(self):
        self.attempt()
        for state in ("ephemeral", "unknown"):
            with patch.object(remote.controller, "_observe", return_value={"state": state}), \
                    patch.object(remote.controller, "_launch", side_effect=AssertionError("No replacement")), \
                    self.assertRaisesRegex(BalagError, "live or unknown"):
                remote.run(self.handle, expected_id=self.handle_id)
        self.assertFalse((self.handle / "attempt-002.json").exists())


if __name__ == "__main__":
    unittest.main()
