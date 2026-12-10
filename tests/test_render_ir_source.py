"""Compiled voice schedules preserve keys/ownership without source parsing or DSP."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from balag import render_ir as ir
from balag.errors import BalagError
from balag.project import digest, load
from balag.render import raw_track_keys

ROOT = Path(__file__).resolve().parents[1]
BACKEND = {"backend": "declared-no-audio-control"}


class CompiledTrackTests(unittest.TestCase):
    def roundtrip(self, project):
        expected = raw_track_keys(project, [t["id"] for t in project.tracks], BACKEND)
        fragments = ir.compile_tracks(project, BACKEND)
        for name, fragment in fragments.items():
            wire = json.loads(json.dumps(fragment))
            with patch("balag.project.load", side_effect=AssertionError("source reload")), patch(
                "balag.performance15.compile_performance", side_effect=AssertionError("recompile")
            ), patch("balag.source21.connect", side_effect=AssertionError("reallocate")), patch(
                "balag.source22.connect", side_effect=AssertionError("re-keybed")
            ):
                view = ir.materialize(wire, expected_id=fragment["id"], asset_root=project.root)
                self.assertEqual(raw_track_keys(view, [name], BACKEND), {name: expected[name]})
            self.assertEqual(view.identity, project.identity)
            self.assertEqual(view.events(), [e for e in project.events() if e.track == name])
            if project.config["schema_version"] >= 15:
                self.assertEqual(view.performed()[name], project.performed()[name])
        return fragments

    def test_legacy_exact_performed_tempo_and_operator_schedules(self):
        for example in ("techno", "spatial-processed-output-study", "performance-source15",
                        "operator-controls-study"):
            with self.subTest(example=example):
                self.roundtrip(load(ROOT / "examples" / example))

    def test_connected_mono_poly_and_mechanical_state_survive_wire(self):
        from test_source21_source import Source21Tests
        from test_source22_source import source

        helper = Source21Tests()
        helper.setUp()
        try:
            for policy in (helper.data["tracks"][0]["voicing"],
                           {"mode": "poly", "max_voices": 2, "steal": "released-first-oldest",
                            "release_limit_seconds": 0.4}):
                helper.data["tracks"][0]["voicing"] = policy
                helper.write()
                self.roundtrip(load(helper.root))
        finally:
            helper.doCleanups()
        with source() as (root, _):
            self.roundtrip(load(root))

    def test_worker_uses_materialized_data_after_authored_source_is_gone(self):
        project = load(ROOT / "examples/performance-source15")
        fragment = ir.compile_tracks(project, BACKEND)["lead"]
        seen = []

        class Backend:
            def identity(self):
                return BACKEND

            def render_performed_track(self, view, track, performance, output):
                seen.append((view.identity, track, performance.execution_identity, output))

        with tempfile.TemporaryDirectory() as directory, patch(
            "balag.project.load", side_effect=AssertionError("source parser")), patch(
            "balag.performance15.compile_performance", side_effect=AssertionError("performance compiler")
        ):
            ir.render_track(fragment, expected_id=fragment["id"], asset_root=directory,
                            output=Path(directory) / "raw.wav", backend=Backend())
        self.assertEqual(seen[0][:3], (project.identity, "lead",
                                      project.performed()["lead"].execution_identity))

    def test_changed_wire_wrong_expected_id_and_unregistered_types_refuse(self):
        project = load(ROOT / "examples/performance-source15")
        original = ir.compile_tracks(project, BACKEND)["lead"]
        for mode in ("mutated", "expected", "unknown-type", "zero-denominator", "field-drift"):
            value = deepcopy(original)
            expected = original["id"]
            if mode == "mutated":
                value["raw_key"] = "0" * 64
            elif mode == "expected":
                expected = "0" * 64
            else:
                plan = value["values"]["value"]["performance"]
                if mode == "unknown-type":
                    plan["type"] = "arbitrary.module.Class"
                elif mode == "field-drift":
                    plan["value"]["extra"] = "silent ABI change"
                else:
                    note = plan["value"]["notes"]["value"][0]
                    note["value"]["at"]["value"][1] = 0
                value["id"] = digest({k: v for k, v in value.items() if k != "id"})
                expected = value["id"]
            with self.subTest(mode=mode), self.assertRaises(BalagError):
                ir.materialize(value, expected_id=expected, asset_root=project.root)

    def test_project_and_fragment_mutation_do_not_alias_other_inputs(self):
        project = load(ROOT / "examples/performance-source15")
        fragments = ir.compile_tracks(project, BACKEND)
        before = deepcopy(fragments)
        project.config["tempo"] = 180
        self.assertEqual(fragments, before)
        a = ir.materialize(fragments["lead"], expected_id=fragments["lead"]["id"], asset_root=".")
        a.config["tempo"] = 180
        b = ir.materialize(fragments["lead"], expected_id=fragments["lead"]["id"], asset_root=".")
        self.assertNotEqual(a.config["tempo"], b.config["tempo"])


if __name__ == "__main__":
    unittest.main()
