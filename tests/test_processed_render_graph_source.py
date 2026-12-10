"""Dependency, capacity and interrupted-admission controls; no audio execution."""

from copy import deepcopy
from pathlib import Path
import unittest

from balag import jobs, processed_render_graph as graph
from balag.errors import BalagError
from balag.project import digest


class GraphTests(unittest.TestCase):
    def test_closed_remote_results_are_recovered_before_any_submission(self):
        from unittest.mock import patch
        from test_spatial_processed_session_source import ProcessedSessionTests
        from balag import spatial_processed_session as session

        fixture = ProcessedSessionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.assertTrue(fixture.work()["complete"])
        _, _, intent, finished = session._read(fixture.folder, fixture.session_id)
        restored = fixture.root / "restored-coordinator"
        session.create(
            fixture.intent_path, fixture.receiver, restored, expected_intent_id=intent["id"]
        )
        testcase = self

        class Adapter:
            def recover(self, *, root, config, intent):
                for key, kind, item in session._specs(intent):
                    row = finished["packets"][key]["capsule"]
                    yield (
                        key,
                        {
                            "archive": fixture.folder / "packets" / (key + ".tar.gz"),
                            "artifact_id": row["artifact_id"],
                            "sha256": row["sha256"],
                        },
                    )

            def submit(self, *args, **kwargs):
                testcase.fail("Completed remote data was resubmitted")

            def wait(self, *args):
                testcase.fail("Recovered graph should have no active workers")

        with patch("balag.processed_window_worker._guard"), patch.object(session, "_admit"):
            result = graph.work(
                restored,
                expected_session_id=fixture.session_id,
                source_jobs=[fixture.job],
                adapter=Adapter(),
            )
        self.assertTrue(result["complete"])
        self.assertEqual(result["scheduler"]["completed"], len(session._specs(intent)))

    def test_existing_component_capsules_are_admitted_by_one_graph_coordinator(self):
        from unittest.mock import patch
        from test_spatial_processed_session_source import ProcessedSessionTests
        from balag import spatial_processed_session as session

        fixture = ProcessedSessionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        calls = []

        class Adapter:
            def submit(self, node, *, root, config, intent, dependencies):
                self.root, self.config, self.intent = root, config, intent
                calls.append(node["key"])
                # Existing typed-null component producers; no audio execution.
                fixture.render(
                    root, config, intent, node["kind"], node["item"], fixture.root / "pool"
                )
                return "owned-" + node["key"]

            def wait(self, active):
                key = next(iter(active))
                kind, item = next(
                    (kind, item) for name, kind, item in session._specs(self.intent) if name == key
                )
                packet = fixture.root / ("child-" + key + ".tar.gz")
                pack, _, identity, _ = session._transport(kind)
                row = pack(session._path(self.root, kind, item), packet)
                return key, {
                    "archive": packet,
                    "artifact_id": row[identity],
                    "sha256": row["sha256"],
                }

        with patch("balag.processed_window_worker._guard"), patch.object(session, "_admit"):
            result = graph.work(
                fixture.folder,
                expected_session_id=fixture.session_id,
                source_jobs=[fixture.job],
                adapter=Adapter(),
            )
        self.assertTrue(result["complete"])
        self.assertEqual(result["execution"], "complete_graph")
        self.assertEqual(len(calls), len(set(calls)))
        before = list(calls)
        # Closed complete graph needs neither an adapter nor remote DSP access.
        result = graph.work(fixture.folder, expected_session_id=fixture.session_id, adapter=None)
        self.assertEqual(result["execution"], "not_started_complete_graph")
        self.assertEqual(calls, before)

    def setUp(self):
        source = "a" * 64
        self.source = "source-" + source
        nodes = [{"key": self.source, "kind": "source", "item": source, "dependencies": []}]
        for i in range(3):
            nodes.extend(
                (
                    {
                        "key": "field-" + str(i),
                        "kind": "field",
                        "item": i,
                        "dependencies": [self.source],
                    },
                    {
                        "key": "master-" + str(i),
                        "kind": "master",
                        "item": i,
                        "dependencies": ["field-" + str(i)]
                        + (["master-" + str(i - 1)] if i else []),
                    },
                )
            )
        self.plan = jobs._seal(
            {
                "contract": graph.CONTRACT,
                "session_id": "b" * 64,
                "intent_id": "c" * 64,
                "executor_id": digest(Path(graph.__file__).read_text()),
                "nodes": nodes,
            },
            "id",
        )

    def test_field_frontier_is_parallel_and_master_predecessor_is_strict(self):
        self.assertEqual([n["key"] for n in graph.ready(self.plan)], [self.source])
        self.assertEqual(
            [n["key"] for n in graph.ready(self.plan, [self.source])],
            ["field-0", "field-1", "field-2"],
        )
        self.assertEqual(
            [
                n["key"]
                for n in graph.ready(self.plan, [self.source, "field-0"], ["field-1", "field-2"])
            ],
            ["master-0"],
        )
        self.assertEqual(
            graph.ready(self.plan, [self.source, "field-0", "field-1"], ["master-0"]),
            [self.plan["nodes"][5]],
        )
        with self.assertRaises(BalagError):
            graph.ready(self.plan, [self.source, "field-1", "master-1"])
        with self.assertRaises(BalagError):
            graph.ready(self.plan, [self.source], ["master-1"])

    def test_drive_observes_capacity_commits_before_progress_and_resumes_without_replay(self):
        snapshots = []
        submitted = []
        committed = []
        peak = 0

        def submit(node):
            submitted.append(node["key"])
            return "owned-" + node["key"]

        def wait(active):
            nonlocal peak
            peak = max(peak, len(active))
            # Deliberately finish later fields first to stress master ordering.
            key = sorted(active, reverse=True)[0]
            return key, {"stage": key}

        def commit(node, value):
            self.assertEqual(node["key"], value["stage"])
            self.assertTrue(set(node["dependencies"]) <= set(committed))
            committed.append(node["key"])

        def checkpoint(state):
            self.assertTrue(set(state["completed"]) <= set(committed))
            snapshots.append(deepcopy(state))

        result = graph.drive(
            self.plan, submit=submit, wait=wait, commit=commit, checkpoint=checkpoint
        )
        self.assertEqual(result["outcome"], "complete")
        self.assertEqual(peak, 3)
        self.assertLess(committed.index("master-0"), committed.index("master-1"))
        self.assertLess(committed.index("master-1"), committed.index("master-2"))
        self.assertEqual(len(submitted), len(set(submitted)))
        submitted.clear()
        result = graph.drive(
            self.plan,
            completed=committed,
            submit=submit,
            wait=wait,
            commit=commit,
            checkpoint=checkpoint,
        )
        self.assertEqual(result["outcome"], "complete")
        self.assertEqual(submitted, [])

    def test_failed_submission_or_admission_retains_uncertain_stage_and_never_retries(self):
        for mode in ("submit", "commit"):
            snapshots = []
            calls = []

            def submit(node):
                calls.append(node["key"])
                if mode == "submit":
                    raise RuntimeError("owned submission failure")
                return "owned-call"

            def commit(node, value):
                raise RuntimeError("owned admission failure")

            with self.assertRaises(RuntimeError):
                graph.drive(
                    self.plan,
                    submit=submit,
                    wait=lambda active: (next(iter(active)), {}),
                    commit=commit,
                    checkpoint=lambda state: snapshots.append(deepcopy(state)),
                )
            self.assertEqual(calls, [self.source])
            self.assertEqual(snapshots[-1]["completed"], [])
            self.assertEqual(snapshots[-1]["outcome"], "uncertain")
            if mode == "submit":
                self.assertEqual(snapshots[-1]["dispatching"], self.source)
            else:
                self.assertEqual(snapshots[-1]["active"], {self.source: "owned-call"})

    def test_unknown_results_foreign_plans_bad_progress_and_excess_workers_refuse(self):
        for slots in (0, 4, True):
            with self.assertRaises(BalagError):
                graph.ready(self.plan, slots=slots)
        for completed, active in (
            (["unknown"], []),
            ([self.source], [self.source]),
            ([], ["field-0"]),
        ):
            with self.assertRaises(BalagError):
                graph.ready(self.plan, completed, active)
        value = deepcopy(self.plan)
        value["nodes"][4]["dependencies"] = ["field-1"]
        value = jobs._seal({k: v for k, v in value.items() if k != "id"}, "id")
        with self.assertRaisesRegex(BalagError, "predecessor"):
            graph.ready(value)
        snapshots = []
        with self.assertRaisesRegex(BalagError, "unknown"):
            graph.drive(
                self.plan,
                submit=lambda node: "owned",
                wait=lambda active: ("field-2", {}),
                commit=lambda node, value: self.fail("unknown result admitted"),
                checkpoint=lambda state: snapshots.append(deepcopy(state)),
            )
        self.assertEqual(snapshots[-1]["completed"], [])
