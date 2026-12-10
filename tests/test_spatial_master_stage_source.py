"""Null-signal typed master components and history refusal; no DSP execution."""
from copy import deepcopy
import ast
import hashlib
import json
from pathlib import Path
import shutil
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from balag import jobs, spatial_master as core, spatial_master_stage as stage
from balag.cli import parser, dispatch
from balag.errors import BalagError
from balag.spatial_field_export import write_json
from balag.spatial_field_stream import chunk_profile
from balag.spatial_field_stream_render import identity
from balag.spatial_processed_field import plan as field_plan, snapshot_receiver
from balag.spatial_sofa import descriptor
from test_processed_source_source import ProcessedOutputs as SourceFixture
import test_spatial_field_stream_export_source as ExportFixture

_setup, _publish = SourceFixture.setUp, SourceFixture.publish
del SourceFixture
ROOT = Path(__file__).resolve().parents[1]


class MasterStageTests(unittest.TestCase):
    def setUp(self):
        _setup(self)
        self.job = self.root / "full-job"
        jobs.create_job(self.source,self.job,stems=True)
        _publish(self)
        self.dataset = self.root / "synthetic-filter"
        self.dataset.write_bytes(b"synthetic filter contract only")
        self.declared = {**descriptor(),"bytes":self.dataset.stat().st_size,
                         "sha256":hashlib.sha256(self.dataset.read_bytes()).hexdigest()}
        for name in ("balag.spatial_objects.descriptor","balag.spatial_processed_field.descriptor"):
            p=patch(name,return_value=self.declared)
            p.start()
            self.addCleanup(p.stop)
        self.receiver=self.root / "receiver"
        snapshot_receiver(self.receiver,dataset_path=self.dataset)
        self.scene=json.loads((ROOT / "experiments/spatial-processed-routing-v1/scene.json").read_text())
        self.scene["receiver"]["dataset_sha256"]=self.declared["sha256"]
        self.profile=core.default_profile()
        self.field=self.make_field("field-zero",0,100000)

    def make_field(self,name,first,last):
        value=field_plan(self.job,self.scene,chunk_profile(first,last),self.receiver)
        folder=self.root / name
        folder.mkdir()
        fake=SimpleNamespace(root=folder,job=self.job,descriptor=self.declared)
        with patch.object(ExportFixture,"plan",return_value=value):
            result,_=ExportFixture.FieldStreamExportSourceTests.fixture(fake)
        record=json.loads((result / "receipt.json").read_text())
        record.update(schema_version=1,contract="spatial-processed-field-export-v1",implementation=identity(processed=True))
        record["id"]=jobs.digest({k:v for k,v in record.items() if k!="id"})
        (result / "receipt.json").write_text(json.dumps(record))
        return result

    def make_master(self,field,name,*,parent=None,parent_id=None):
        value=stage.plan(field,self.profile,predecessor=parent,predecessor_id=parent_id)
        from balag.spatial_field_stream_export import read_export
        record,source=read_export(field)
        output=self.root / name
        output.mkdir()
        write_json(output / "plan.json",value)
        write_json(output / "field-proof.json",stage._field_proof(record,source))
        shutil.copyfile(field / "field.wav",output / "input-field.wav")
        first,last=value["output_original_frames"]
        if parent is None:
            before=core.initial_state(self.profile,value["source_binding"])
            prefix=b""
            predecessor={"contract":"spatial-master-predecessor-v1","export_id":None,"receipt":None}
        else:
            before=json.loads((parent / "state-out.json").read_text())
            prefix=(parent / "tail.f32").read_bytes()
            predecessor={"contract":"spatial-master-predecessor-v1","export_id":parent_id,"receipt":stage.read_export(parent)[0]}
        write_json(output / "state-in.json",before)
        # Exact known zero-input response, not a numerical render: zero state,
        # envelope and PCM throughout, with only the original clock advanced.
        after=deepcopy(before)
        after.update(next_original_frame=last,history_original_frames=[0,last])
        after["statistics"]["frames"]=last
        after["id"]=jobs.digest({k:v for k,v in after.items() if k!="id"})
        write_json(output / "state-out.json",after)
        write_json(output / "predecessor.json",predecessor)
        (output / "prefix.f32").write_bytes(prefix)
        stride = len(core.channels(self.profile))*4
        (output / "tail.f32").write_bytes(bytes(min(557,last)*stride))
        (output / "speakers.wav").write_bytes(stage.speaker_header(last-first,self.profile)+bytes((last-first)*stride))
        receipt=stage.seal({"contract":stage.CONTRACT,"plan_id":value["id"],"implementation":value["implementation"],
           "source_binding":value["source_binding"],"source_chain_id":value["source_chain_id"],"profile_id":value["profile_id"],"output_original_frames":[first,last],
           "state_in_id":before["id"],"state_out_id":after["id"],
           "files":{n:stage.file_fact(output / n) for n in sorted(stage.FILES)},
           "speaker_geometry":stage.speaker_info(output / "speakers.wav",last-first,self.profile),"statistics":after["statistics"],
           "scope":"Synthetic typed null-response fixture; not rendered music."})
        write_json(output / "receipt.json",receipt)
        return output,receipt,value

    def reseal_file(self,folder,name):
        value=json.loads((folder / "receipt.json").read_text())
        value["files"][name]=jobs._hash_file(folder / name)
        value["id"]=jobs.digest({k:v for k,v in value.items() if k!="id"})
        (folder / "receipt.json").write_text(json.dumps(value))

    def test_exact_origin_component_and_public_CLI(self):
        folder,record,value=self.make_master(self.field,"master")
        self.assertEqual(stage.read_export(folder),(record,value))
        self.assertEqual(stage.inspect_export(folder)["speaker_geometry"]["channel_mask"],0x60F)
        p=self.root / "profile.json"
        p.write_text(json.dumps(self.profile))
        result=dispatch(parser().parse_args(["spatial","master-plan",str(self.field),"--profile",str(p),"--json"]))
        self.assertEqual(result,value)
        result=dispatch(parser().parse_args(["spatial","master-inspect",str(folder),"--json"]))
        self.assertEqual(result["export_id"],record["id"])

    def test_real_predecessor_bytes_and_external_ID_are_required(self):
        parent,record,_=self.make_master(self.field,"parent")
        late=self.make_field("late",100000,200000)
        with self.assertRaisesRegex(BalagError,"complete predecessor"):
            stage.plan(late,self.profile)
        with self.assertRaisesRegex(BalagError,"external export ID"):
            stage.plan(late,self.profile,predecessor=parent,predecessor_id="f"*64)
        child,_,value=self.make_master(late,"child",parent=parent,parent_id=record["id"])
        self.assertEqual(stage.read_export(child)[1],value)
        self.assertEqual(value["state_in_file"],record["files"]["state-out.json"])
        with self.assertRaises(BalagError):
            stage.plan(late,{**self.profile,"ratio":2},predecessor=parent,predecessor_id=record["id"])
        with self.assertRaisesRegex(BalagError,"does not end"):
            stage.plan(late,self.profile,output_frames=[100001,200000],predecessor=parent,predecessor_id=record["id"])
        other=json.loads((late / "receipt.json").read_text())
        other["runtime"]={"fixture":"different-producer-runtime"}
        other["id"]=jobs.digest({k:v for k,v in other.items() if k!="id"})
        (late / "receipt.json").write_text(json.dumps(other))
        with self.assertRaisesRegex(BalagError,"producer or runtime chain"):
            stage.plan(late,self.profile,predecessor=parent,predecessor_id=record["id"])

    def test_twelve_channel_null_stage_capsule_and_predecessor_are_closed(self):
        from balag.spatial_master_transport import export_capsule, import_capsule
        self.profile = core.immersive_profile()
        parent, record, value = self.make_master(self.field,"immersive-parent")
        self.assertEqual(stage.read_export(parent),(record,value))
        self.assertEqual(record["speaker_geometry"]["channels"],12)
        self.assertEqual(record["speaker_geometry"]["channel_mask"],0)
        packet = self.root / "immersive.tar.gz"
        capsule = export_capsule(parent,packet)
        restored = self.root / "restored-immersive"
        import_capsule(packet,restored,expected_export_id=record["id"],expected_sha256=capsule["sha256"])
        self.assertEqual(stage.read_export(restored),(record,value))
        from balag.spatial_master_receiver import plan as receiver_plan
        with self.assertRaisesRegex(BalagError,"six-channel"):
            receiver_plan(restored,self.receiver)
        late = self.make_field("immersive-late",100000,200000)
        child, child_record, _ = self.make_master(late,"immersive-child",parent=restored,parent_id=record["id"])
        self.assertEqual(child_record["state_in_id"],record["state_out_id"])
        self.assertEqual(stage.read_export(child)[0],child_record)
        with self.assertRaises(BalagError):
            stage.plan(late,core.default_profile(),predecessor=restored,predecessor_id=record["id"])

    def test_resealed_nonfinite_PCM_and_wrong_ending_history_refuse(self):
        folder,_,_=self.make_master(self.field,"master")
        path=folder / "speakers.wav"
        raw=bytearray(path.read_bytes())
        struct.pack_into("<f",raw,len(stage.speaker_header(100000)),float("nan"))
        path.write_bytes(raw)
        self.reseal_file(folder,"speakers.wav")
        with self.assertRaisesRegex(BalagError,"finite"):
            stage.read_export(folder)
        path.write_bytes(stage.speaker_header(100000)+bytes(100000*24))
        self.reseal_file(folder,"speakers.wav")
        tail=folder / "tail.f32"
        raw=bytearray(tail.read_bytes())
        struct.pack_into("<f",raw,0,.1)
        tail.write_bytes(raw)
        self.reseal_file(folder,"tail.f32")
        with self.assertRaisesRegex(BalagError,"ending speaker history"):
            stage.read_export(folder)

    def test_wrong_component_extra_file_and_remote_guard_refuse(self):
        folder,_,_=self.make_master(self.field,"master")
        (folder / "extra").write_bytes(b"unbound")
        with self.assertRaisesRegex(BalagError,"closed exact"):
            stage.read_export(folder)
        from balag.spatial_master_stage_render import render
        import os
        with patch.dict(os.environ,{"BALAG_AUDIO_WORKER":"0"}):
            with self.assertRaisesRegex(BalagError,"remote-worker-only"):
                render(None,None,None)


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.


