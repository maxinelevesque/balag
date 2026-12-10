"""Raw child admission authenticates full-history bytes before cache publication."""

from copy import deepcopy
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

from balag import jobs, render_raw_tasks as tasks
from balag.errors import BalagError
from balag.render_artifact_cache import Store
from balag.render_journal import _wav_receipt
from balag.spatial_stream_wave import header


class RawTaskTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = jobs._seal(
            {
                "contract": tasks.CONTRACT,
                "source_id": "a" * 64,
                "job_id": "b" * 64,
                "track_id": "lead",
                "raw_key": "c" * 64,
                "sample_rate": 48000,
                "frames": 16,
                "runtime": {"fixture": "actual-runtime-control"},
                "producer_id": tasks.implementation(),
            },
            "id",
        )
        self.output = self.root / "task"
        self.output.mkdir()
        name = self.plan["raw_key"] + ".wav"
        (self.output / name).write_bytes(header(16) + struct.pack("<ff", 0.01, 0.02) * 16)
        fd = os.open(self.output, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fact = _wav_receipt(fd, name, 48000, 16)
        finally:
            os.close(fd)
        self.result = jobs._seal(
            {
                "contract": tasks.RESULT,
                "plan_id": self.plan["id"],
                "runtime": self.plan["runtime"],
                "file": name,
                "audio": fact,
                "started_utc_ns": 100,
                "finished_utc_ns": 200,
                "provider_task_id": "owned-test",
            },
            "id",
        )
        self.write()
        self.store = Store(
            self.root / "durable",
            {"runtime": self.plan["runtime"], "frames": 16, "sample_rate": 48000},
        )

    def write(self):
        (self.output / "result.json").write_text(json.dumps(self.result))

    def test_only_coordinator_admits_closed_child_audio(self):
        self.assertIsNone(self.store.lookup(self.result["file"]))
        value = tasks.admit(self.store, self.plan, self.output, self.result["id"])
        self.assertEqual(value, self.result)
        folder, _ = self.store.lookup(self.result["file"])
        self.assertEqual(
            (folder / self.result["file"]).read_bytes(),
            (self.output / self.result["file"]).read_bytes(),
        )

    def test_foreign_plan_result_runtime_geometry_or_extra_member_refuse(self):
        for mode in ("plan", "result", "runtime", "frames", "extra"):
            with self.subTest(mode=mode):
                plan = deepcopy(self.plan)
                expected = self.result["id"]
                store = self.store
                if mode == "plan":
                    plan["track_id"] = "other"
                    plan = jobs._seal({k: v for k, v in plan.items() if k != "id"}, "id")
                if mode == "result":
                    expected = "9" * 64
                if mode == "runtime":
                    store = Store(
                        self.root / "foreign", {"runtime": {}, "frames": 16, "sample_rate": 48000}
                    )
                if mode == "frames":
                    store = Store(
                        self.root / "foreign",
                        {"runtime": plan["runtime"], "frames": 32, "sample_rate": 48000},
                    )
                if mode == "extra":
                    (self.output / "unregistered").write_text("x")
                with self.assertRaises(BalagError):
                    tasks.admit(store, plan, self.output, expected)
                (self.output / "unregistered").unlink(missing_ok=True)
        self.assertFalse(list(self.store.directory.glob("*.ready.json")))

    def test_changed_truncated_or_linked_audio_never_becomes_a_cache_hit(self):
        audio = self.output / self.result["file"]
        original = audio.read_bytes()
        for mode in ("changed", "truncated", "link"):
            with self.subTest(mode=mode):
                if mode == "changed":
                    audio.write_bytes(original[:-1] + b"x")
                if mode == "truncated":
                    audio.write_bytes(original[:45])
                if mode == "link":
                    saved = self.root / "external"
                    saved.write_bytes(original)
                    audio.unlink()
                    audio.symlink_to(saved)
                with self.assertRaises((BalagError, ValueError, OSError)):
                    tasks.admit(self.store, self.plan, self.output, self.result["id"])
                audio.unlink()
                audio.write_bytes(original)
        self.assertIsNone(self.store.lookup(self.result["file"]))
