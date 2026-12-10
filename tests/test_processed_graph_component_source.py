"""Closed component captures reuse real transport with typed-null fixtures."""

from copy import deepcopy
import json
import os
import unittest
from unittest.mock import patch

from balag import jobs, processed_graph_component as component
from balag import spatial_processed_session as session
from balag.errors import BalagError
import test_spatial_processed_session_source as session_fixtures


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = session_fixtures.ProcessedSessionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.directory = self.fixture.folder
        self.id = self.fixture.session_id
        self.fixture.work(max_steps=1)
        _, _, self.intent, self.state = session._read(self.directory, self.id)

    def node(self, kind, index):
        return {
            "key": kind + "-" + str(index),
            "kind": kind,
            "item": index,
            "dependencies": session._dependencies(self.intent, kind, index),
        }

    def capture(self, name="inputs"):
        path = self.root / name
        value = component.capture(
            self.directory, self.node("field", 0), path, expected_session_id=self.id
        )
        return path, value

    def test_capture_is_closed_causal_and_externally_anchored(self):
        inputs, value = self.capture()
        self.assertEqual(component.read_task(inputs, expected_id=value["id"]), value)
        _, config, intent, state = session._read(self.directory, self.id)
        self.assertTrue(
            component.matches(value, self.node("field", 0), config, intent, state["packets"])
        )
        changed = deepcopy(value)
        changed["arguments"]["profile"]["output_frames"] = [0, 48000]
        self.assertFalse(
            component.matches(changed, self.node("field", 0), config, intent, state["packets"])
        )
        self.assertEqual(set(value["capsules"]), set(self.node("field", 0)["dependencies"]))
        before = self.fixture.facts()
        with self.assertRaises(BalagError):
            component.capture(
                self.directory,
                self.node("master", 1),
                self.root / "invalid",
                expected_session_id=self.id,
            )
        self.assertEqual(before, self.fixture.facts())
        with self.assertRaises(BalagError):
            component.read_task(inputs, expected_id="9" * 64)

    def test_changed_missing_foreign_or_linked_inputs_refuse(self):
        inputs, value = self.capture()
        capsule = inputs / next(iter(value["capsules"].values()))["file"]
        data = capsule.read_bytes()
        for mode in ("changed", "missing", "extra", "directory", "link"):
            with self.subTest(mode=mode):
                if mode == "changed":
                    capsule.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                if mode == "missing":
                    capsule.unlink()
                if mode == "extra":
                    (inputs / "foreign").write_text("x")
                if mode == "directory":
                    (inputs / "foreign-dir").mkdir()
                if mode == "link":
                    capsule.unlink()
                    capsule.symlink_to(self.root / "absent")
                with self.assertRaises((BalagError, OSError)):
                    component.read_task(inputs, expected_id=value["id"])
                capsule.unlink(missing_ok=True)
                capsule.write_bytes(data)
                (inputs / "foreign").unlink(missing_ok=True)
                if (inputs / "foreign-dir").exists():
                    (inputs / "foreign-dir").rmdir()

    def test_source_import_export_result_is_closed_and_bound_without_fresh_dsp(self):
        item = next(s[2] for s in session._specs(self.intent) if s[1] == "source")
        node = self.node("source", item)
        inputs = self.root / "source-input"
        value = component.capture(self.directory, node, inputs, expected_session_id=self.id)
        output = self.root / "source-result"
        with (
            patch("balag.processed_window_worker._guard"),
            patch.dict(
                os.environ, {"BALAG_SOURCE_COMMIT": "1" * 40, "MODAL_TASK_ID": "ta-owned-control"}
            ),
        ):
            result = component.execute(
                inputs,
                output,
                expected_id=value["id"],
                cache_directory=self.root / "never-used-cache",
            )
        self.assertFalse((self.root / "never-used-cache").exists())
        adopted = component.read_result(
            output,
            expected_task_id=value["id"],
            expected_result_id=result["id"],
            expected_commit="1" * 40,
        )
        self.assertEqual(adopted["artifact_id"], item)
        with self.assertRaises(BalagError):
            component.read_result(
                output,
                expected_task_id="9" * 64,
                expected_result_id=result["id"],
                expected_commit="1" * 40,
            )
        packet = output / "packet.tar.gz"
        data = packet.read_bytes()
        packet.write_bytes(data[:-1])
        with self.assertRaises(BalagError):
            component.read_result(
                output,
                expected_task_id=value["id"],
                expected_result_id=result["id"],
                expected_commit="1" * 40,
            )

    def test_master_predecessor_and_field_capsule_roles_are_required(self):
        inputs, value = self.capture()
        forged = deepcopy(value)
        forged["node"] = {
            "key": "master-1",
            "kind": "master",
            "item": 1,
            "dependencies": ["field-1"],
        }
        forged = jobs._seal({k: v for k, v in forged.items() if k != "id"}, "id")
        (inputs / "task.json").write_text(json.dumps(forged))
        with self.assertRaisesRegex(BalagError, "ordered master"):
            component.read_task(inputs, expected_id=forged["id"])
