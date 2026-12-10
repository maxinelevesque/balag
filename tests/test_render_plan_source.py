"""Dependency, validation, clock, fusion and standard resource scheduling controls."""

from dataclasses import replace
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from balag.errors import BalagError
from balag.project import digest, load
from balag.render_compile import source
from balag.render_plan import (Gate, Input, Node, Plan, Ref, Resources, ValueType,
                               computation_key, from_document, lower, schedule)
from balag.render_source_ops import SourceOps

ROOT = Path(__file__).resolve().parents[1]
PCM = ValueType("pcm", 48000, 2, 0, 48000)


def node(name, deps=(), cost=1, **kwargs):
    return Node(name, "control/v1", "declared-implementation", "declared-runtime",
                {d: Input(Ref(d), PCM) for d in deps}, outputs={"out": PCM}, cost=cost, **kwargs)


class RenderPlanTests(unittest.TestCase):
    def test_sealed_plan_wire_roundtrip_rejects_clock_mutation_and_abi_drift(self):
        original = Plan((node("raw"), node("insert", ["raw"])), {"music": Input(Ref("insert"), PCM)})
        wire = json.loads(json.dumps(original.document()))
        decoded = from_document(wire, expected_id=original.identity)
        self.assertEqual(decoded, original)
        for mode in ("mutated", "unknown-field", "wrong-clock"):
            changed = deepcopy(wire)
            if mode == "mutated":
                changed["nodes"][0]["parameters"]["gain"] = 12
                expected = original.identity
            else:
                if mode == "unknown-field":
                    changed["nodes"][0]["resources"]["unbounded"] = True
                else:
                    changed["nodes"][1]["inputs"]["raw"]["type"]["sample_rate"] = 44100
                changed["id"] = digest({k: v for k, v in changed.items() if k != "id"})
                expected = changed["id"]
            with self.subTest(mode=mode), self.assertRaises(BalagError):
                from_document(changed, expected_id=expected)

    def test_sidechain_waits_for_post_inserts_not_unrelated_tracks(self):
        compiled = source(load(ROOT / "examples/spatial-processed-output-study"),
                          backend_identity={"test": "declared"}, runtime_id="declared")
        by_id = {n.id: n for n in compiled.plan.nodes}
        harmony = by_id["insert/harmony"]
        self.assertEqual(harmony.inputs["detector/kick"].ref, Ref("insert/kick"))
        self.assertIn(Gate(Ref("check/insert/kick"), "stereo-original-history-v1"), harmony.gates)
        sends = by_id["bus-input/room"].inputs
        self.assertEqual(set(sends), {"harmony", "kick"})
        self.assertEqual(by_id["return-fx/room"].inputs["audio"].ref, Ref("bus-input/room"))
        self.assertEqual(set(compiled.plan.outputs), {"track:harmony", "track:kick", "bus:room"})
        self.assertEqual(len(compiled.plan.nodes), sum(len(c.nodes) for c in lower(compiled.plan)))

    def test_fusion_never_adds_a_late_detector_dependency_to_raw_synthesis(self):
        plan = Plan((node("a", cost=4), node("a-check", ["a"]), node("b", cost=8),
                     node("a-fx", ["a-check", "b"])), {})
        calls = lower(plan)
        a = next(c for c in calls if "a" in c.nodes)
        fx = next(c for c in calls if "a-fx" in c.nodes)
        self.assertEqual(a.dependencies, ())
        self.assertNotEqual(a.id, fx.id)
        self.assertEqual(a.nodes, ("a", "a-check"))

    def test_clock_policy_missing_edges_and_mixed_validation_cycles_refuse(self):
        a = node("a")
        wrong = replace(node("b", ["a"]), inputs={"audio": Input(Ref("a"), replace(PCM, start_frame=1))})
        policy = replace(node("b"), gates=(Gate(Ref("a"), "must-be-a-receipt"),))
        for nodes in ((a, a), (a, wrong), (a, policy), (node("a", ["b"]), node("b", ["a"])),
                      (node("a", ["missing"]),)):
            with self.subTest(nodes=nodes), self.assertRaises(BalagError):
                Plan(nodes, {}).ordered()

    def test_ordered_master_state_overlaps_later_field_work(self):
        nodes = (node("source", cost=1), *[node(f"field/{i}", ["source"], cost=4 + 2*i) for i in range(3)],
                 node("master/0", ["field/0"], cost=2),
                 node("master/1", ["field/1", "master/0"], cost=2),
                 node("master/2", ["field/2", "master/1"], cost=2))
        plan = Plan(nodes, {})
        calls = lower(plan, fuse=False)
        result = schedule(calls)
        spans = {c.nodes[0]: next(s for s in result["spans"] if s["call"] == c.id) for c in calls}
        self.assertLess(spans["master/0"]["start"], spans["field/2"]["end"])
        self.assertGreaterEqual(spans["master/1"]["start"], spans["master/0"]["end"])
        for span in result["spans"]:
            concurrent = [s for s in result["spans"] if s["start"] <= span["start"] < s["end"]]
            self.assertLessEqual(len(concurrent), 3)
        self.assertLess(result["cost"], schedule(calls, slots=1)["cost"])

    def test_memory_budget_limits_admission_and_external_calls_are_not_modal(self):
        calls = lower(Plan(tuple(node(str(i)) for i in range(4)), {}), fuse=False)
        result = schedule(calls, memory_mib=3072)
        self.assertEqual(result["cost"], 4)
        for arguments in ({"slots": 9}, {"memory_mib": 100}, {"cpu": 18}, {"memory_mib": 24577}):
            with self.subTest(arguments=arguments), self.assertRaises(BalagError):
                schedule(calls, **arguments)
        external = lower(Plan((node("aws", resources=Resources(provider="external")),), {}))
        with self.assertRaisesRegex(BalagError, "separately authorized"):
            schedule(external)

    def test_eight_worker_frontier_obeys_cpu_memory_and_predecessor_edges(self):
        roots = tuple(node(f"voice/{i}", cost=2) for i in range(16))
        plan = Plan((*roots, node("master/0", [r.id for r in roots], cost=1),
                     node("master/1", ["master/0"], cost=1)), {})
        calls = lower(plan, fuse=False)
        result = schedule(calls, slots=8, cpu=16, memory_mib=24576)
        self.assertEqual(result["cost"], 6)
        self.assertEqual(sum(s["start"] == 0 for s in result["spans"]), 8)
        self.assertEqual(schedule(calls, slots=8, cpu=8, memory_mib=24576)["cost"], 10)
        for row in result["spans"]:
            self.assertLessEqual(sum(s["start"] <= row["start"] < s["end"] for s in result["spans"]), 8)

    def test_changed_validator_does_not_invalidate_actual_dsp_content_key(self):
        a = node("a", ["input"])
        b = replace(a, gates=(Gate(Ref("new-validator"), "new-policy"),))
        values = {"input": "a" * 64}
        self.assertEqual(computation_key(a, values), computation_key(b, values))
        self.assertNotEqual(computation_key(a, values), computation_key(a, {"input": "b" * 64}))
        with self.assertRaises(BalagError):
            computation_key(a, {})

    def test_bare_passed_flag_cannot_satisfy_a_compiled_input_gate(self):
        compiled = source(load(ROOT / "examples/spatial-processed-output-study"),
                          backend_identity={"test": "declared"}, runtime_id="declared")
        by_id = {n.id: n for n in compiled.plan.nodes}
        raw = by_id["raw/kick"]
        ir = by_id["ir/kick"]
        with tempfile.TemporaryDirectory() as folder:
            ops = SourceOps(compiled, asset_root=folder, work=Path(folder) / "work",
                            backend=None, runtime_id="declared")
            voice = ops.execute(ir, {}, {})
            gate = raw.gates[0]
            with self.assertRaisesRegex(BalagError, "foreign validation"):
                ops.execute(raw, {"voice": voice}, {(gate.ref.node, gate.ref.port): {
                    "policy": gate.policy, "outcome": "passed"}})


if __name__ == "__main__":
    unittest.main()
