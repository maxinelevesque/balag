"""Explicit seed source references save bytes while legacy dispatches still restore."""
import json
import shutil
import unittest
from unittest.mock import patch

from balag import jobs, processed_session_transfer as transfer, spatial_processed_session as session
from balag.errors import BalagError
from balag.spatial_master_stage import seal
import test_processed_session_remote_source as fixtures


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.ProcessedRemoteTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.fixture.work(max_steps=4)
        self.inputs,self.value=self.f.prepare()
    def test_completed_source_reuses_the_exact_seed_packet(self):
        self.assertEqual(self.value["contract"],transfer.CONTRACT)
        for job,row in self.value["source_inputs"].items():
            self.assertEqual(row["attachment"],"packets/source-"+job+".tar.gz")
            self.assertFalse((self.inputs/"source-inputs"/(job+".tar.gz")).exists())
            self.assertEqual(jobs._hash_file(self.inputs/row["attachment"]),{k:row[k] for k in ("bytes","sha256")})
        restored=self.f.root/"deduplicated"
        transfer.restore(self.inputs,restored,expected_dispatch_id=self.value["id"])
        self.assertEqual(json.loads((restored/"progress.json").read_text())["id"],self.value["seed_progress_id"])
    def test_foreign_attachment_is_refused_before_any_file_hash(self):
        value=json.loads((self.inputs/"dispatch.json").read_text())
        next(iter(value["source_inputs"].values()))["attachment"]="../outside.tar.gz"
        value=seal({k:v for k,v in value.items() if k!="id"})
        (self.inputs/"dispatch.json").write_text(json.dumps(value))
        with patch.object(jobs,"_hash_file",side_effect=AssertionError("Must not read foreign attachment")):
            with self.assertRaisesRegex(BalagError,"attachment reference"):
                transfer.inspect(self.inputs,expected_dispatch_id=value["id"])
    def test_legacy_dispatch_remains_readable_and_recovers_exactly(self):
        value=json.loads((self.inputs/"dispatch.json").read_text())
        value["contract"]=transfer.LEGACY_CONTRACT
        for job,row in value["source_inputs"].items():
            target=self.inputs/"source-inputs"/(job+".tar.gz")
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(self.inputs/row.pop("attachment"),target)
        config=json.loads((self.inputs/"session.json").read_text())
        state=json.loads((self.inputs/"progress.json").read_text())
        value["files"]=transfer._files(self.inputs,config,state,value["source_inputs"])
        value=seal({k:v for k,v in value.items() if k!="id"})
        (self.inputs/"dispatch.json").write_text(json.dumps(value))
        self.assertEqual(transfer.inspect(self.inputs,expected_dispatch_id=value["id"]),value)
        restored=self.f.root/"legacy"
        transfer.restore(self.inputs,restored,expected_dispatch_id=value["id"])
        self.assertTrue(session.inspect(restored,expected_id=self.f.sid,verify=True)["completed_chunks"]==1)
        self.assertEqual(json.loads((restored/"progress.json").read_text())["id"],value["seed_progress_id"])


if __name__=="__main__":
    unittest.main()