@unittest.skipUnless(RESEARCH, "the stage probe stays with the private research records")
class StageImageImportTests(unittest.TestCase):
    def test_all_startup_script_imports_are_in_the_worker_image(self):
        wrapper=ROOT / "scripts/modal_spatial_master_stage_probe.py"
        tree=ast.parse(wrapper.read_text())
        bundled={arg.value for node in ast.walk(tree) if isinstance(node,ast.Call)
                 and isinstance(node.func,ast.Attribute) and node.func.attr=="add_local_python_source"
                 for arg in node.args if isinstance(arg,ast.Constant) and isinstance(arg.value,str)}
        queue=[tree]
        visited=set()
        while queue:
            parsed=queue.pop()
            for node in parsed.body:
                required=[]
                if isinstance(node,ast.ImportFrom) and node.module:
                    if node.module=="scripts":
                        required=["scripts."+alias.name for alias in node.names]
                    elif node.module.startswith("scripts."):
                        required=[node.module]
                elif isinstance(node,ast.Import):
                    required=[alias.name for alias in node.names if alias.name.startswith("scripts.")]
                for module in required:
                    self.assertIn(module,bundled,"Missing worker startup dependency: "+module)
                    if module not in visited:
                        visited.add(module)
                        queue.append(ast.parse((ROOT / (module.replace(".","/")+".py")).read_text()))


if __name__=="__main__":
    unittest.main()
