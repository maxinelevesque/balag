"""Coordinator admission/recovery/capacity, without provider or audio imports."""

from pathlib import Path
import unittest

from balag.errors import BalagError
from balag.project import load
from balag.render_compile import source
from balag.render_call_graph import drive
from balag.render_plan import lower

ROOT = Path(__file__).resolve().parents[1]


class Adapter:
    def __init__(self, calls, recovered=()):
        self.calls = {c.id: c for c in calls}
        self.recovered = set(recovered)
        self.pending = {}
        self.submissions = []
        self.states = []
        self.recovering = []
        self.peak = 0
        self.fail_submit = False

    def recover(self, call, values):
        self.recovering.append(call.id)
        return {name: {"fixture": name} for name in call.nodes} if call.id in self.recovered else None

    def checkpoint(self, value):
        self.states.append(value)

    def prepare(self, batch, values):
        self.prepared = [call.id for call in batch]

    def submit(self, call, values):
        self.submissions.append(call.id)
        if self.fail_submit:
            raise BalagError("unknown provider disposition")
        self.pending[call.id] = {name: {"fixture": name} for name in call.nodes}
        self.peak = max(self.peak, len(self.pending))
        return "provider:" + call.id

    def wait(self, active):
        assert set(active) == set(self.pending)
        name = next(iter(self.pending))
        return name, self.pending.pop(name)

    def admit(self, call, result):
        return result


class CallGraphTests(unittest.TestCase):
    def setUp(self):
        self.compiled = source(load(ROOT / "examples/spatial-processed-output-study"),
                               backend_identity={"fixture": "declared"}, runtime_id="declared")
        self.calls = lower(self.compiled.plan)

    def test_execution_is_dependency_bounded_and_only_admitted_values_advance(self):
        adapter = Adapter(self.calls)
        result = drive(self.compiled, adapter)
        self.assertEqual(set(result["completed"]), {c.id for c in self.calls})
        self.assertEqual(set(result["outputs"]), set(self.compiled.plan.outputs))
        self.assertEqual(adapter.peak, 2)  # Two raw branches, then sidechain/return dependencies.
        self.assertEqual(adapter.states[-1]["outcome"], "complete")

    def test_complete_closed_results_recover_before_submission_and_make_no_new_calls(self):
        adapter = Adapter(self.calls, [c.id for c in self.calls])
        result = drive(self.compiled, adapter)
        self.assertEqual(adapter.submissions, [])
        self.assertEqual(len(result["completed"]), len(self.calls))

    def test_partial_closed_only_recovery_never_submits_missing_work(self):
        adapter = Adapter(self.calls, [self.calls[0].id])
        result = drive(self.compiled, adapter, recover_only=True)
        self.assertEqual(adapter.submissions, [])
        self.assertEqual(result["completed"], [self.calls[0].id])
        self.assertFalse(result["complete"])
        self.assertEqual(adapter.states[-1]["outcome"], "recovered_closed_only")

    def test_uncertain_submission_is_preserved_and_never_retried(self):
        adapter = Adapter(self.calls)
        adapter.fail_submit = True
        with self.assertRaisesRegex(BalagError, "unknown provider"):
            drive(self.compiled, adapter)
        self.assertEqual(len(adapter.submissions), 1)
        self.assertEqual(adapter.states[-1]["outcome"], "uncertain")
        self.assertIn(adapter.submissions[0], adapter.states[-2]["dispatching"])

    def test_low_memory_serializes_calls_without_increasing_the_cpu_or_worker_cap(self):
        adapter = Adapter(self.calls)
        drive(self.compiled, adapter, memory_mib=3072)
        self.assertEqual(adapter.peak, 1)
        with self.assertRaises(BalagError):
            drive(self.compiled, Adapter(self.calls), slots=9)

    def test_mutating_a_bound_plan_cannot_produce_a_successful_completion(self):
        adapter = Adapter(self.calls)
        original = adapter.admit
        def changed(call, result):
            self.compiled.plan.provenance['unexpected_mutation'] = True
            return original(call, result)
        adapter.admit = changed
        with self.assertRaisesRegex(BalagError, 'plan changed'):
            drive(self.compiled, adapter)
        self.assertEqual(adapter.states[-1]['outcome'], 'uncertain')
        self.assertFalse(any(s['outcome'] == 'complete' for s in adapter.states))

    def test_eight_way_dispatch_is_explicitly_bounded_and_recovers_before_new_work(self):
        from types import SimpleNamespace
        from test_render_plan_source import node
        from balag.render_plan import Plan

        compiled = SimpleNamespace(plan=Plan(tuple(node(f"voice/{i}", fuse=False) for i in range(18)), {}))
        calls = lower(compiled.plan)
        adapter = Adapter(calls, [calls[0].id])
        result = drive(compiled, adapter, slots=8, cpu=16, memory_mib=24576)
        self.assertEqual(len(result["completed"]), 18)
        self.assertEqual(adapter.peak, 8)
        self.assertNotIn(calls[0].id, adapter.submissions)


if __name__ == "__main__":
    unittest.main()
