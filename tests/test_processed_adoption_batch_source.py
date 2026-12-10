"""Batch equivalence, mutation refusal and interrupted publication on closed fixtures."""
import json
import os
import unittest
from unittest.mock import patch

from balag import spatial_processed_session as session
from balag.errors import BalagError
from scripts.processed_validation_profile import measure
import test_spatial_processed_session_source as fixtures


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.ProcessedSessionTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.work(max_steps=5)
        self.rows=json.loads((self.f.folder/"progress.json").read_text())["packets"]
        self.keys=[key for key,_,_ in session._specs(self.f.intent) if key in self.rows]
    def target(self,name):
        path=self.f.root/name
        session.create(self.f.intent_path,self.f.receiver,path,expected_intent_id=self.f.intent["id"])
        return path
    def adopt(self,adopt,key):
        row=self.rows[key]["capsule"]
        return adopt(self.f.folder/"packets"/(key+".tar.gz"),stage=key,
            expected_artifact_id=row["artifact_id"],expected_sha256=row["sha256"])
    def test_identical_ledgers_and_packets_with_measured_semantic_reduction(self):
        metrics=[]
        results=[]
        for reuse,name in ((False,"baseline"),(True,"cached")):
            target=self.target(name)
            stats={}
            with measure() as io,session.adoption_batch(target,expected_id=self.f.session_id,metrics=stats,reuse_validation=reuse) as adopt:
                for key in self.keys:
                    self.adopt(adopt,key)
            metrics.append(stats)
            results.append(json.loads((target/"progress.json").read_text()))
            self.assertGreater(io["sha256_bytes"],0)
        self.assertEqual(results[0],results[1])
        self.assertLess(metrics[1]["semantic_validations"],metrics[0]["semantic_validations"])
        self.assertGreater(metrics[1]["proof_hits"],0)
        for key in self.keys:
            self.assertEqual((self.f.root/"baseline/packets"/(key+".tar.gz")).read_bytes(),
                             (self.f.root/"cached/packets"/(key+".tar.gz")).read_bytes())
    def test_changed_prior_content_with_restored_mtime_refuses_next_adoption(self):
        target=self.target("corrupt")
        with self.assertRaises(BalagError),session.adoption_batch(target,expected_id=self.f.session_id) as adopt:
            for key in self.keys[:4]:
                self.adopt(adopt,key)
            path=target/"chunks/0/master/speakers.wav"
            before=path.stat()
            raw=bytearray(path.read_bytes())
            raw[-1]^=1
            path.write_bytes(raw)
            os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
            self.adopt(adopt,self.keys[4])
    def test_changed_incoming_runtime_is_still_refused_with_warm_proofs(self):
        target=self.target("foreign-runtime")
        actual=session._artifact_uncached
        def changed(root,config,intent,packets,kind,item,directory=None):
            value=actual(root,config,intent,packets,kind,item,directory)
            if kind=="field" and item==1 and directory is not None:
                value={**value,"field_runtime_id":"f"*64}
            return value
        with patch.object(session,"_artifact_uncached",side_effect=changed),                 self.assertRaisesRegex(BalagError,"producer/runtime"),                 session.adoption_batch(target,expected_id=self.f.session_id) as adopt:
            for key in self.keys:
                self.adopt(adopt,key)
        self.assertEqual(session.inspect(target,expected_id=self.f.session_id)["completed_chunks"],1)

    def test_fresh_recovery_after_publication_before_ledger_uses_no_old_proof(self):
        target=self.target("interrupted")
        write=session._write
        def fail(root,name,value):
            if name=="progress.json" and "receiver-0" in value["packets"]:
                raise RuntimeError("owned publication interruption")
            return write(root,name,value)
        with patch.object(session,"_write",side_effect=fail),self.assertRaisesRegex(RuntimeError,"interruption"):
            with session.adoption_batch(target,expected_id=self.f.session_id) as adopt:
                for key in self.keys[:4]:
                    self.adopt(adopt,key)
        path=target/"chunks/0/receiver/binaural.wav"
        before=(path.stat().st_ino,path.stat().st_mtime_ns,path.read_bytes())
        stats={}
        with session.adoption_batch(target,expected_id=self.f.session_id,metrics=stats) as adopt:
            for key in self.keys:
                self.adopt(adopt,key)
        self.assertEqual(before,(path.stat().st_ino,path.stat().st_mtime_ns,path.read_bytes()))
        self.assertGreaterEqual(stats["semantic_validations"],len(self.keys))
        self.assertEqual(json.loads((target/"progress.json").read_text())["packets"],self.rows)


if __name__=="__main__":
    unittest.main()
