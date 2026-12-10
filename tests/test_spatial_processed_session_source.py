"""Public serial session controls over typed null fixtures; no native DSP."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from balag import jobs, spatial_processed_sequence as sequence
from balag import spatial_processed_session as session
from balag import spatial_master_receiver as receiver, spatial_master_stage as master
from balag.cli import parser, dispatch
from balag.errors import BalagError
from balag.processed_window_worker import lease
from balag.spatial_field_wave import header
from test_spatial_master_receiver_source import MasterReceiverTests as Fixture

_setup, _field, _master, _ears = Fixture.setUp, Fixture.make_field, Fixture.make_master, Fixture.fixture
del Fixture


class ProcessedSessionTests(unittest.TestCase):
    make_field, make_master = _field, _master

    def setUp(self):
        _setup(self)
        self.scene["schema_version"] = 8
        self.intent = sequence.plan([self.job], self.scene, bars="2-3", checkpoint_frames=96000)
        self.intent_path = self.root / "intent"
        sequence.save(self.intent, self.intent_path)
        self.folder = self.root / "session"
        self.status = dispatch(parser().parse_args(["production", "processed-session-create", str(self.intent_path),
            "--intent-id", self.intent["id"], "--receiver", str(self.receiver), "--output", str(self.folder), "--json"]))
        self.session_id = self.status["session_id"]
        self.calls = []

    def render(self, root, config, intent, kind, item, pool):
        self.calls.append((kind,item))
        output = session._path(root,kind,item)
        if kind == "source":
            from balag.processed_window_worker import execute
            return execute(output,pool)  # Already-complete fixture; no pool/DSP access.
        output.parent.mkdir(exist_ok=True)
        if kind == "field":
            a,b=intent["chunks"][item]["profile"]["output_frames"]
            with patch.object(self,"job",root / "sources" / intent["chunks"][item]["source_job_id"]):
                source=self.make_field("fixture-field-"+str(item),a,b)
        elif kind == "master":
            previous=session._path(root,"master",item-1) if item else None
            previous_id=master.read_export(previous)[0]["id"] if previous else None
            source,_,_=self.make_master(session._path(root,"field",item),"fixture-master-"+str(item),
                parent=previous,parent_id=previous_id)
        else:
            with patch.object(self,"master",session._path(root,"master",item)):
                source,record,value=_ears(self)
            a,b=value["output_original_frames"]
            (source/"binaural.wav").write_bytes(header(b-a,2,channel_mask=3)+bytes((b-a)*8))
            record["files"]=receiver.file_facts(source)
            record["ear_geometry"]=receiver.ear_info(source/"binaural.wav",b-a)
            (source/"receipt.json").write_bytes(master.encoded(master.seal({k:v for k,v in record.items() if k!="id"})))
        from balag.job_transport import _publish_new
        _publish_new(source,output)

    def work(self, **kwargs):
        with patch("balag.processed_window_worker._guard"), patch.object(session,"_admit"), \
                patch.object(session,"_render",side_effect=self.render):
            return session.work(self.folder,expected_id=self.session_id,pool=self.root/"private-pool",
                                source_jobs=[self.job],**kwargs)

    def facts(self, folder=None):
        folder=self.folder if folder is None else folder
        return {p.relative_to(folder).as_posix():(p.stat().st_ino,p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).hexdigest())
                for p in folder.rglob("*") if p.is_file()}

    def test_public_cached_status_expected_ids_lease_and_local_guard(self):
        self.assertEqual(self.status["completed_chunks"],0)
        self.assertEqual(self.status["next_missing_stage"],"source-"+jobs.status(self.job)["job_id"])
        before=self.facts()
        with patch.object(session,"_artifact",side_effect=AssertionError("No artifact reads")), \
                patch.object(sequence,"plan",side_effect=AssertionError("No replanning")):
            actual=dispatch(parser().parse_args(["production","processed-session-inspect",str(self.folder),
                "--session-id",self.session_id,"--json"]))
        self.assertEqual(actual,self.status)
        self.assertEqual(before,self.facts())
        with self.assertRaises(BalagError):
            session.inspect(self.folder,expected_id="0"*64)
        with self.assertRaisesRegex(BalagError,"outside its immutable"):
            session.create(self.intent_path,self.receiver,self.intent_path/"nested-session",expected_intent_id=self.intent["id"])
        sequence.inspect(self.intent_path,expected_id=self.intent["id"])
        with lease(self.folder/"control.lock"), self.assertRaisesRegex(BalagError,"Another worker"):
            session.work(self.folder,expected_id=self.session_id,pool=self.root/"pool")
        with patch.dict(os.environ,{"BALAG_AUDIO_WORKER":"0"}), self.assertRaisesRegex(BalagError,"remote audio worker"):
            dispatch(parser().parse_args(["production","processed-session-work",str(self.folder),
                "--session-id",self.session_id,"--pool",str(self.root/"pool"),"--progress","--json"]))
        self.assertEqual(before,self.facts())

    def test_bounded_pipeline_real_failure_and_publication_before_progress_recovery(self):
        first=self.work(max_steps=4)
        self.assertEqual((first["execution"],first["completed_chunks"]),("bounded_partial",1))
        from scripts.processed_session_probe import facts as probe_facts
        self.assertEqual(probe_facts(self.folder)["chunks/0/master/prefix.f32"]["bytes"],0)
        self.assertEqual(probe_facts(self.folder)["control.lock"]["bytes"],0)
        retained={n:r for n,r in self.facts().items() if n.startswith(("sources/","packets/","chunks/0/"))}
        render=self.render
        def fail_master(root,config,intent,kind,item,pool):
            if (kind,item)==("master",1):
                raise RuntimeError("Controlled late master failure")
            return render(root,config,intent,kind,item,pool)
        with patch("balag.processed_window_worker._guard"), patch.object(session,"_admit"), \
                patch.object(session,"_render",side_effect=fail_master):
            with self.assertRaisesRegex(RuntimeError,"Controlled"):
                session.work(self.folder,expected_id=self.session_id,pool=self.root/"pool",source_jobs=[self.job])
        self.assertTrue(any(json.loads(p.read_text())["outcome"]=="failed" for p in (self.folder/"attempts").iterdir()))
        self.assertEqual(session.inspect(self.folder,expected_id=self.session_id)["next_missing_stage"],"master-1")
        write=session._write
        def fail_progress(root,name,value):
            if name=="progress.json" and "receiver-1" in value["packets"]:
                raise RuntimeError("Controlled interruption before ledger commit")
            return write(root,name,value)
        with patch.object(session,"_write",side_effect=fail_progress), self.assertRaisesRegex(RuntimeError,"ledger commit"):
            self.work()
        self.assertTrue((self.folder/"chunks/1/receiver/receipt.json").exists())
        self.assertTrue((self.folder/"packets/receiver-1.tar.gz").exists())
        calls=list(self.calls)
        result=self.work()
        self.assertTrue(result["complete"])
        self.assertEqual(self.calls.count(("receiver",1)),calls.count(("receiver",1)))
        for name,row in retained.items():
            self.assertEqual(self.facts()[name],row)
        before=self.facts()
        with patch.object(session,"_render",side_effect=AssertionError("No rendering")), \
                patch.object(session,"_inputs",side_effect=AssertionError("No inputs")), \
                patch("balag.processed_window_worker._guard",side_effect=AssertionError("No worker access")):
            result=session.work(self.folder,expected_id=self.session_id,pool=None)
        self.assertEqual(result["execution"],"not_started_complete_session")
        self.assertEqual(before,self.facts())
        self.assertTrue(session.inspect(self.folder,expected_id=self.session_id,verify=True)["complete"])

    def test_capsule_only_adoption_pending_source_and_missing_registered_stage(self):
        self.work(max_steps=4)
        target=self.root/"restored"
        session.create(self.intent_path,self.receiver,target,expected_intent_id=self.intent["id"])
        pending=self.root/"pending"
        jobs.create_job(self.source,pending,stems=True)
        session._inputs(target,self.intent,[pending])
        original=json.loads((self.folder/"progress.json").read_text())["packets"]
        for key,_,_ in session._specs(self.intent):
            if key not in original:
                continue
            row=original[key]
            result=dispatch(parser().parse_args(["production","processed-session-adopt",str(target),
                "--session-id",self.session_id,"--capsule",str(self.folder/"packets"/(key+".tar.gz")),
                "--stage",key,"--artifact-id",row["capsule"]["artifact_id"],"--sha256",row["capsule"]["sha256"],"--json"]))
        self.assertEqual(result["completed_chunks"],1)
        row=original["receiver-0"]
        shutil.rmtree(target/"chunks/0/receiver")
        (target/"packets/receiver-0.tar.gz").unlink()
        session.adopt(target,self.folder/"packets/receiver-0.tar.gz",expected_id=self.session_id,
            stage="receiver-0",expected_artifact_id=row["capsule"]["artifact_id"],expected_sha256=row["capsule"]["sha256"])
        self.assertEqual(session.inspect(target,expected_id=self.session_id,verify=True)["completed_chunks"],1)
        before=self.facts(target)
        with self.assertRaisesRegex(BalagError,"exact intent"):
            row=original["field-0"]
            session.adopt(target,self.folder/"packets/field-0.tar.gz",expected_id=self.session_id,
                stage="field-1",expected_artifact_id=row["capsule"]["artifact_id"],expected_sha256=row["capsule"]["sha256"])
        self.assertFalse((target/"chunks/1/field").exists())
        self.assertTrue(any(p.is_dir() for p in (target/"incoming").iterdir()))
        for name,row in before.items():
            self.assertEqual(self.facts(target)[name],row)

    def test_corrupt_registered_packet_refuses_and_preserves_failure_evidence(self):
        self.work(max_steps=4)
        path=self.folder/"packets/master-0.tar.gz"
        raw=path.read_bytes()
        path.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        before=self.facts()
        with self.assertRaisesRegex(BalagError,"capsule changed"):
            self.work()
        self.assertEqual(before,self.facts())

    def test_foreign_actual_field_runtime_and_insufficient_scratch_refuse(self):
        from types import SimpleNamespace
        required=self.intent["budget"]["minimum_scratch_free_bytes"]+self.intent["budget"]["retained_stage_maximum_bytes"]+sequence.BATCH_BYTES
        with patch.object(session.shutil,"disk_usage",return_value=SimpleNamespace(free=required-1)):
            with self.assertRaisesRegex(BalagError,"Insufficient scratch"):
                session._admit(self.folder,self.intent)
        self.work(max_steps=4)
        before={n:r for n,r in self.facts().items() if n.startswith(("packets/","chunks/0/"))}
        render=self.render
        def foreign(*args):
            render(*args)
            root,_,_,kind,item,_=args
            if (kind,item)==("field",1):
                p=root/"chunks/1/field/receipt.json"
                record=json.loads(p.read_text())
                record["runtime"]={"fixture":"different-actual-field-runtime"}
                p.write_bytes(master.encoded(master.seal({k:v for k,v in record.items() if k!="id"})))
        with patch("balag.processed_window_worker._guard"), patch.object(session,"_admit"), \
                patch.object(session,"_render",side_effect=foreign), self.assertRaisesRegex(BalagError,"producer/runtime"):
            session.work(self.folder,expected_id=self.session_id,pool=self.root/"pool")
        self.assertFalse((self.folder/"packets/field-1.tar.gz").exists())
        for name,row in before.items():
            self.assertEqual(self.facts()[name],row)

    def test_fresh_completed_retry_denies_all_numerical_audio_provider_imports(self):
        self.work()
        before=self.facts()
        script='''import importlib.abc,json,sys
from unittest.mock import patch
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','modal','pyloudnorm','matplotlib'}:raise AssertionError(fullname)
sys.meta_path.insert(0,Deny())
from balag import spatial_processed_session as s
from contextlib import ExitStack
with ExitStack() as stack:
 for name in ('balag.spatial_objects.descriptor','balag.spatial_processed_field.descriptor','balag.spatial_master_receiver.descriptor'):
  stack.enter_context(patch(name,return_value=json.loads(sys.argv[3])))
 result=s.work(sys.argv[1],expected_id=sys.argv[2],pool=None)
 assert result['execution']=='not_started_complete_session'
 print(json.dumps(result))
'''
        result=subprocess.check_output([sys.executable,"-c",script,str(self.folder),self.session_id,json.dumps(self.declared)],
            text=True,env={**os.environ,"BALAG_AUDIO_WORKER":"0"},timeout=90)
        self.assertTrue(json.loads(result)["complete"])
        self.assertEqual(before,self.facts())


if __name__=="__main__":
    unittest.main()
