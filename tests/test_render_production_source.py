"""Compiled spatial dependencies, checkpoint transport and cache admission; no DSP."""

from copy import deepcopy
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from balag import render_calls as calls, spatial_master as core
from balag.errors import BalagError
from balag.project import digest, load
from balag.render_compile import source
from balag.render_plan import lower, schedule
from balag.render_production_compile import production
from balag.render_production_ops import MasterBlock, ProductionOps, check_master_cause, inspect_master
from balag.render_source_ops import Audio
from balag.spatial_field_wave import header
from balag.spatial_master_stage import speaker_header
from test_render_calls_source import Backend, ByteOps

ROOT = Path(__file__).resolve().parents[1]


class ByteProductionOps(ProductionOps):
    """Deliberately synthetic byte/control outcomes, never numerical qualification."""
    def field(self, node, inputs):
        a, b = node.parameters["profile"]["output_frames"]
        key = digest({"parameters": node.parameters, "inputs": {n: v.key for n, v in inputs.items()}})
        path = self.work / (key + ".wav")
        path.write_bytes(header(b - a, 4, channel_mask=0) + struct.pack("<ffff", .01, .02, .03, .04) * (b - a))
        return Audio(path, key)

    def master(self, node, inputs):
        p = node.parameters
        a, b = p["output_original_frames"]
        incoming = (inputs["predecessor"].state_out if a else core.initial_state(p["profile"], p["binding"]))
        self.assert_clock(incoming, a)
        outgoing = deepcopy(incoming)
        outgoing.update(next_original_frame=b, history_original_frames=[0, b])
        outgoing["statistics"]["frames"] = b
        outgoing["id"] = digest({k: v for k, v in outgoing.items() if k != "id"})
        key = digest({"parameters": p, "input": inputs["field"].key, "state_in": incoming["id"]})
        path = self.work / (key + ".wav")
        path.write_bytes(speaker_header(b - a, p["profile"]) + b"\0" * (b - a) * len(core.channels(p["profile"])) * 4)
        return MasterBlock(Audio(path, key), incoming, outgoing, p["chain_id"])

    @staticmethod
    def assert_clock(state, first):
        if state["next_original_frame"] != first:
            raise BalagError("Wrong synthetic predecessor clock.")


class ProductionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.storage = self.root / "storage"
        self.storage.mkdir()
        self.assets = self.root / "empty-assets"
        self.assets.mkdir()
        self.project = load(ROOT / "examples/spatial-processed-output-study")
        self.source = source(self.project, backend_identity=Backend().identity(), runtime_id="byte-control")
        self.scene = json.loads((ROOT / "experiments/spatial-processed-routing-v1/scene.json").read_text())
        self.scene["schema_version"] = 8
        for name, value in (("balag.render_production_ops.SourceOps", ByteOps),
                            ("balag.render_production_ops.ProductionOps", ByteProductionOps)):
            context = patch(name, value)
            context.start()
            self.addCleanup(context.stop)

    def compile(self, scene=None):
        return production(self.source, self.scene if scene is None else scene,
                          master_profile=core.immersive_profile(), checkpoint_frames=512, until_frame=1536)

    def run_case(self, name, compiled, allowed=None):
        values, outcomes = {}, {}
        for index, call in enumerate(lower(compiled.plan)):
            task_dir = self.storage / (name + "-task-" + str(index))
            output = self.storage / (name + "-output-" + str(index))
            task = calls.capture(compiled, call.id, values, task_dir, cache_policy={"allowed_misses": allowed})
            result = calls.execute(compiled, task_dir, expected_id=task["id"], storage=self.storage,
                output=output, work=self.root / (name + "-work-" + str(index)), backend=Backend(),
                runtime_id=compiled.plan.nodes[0].runtime, asset_root=self.assets)
            kwargs = {"task_directory": task_dir, "expected_task_id": task["id"],
                      "expected_result_id": result["id"], "storage": self.storage}
            values.update(calls.promote_result(compiled, output, asset_root=self.assets, **kwargs))
            self.assertEqual(calls.read_result(compiled, output, **kwargs)["id"], result["id"])
            self.assertFalse(list(output.glob("*.wav")))
            outcomes.update(result["cache_records"])
        return values, outcomes

    def test_fields_are_independent_while_master_state_is_an_explicit_ordered_edge(self):
        compiled = self.compile()
        nodes = {n.id: n for n in compiled.plan.nodes}
        self.assertEqual(set(nodes["field/0"].inputs), set(nodes["field/1"].inputs))
        self.assertNotIn("predecessor", nodes["master/0"].inputs)
        self.assertEqual(nodes["master/1"].inputs["predecessor"].ref.node, "master/0")
        self.assertEqual(nodes["master/2"].inputs["predecessor"].ref.node, "master/1")
        spans = schedule(lower(compiled.plan))["spans"]
        owner = {node: call.id for call in lower(compiled.plan) for node in call.nodes}
        times = {row["call"]: row for row in spans}
        self.assertEqual(len({times[owner["field/" + str(i)]]["start"] for i in range(3)}), 1)
        self.assertGreaterEqual(times[owner["master/1"]]["start"], times[owner["master/0"]]["end"])
        self.assertEqual([n for n in compiled.plan.nodes if n.id in {r.id for r in self.source.plan.nodes}],
                         list(self.source.plan.nodes))

    def test_spatial_matrix_freezes_real_isolated_inputs_and_only_targeted_edits(self):
        from scripts.window_pool_probe import compiled_cache_matrix_source
        from balag.render import raw_track_keys

        original = ROOT/'examples/spatial-processed-output-study'
        cases = {name: compiled_cache_matrix_source(original, self.root/name, name, 1234567)
                 for name in ('cold', 'warm', 'fader', 'scene', 'patch')}
        keys = {name: raw_track_keys(p, ['kick', 'harmony'], Backend().identity()) for name, p in cases.items()}
        for name in ('warm', 'fader', 'scene'):
            self.assertEqual(keys[name], keys['cold'])
        self.assertEqual(cases['cold'].identity, cases['warm'].identity)
        self.assertEqual(cases['cold'].identity, cases['scene'].identity)
        self.assertNotEqual(cases['cold'].identity, cases['fader'].identity)
        self.assertEqual(keys['patch']['kick'], keys['cold']['kick'])
        self.assertNotEqual(keys['patch']['harmony'], keys['cold']['harmony'])
        other = compiled_cache_matrix_source(original, self.root/'other', 'cold', 7654321)
        other_keys = raw_track_keys(other, ['kick', 'harmony'], Backend().identity())
        self.assertTrue(all(other_keys[k] != keys['cold'][k] for k in other_keys))
        self.assertEqual(load(original).identity, self.project.identity)

    def test_partial_foreign_or_wrong_clock_ownership_refuses(self):
        for edit in ("missing-return", "wrong-source", "wrong-duration"):
            scene = deepcopy(self.scene)
            if edit == "missing-return":
                scene["sources"].pop()
            elif edit == "wrong-source":
                for row in scene["sources"]:
                    row["signal"]["source_id"] = "0" * 64
            else:
                scene["duration_seconds"] = 7
                scene["sources"][0].pop("trajectory")
            with self.subTest(edit=edit), self.assertRaises(BalagError):
                self.compile(scene)
        with self.assertRaises(BalagError):
            production(self.source, self.scene, master_profile=core.immersive_profile(), until_frame=0)
        with self.assertRaises(BalagError):
            production(self.compile(), self.scene, master_profile=core.immersive_profile())

    def test_master_pcm_and_exact_checkpoint_recover_after_private_copies_are_released(self):
        compiled = self.compile()
        values, cold = self.run_case("cold", compiled)
        self.assertEqual(len(cold), 17)
        self.assertTrue(all(row["status"] == "miss" for row in cold.values()))
        block = calls._decode(values["master/2"], self.storage, compiled, {})
        self.assertEqual(block.state_in["next_original_frame"], 1024)
        self.assertEqual(block.state_out["next_original_frame"], 1536)
        with patch.object(ByteProductionOps, "field", side_effect=AssertionError("Unexpected field DSP")), patch.object(
                ByteProductionOps, "master", side_effect=AssertionError("Unexpected master DSP")):
            _, warm = self.run_case("warm", compiled, [])
        self.assertTrue(all(row["status"] == "hit" for row in warm.values()))
        last = next(n for n in compiled.plan.nodes if n.id == "master/2")
        wrong = deepcopy(block.state_in)
        wrong["next_original_frame"] = 512
        wrong["id"] = digest({k: v for k, v in wrong.items() if k != "id"})
        with self.assertRaises(BalagError):
            inspect_master(MasterBlock(block.audio, wrong, block.state_out, block.chain_id), last.parameters)
        wrong = deepcopy(block.state_in)
        wrong["envelope"] = .1  # Same valid clock/binding; still a different causal state.
        wrong["id"] = digest({k: v for k, v in wrong.items() if k != "id"})
        forged = MasterBlock(block.audio, wrong, block.state_out, block.chain_id)
        inspect_master(forged, last.parameters)
        previous = calls._decode(values["master/1"], self.storage, compiled, {})
        with self.assertRaisesRegex(BalagError, "exact causal predecessor"):
            check_master_cause(last, {"predecessor": previous}, forged)

    def test_scene_edit_reuses_all_source_computations_and_invalidates_fields_and_masters(self):
        _, cold = self.run_case("cold", self.compile())
        scene = deepcopy(self.scene)
        scene["sources"][1]["position_m"][1] = -2
        changed = self.compile(scene)
        allowed = ["field/" + str(i) for i in range(3)] + ["master/" + str(i) for i in range(3)]
        _, outcomes = self.run_case("scene", changed, allowed)
        self.assertEqual({n for n, row in outcomes.items() if row["status"] == "miss"}, set(allowed))
        for name in set(outcomes) - set(allowed):
            self.assertEqual(outcomes[name]["key"], cold[name]["key"])

    def test_real_spatial_and_master_kernels_refuse_before_local_numerical_imports(self):
        from balag.render_production_ops import ProductionOps as PatchedOps
        # Invoke original methods explicitly; the mock subclass is only a byte fixture.
        original = ByteProductionOps.__mro__[1]
        self.assertIs(PatchedOps, ByteProductionOps)
        compiled = self.compile()
        ops = original(compiled, asset_root=self.assets, work=self.root / "guard-work", backend=Backend(),
                       runtime_id="byte-control")
        with patch.dict("os.environ", {"BALAG_AUDIO_WORKER": "0"}):
            for name in ("field", "master"):
                node = next(n for n in compiled.plan.nodes if n.id == name + "/0")
                with self.subTest(name=name), self.assertRaisesRegex(BalagError, "remote-worker-only"):
                    getattr(ops, name)(node, {})
