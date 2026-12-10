"""Pure spatial-master profile/checkpoint/math controls; no PCM processing."""
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from balag.errors import BalagError
from balag.project import digest
from balag import spatial_master as master


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class SpatialMasterSourceTests(unittest.TestCase):
    def setUp(self):
        self.profile = master.default_profile()
        self.binding = {"source_id": "a"*64, "scene_id": "b"*64, "layout_id": master.layout()["id"], "pose_id": "forward"}

    def test_closed_profile_and_explicit_actual_consumer_layout(self):
        self.assertEqual(master.normalize(self.profile), self.profile)
        self.assertEqual(master.layout()["channels"], ["FL", "FR", "FC", "LFE", "SL", "SR"])
        self.assertEqual(master.layout()["matrix_6_by_acn"][3], [0, 0, 0, 0])
        for key, bad in (("ratio", 0), ("highpass_hz", 24000), ("pre_gain_db", True),
                         ("drive_db", float("nan")), ("schema_version", True), ("extra", 1)):
            changed = {**self.profile, key: bad}
            with self.assertRaises(BalagError):
                master.normalize(changed)

    def test_explicit_immersive_profile_state_and_layout_cannot_cross_legacy(self):
        profile = master.immersive_profile()
        self.assertEqual(master.normalize(profile), profile)
        layout = master.layout(profile)
        self.assertEqual(len(layout["channels"]), 12)
        self.assertEqual(layout["matrix_12_by_acn"][3], [0,0,0,0])
        source = {**self.binding, "layout_id": layout["id"]}
        state = master.initial_state(profile, source)
        self.assertEqual(state["contract"], "spatial-linked-master-state-v3")
        self.assertEqual(len(state["highpass_state"]), 12)
        self.assertEqual(master.validate_state(state, profile, source), state)
        with self.assertRaises(BalagError):
            master.validate_state(state, self.profile, self.binding)
        for value in ({**profile, "speaker_layout": "5.1"}, {**self.profile, "schema_version": 2}):
            with self.assertRaises(BalagError):
                master.normalize(value)
        changed = deepcopy(state)
        changed["highpass_state"] = changed["highpass_state"][:6]
        changed["id"] = digest({k:v for k,v in changed.items() if k != "id"})
        with self.assertRaises(BalagError):
            master.validate_state(changed, profile, source)

    def test_initial_checkpoint_original_zero_and_exact_JSON_roundtrip(self):
        state = master.initial_state(self.profile, self.binding)
        self.assertEqual(state["history_original_frames"], [0, 0])
        self.assertEqual(state["envelope"], 0)
        self.assertEqual(master.validate_state(json.loads(json.dumps(state)), self.profile, self.binding), state)

    def test_resealed_bad_history_detector_LFE_and_statistics_refuse(self):
        state = master.initial_state(self.profile, self.binding)
        def mutate(kind, value):
            changed = deepcopy(state)
            if kind == "clock":
                changed["next_original_frame"] = value
            elif kind == "filter":
                changed["highpass_state"][3][0] = value
            elif kind == "envelope":
                changed["envelope"] = value
            else:
                changed["statistics"][kind] = value
            changed["id"] = digest({k:v for k,v in changed.items() if k != "id"})
            return changed
        for kind, value in (("clock", 100000), ("clock", True), ("filter", 1),
                            ("envelope", -1), ("maximum_output_sample_peak", 1), ("frames", 1)):
            with self.assertRaises(BalagError):
                master.validate_state(mutate(kind,value), self.profile, self.binding)

    def test_wrong_scene_profile_or_layout_cannot_resume(self):
        state = master.initial_state(self.profile, self.binding)
        for other in ({**self.binding, "scene_id":"c"*64}, {**self.binding,"layout_id":"d"*64},
                      {**self.binding, "pose_id":"translated"}):
            with self.assertRaises(BalagError):
                master.validate_state(state,self.profile,other)
        with self.assertRaises(BalagError):
            master.validate_state(state,{**self.profile,"ratio":2},self.binding)

    def test_compressor_soft_knee_has_hand_derived_threshold_and_endpoints(self):
        self.assertEqual(master.reduction_db(0,-10,1.6,6),0)
        self.assertAlmostEqual(master.reduction_db(10**(-10/20),-10,1.6,6),-.28125)
        self.assertAlmostEqual(master.reduction_db(1,-10,2,0),-5)
        self.assertEqual(master.reduction_db(1,-10,1,6),0)
        for level in (-13,-7):
            a=master.reduction_db(10**(level/20),-10,1.6,6)
            b=master.reduction_db(10**(level/20),-10,1.6,0)
            self.assertAlmostEqual(a,b)

    def test_highpass_rejects_DC_and_has_unity_Nyquist(self):
        b,a=master.highpass_coefficients(26)
        self.assertAlmostEqual(sum(b),0)
        self.assertAlmostEqual((b[0]-b[1]+b[2])/(a[0]-a[1]+a[2]),1)
        self.assertTrue(all(math.isfinite(x) for x in b+a))

    def test_remote_guard_precedes_any_PCM_or_checkpoint_use(self):
        with patch.dict(os.environ,{"BALAG_AUDIO_WORKER":"0"}):
            with self.assertRaisesRegex(BalagError,"remote-worker-only"):
                master.SpatialMaster(None,None,state=None)

    def test_import_does_not_load_numerical_audio_or_cloud_libraries(self):
        code="import balag.spatial_master,sys;assert not {'numpy','scipy','soundfile','supriya','modal','ctypes'}&sys.modules.keys()"
        subprocess.run([sys.executable,"-c",code],check=True,timeout=15)

    @research_only
    def test_archived_real_v2_state_is_readable_without_admitting_new_processing(self):
        path=Path(__file__).resolve().parents[1] / "experiments/spatial-master-v1/acceptance-716.json"
        state=json.loads(path.read_text())["final_state"]
        with self.assertRaises(BalagError):
            master.validate_state(state,self.profile,state["binding"])
        self.assertEqual(master.validate_state(state,self.profile,state["binding"],
            expected_implementation_id=state["implementation_id"]),state)


if __name__ == "__main__":
    unittest.main()
