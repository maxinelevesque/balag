"""Master receiver clock/binding/refusal controls; known null input, no DSP."""
from copy import deepcopy
import ast
import json
import os
import shutil
import struct
import unittest
from pathlib import Path
from unittest.mock import patch

from balag import spatial_master_receiver as receiver, spatial_master_stage as master
from balag.cli import parser,dispatch
from balag.errors import BalagError
from balag.spatial_field_export import write_json
from balag.spatial_field_stream_media import kernel_header,kernel_info
from balag.spatial_field_wave import header
from balag.project import digest
from test_spatial_master_stage_source import MasterStageTests as Fixture

_setup,_field,_master = Fixture.setUp,Fixture.make_field,Fixture.make_master
del Fixture


class MasterReceiverTests(unittest.TestCase):
    make_field,make_master = _field,_master

    def setUp(self):
        _setup(self)
        p=patch("balag.spatial_master_receiver.descriptor",return_value=self.declared)
        p.start()
        self.addCleanup(p.stop)
        self.master,self.record,_=self.make_master(self.field,"master")

    def fixture(self):
        value=receiver.plan(self.master,self.receiver)
        folder=self.root/"headphones"
        folder.mkdir()
        shutil.copytree(self.master,folder/"master")
        shutil.copytree(self.receiver,folder/"receiver")
        write_json(folder/"plan.json",value)
        controls,directions,_=receiver.geometry(value)
        coefficients=[[.125]+[0.0]*557,[-.0625]+[0.0]*557]
        rows=[]
        for direction in directions:
            k={"contract":"sofa-filter-lookup-v1","dataset_sha256":self.declared["sha256"],
               "sample_rate":48000,"frames":558,"query_head_direction_unit":direction,
               "query_position_m":direction,"interpolate":True,"normalization":False,"minimum_phase":False,
               "coefficients":coefficients,"delays_seconds":[0,0]}
            k["id"]=digest(k)
            rows.append({n:v for n,v in k.items() if n!="coefficients"})
        filters={"contract":"spatial-master-receiver-kernel-bank-v1","plan_id":value["id"],
                 "runtime":{"fixture":"Synthetic coefficient bytes; no native extraction."},"kernels":rows,"controls":controls}
        write_json(folder/"filters.json",filters)
        (folder/"kernels.f32").write_bytes(kernel_header(len(rows))+struct.pack("<1116f",*(coefficients[0]+coefficients[1]))*len(rows))
        (folder/"binaural.wav").write_bytes(header(100000,2,channel_mask=3)+bytes(100000*8))
        record=master.seal({"contract":receiver.CONTRACT,"plan_id":value["id"],"implementation":value["implementation"],
            "master_export_id":value["master_export_id"],"files":receiver.file_facts(folder),"filter_runtime":filters["runtime"],
            "kernel_bank":kernel_info(folder/"kernels.f32",rows,value["work"],dataset_sha256=self.declared["sha256"]),
            "ear_geometry":receiver.ear_info(folder/"binaural.wav",100000),
            "tail":{"kind":"explicit-nonfinal-crop-with-actual-mastered-history","sample_peak":None},
            "runtime":{"fixture":"Known zero input/output; not a render."},"scope":value["scope"]})
        (folder/"receipt.json").write_bytes(master.encoded(record))
        return folder,record,value

    def reseal(self,folder):
        record=json.loads((folder/"receipt.json").read_text())
        record["files"]=receiver.file_facts(folder)
        record["id"]=digest({k:v for k,v in record.items() if k!="id"})
        (folder/"receipt.json").write_bytes(master.encoded(record))

    def test_closed_null_export_and_public_inspection(self):
        folder,record,value=self.fixture()
        self.assertEqual(receiver.read_export(folder),(record,value))
        result=dispatch(parser().parse_args(["spatial","master-receiver-inspect",str(folder),"--json"]))
        self.assertEqual(result["master_export_id"],self.record["id"])
        self.assertEqual(result["ear_geometry"]["ear_sample_peak"],[0,0])
        self.assertEqual(receiver.layout()[3]["channel"],4)
        self.assertEqual(receiver.layout()[3]["azimuth_degrees"],110)
        (folder/"unbound").write_text("extra")
        with self.assertRaisesRegex(BalagError,"exact closed"):
            receiver.read_export(folder)

    def test_moving_head_uses_original_controls_and_actual_late_history(self):
        late_field=self.make_field("late-field",100000,200000)
        late,_,_=self.make_master(late_field,"late-master",parent=self.master,parent_id=self.record["id"])
        profile=receiver.default_profile()
        profile["head_orientation"]={"kind":"original_clock_euler_v1","orientation_degrees":{"yaw":0,"pitch":0,"roll":0},
            "trajectory":[{"frame":0,"orientation_degrees":{"yaw":0,"pitch":0,"roll":0}},
                          {"frame":383999,"orientation_degrees":{"yaw":60,"pitch":0,"roll":0}}]}
        value=receiver.plan(late,self.receiver,profile)
        self.assertEqual(value["work"]["speaker_history_original_frames"],[99443,100000])
        self.assertEqual(receiver.intervals(value)[0]["control_frames"],[99328,100352])
        self.assertAlmostEqual(receiver.angles(value,100000)["yaw"],60*100000/383999)
        self.assertGreater(value["work"]["unique_filter_directions"],5)
        broken=deepcopy(profile)
        broken["head_orientation"]["trajectory"][0]["frame"]=100000
        with self.assertRaisesRegex(BalagError,"whole original"):
            receiver.plan(late,self.receiver,broken)
        broken=deepcopy(profile)
        broken["head_orientation"]["trajectory"][-1]["orientation_degrees"]["roll"]=float("nan")
        with self.assertRaises(BalagError):
            receiver.plan(late,self.receiver,broken)

    def test_resealed_wrong_kernel_direction_and_nonfinite_audio_refuse(self):
        folder,_,_=self.fixture()
        filters=json.loads((folder/"filters.json").read_text())
        filters["controls"][0]["kernel_indices"][0]=1
        (folder/"filters.json").write_bytes(master.encoded(filters))
        self.reseal(folder)
        with self.assertRaisesRegex(BalagError,"actual filter directions"):
            receiver.read_export(folder)
        filters["controls"][0]["kernel_indices"][0]=0
        (folder/"filters.json").write_bytes(master.encoded(filters))
        bank=(folder/"kernels.f32").read_bytes()
        changed=bytearray(bank)
        struct.pack_into("<f",changed,64,.5)
        (folder/"kernels.f32").write_bytes(changed)
        self.reseal(folder)
        with self.assertRaisesRegex(BalagError,"native kernel identity"):
            receiver.read_export(folder)
        (folder/"kernels.f32").write_bytes(bank)
        raw=bytearray((folder/"binaural.wav").read_bytes())
        struct.pack_into("<f",raw,len(header(100000,2,channel_mask=3)),float("nan"))
        (folder/"binaural.wav").write_bytes(raw)
        self.reseal(folder)
        with self.assertRaisesRegex(BalagError,"nonfinite"):
            receiver.read_export(folder)

    def test_remote_guard_precedes_paths_and_audio_imports(self):
        from balag.spatial_master_receiver_render import render
        with patch.dict(os.environ,{"BALAG_AUDIO_WORKER":"0"}):
            with self.assertRaisesRegex(BalagError,"remote-worker-only"):
                render(None,None,None)

    def test_worker_launches_receiver_gate_in_the_committed_source(self):
        root=Path(__file__).resolve().parents[1]
        tree=ast.parse((root/'scripts/modal_spatial_master_receiver_probe.py').read_text())
        commands=[n.args[0] for n in ast.walk(tree) if isinstance(n,ast.Call)
                  and isinstance(n.func,ast.Name) and n.func.id=='_run_stage']
        scripts=[item.value for command in commands if isinstance(command,ast.List)
                 for item in command.elts if isinstance(item,ast.Constant)
                 and isinstance(item.value,str) and item.value.endswith('_probe.py')]
        self.assertEqual(scripts,['scripts/spatial_master_receiver_probe.py'])


if __name__=="__main__":
    unittest.main()
