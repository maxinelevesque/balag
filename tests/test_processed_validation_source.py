"""Ephemeral proofs preserve full-reader refusals and never survive a restart."""
import os
from pathlib import Path
import tempfile
import unittest

from balag import processed_validation as proof
from balag.errors import BalagError
from scripts.processed_validation_profile import measure


class ValidationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"artifact"
        self.path.mkdir()
        self.file=self.path/"bytes"
        self.file.write_bytes(b"owned")
        self.calls=0
    def validate(self):
        self.calls+=1
        if self.file.read_bytes()!=b"owned":
            raise BalagError("Changed owned data")
        return {"value":["owned"]}
    def test_reuse_is_freshly_witnessed_and_return_values_are_isolated(self):
        with proof.scope() as context:
            a=context.checked("k",self.path,self.validate)
            a["value"].append("caller mutation")
            self.assertEqual(context.checked("k",self.path,self.validate),{"value":["owned"]})
            self.assertEqual(self.calls,1)
            with context.fresh():
                context.checked("k",self.path,self.validate)
            self.assertEqual(self.calls,2)
        with proof.scope() as restarted:
            restarted.checked("k",self.path,self.validate)
        self.assertEqual(self.calls,3)
    def test_same_size_mutation_restored_mtime_and_replacement_invalidate(self):
        with proof.scope() as context:
            context.checked("k",self.path,self.validate)
            before=self.file.stat()
            self.file.write_bytes(b"alien")
            os.utime(self.file,ns=(before.st_atime_ns,before.st_mtime_ns))
            with self.assertRaisesRegex(BalagError,"Changed"):
                context.checked("k",self.path,self.validate)
            # Allocate before replacing so filesystems cannot recycle the old
            # inode and its coarse timestamps for an identical byte witness.
            replacement=self.path/"replacement"
            replacement.write_bytes(b"owned")
            os.replace(replacement,self.file)
            context.checked("k",self.path,self.validate)
            self.assertEqual(self.calls,3)
    def test_topology_and_changes_during_validation_never_store_a_proof(self):
        with proof.scope() as context:
            context.checked("k",self.path,self.validate)
            (self.path/"extra").write_bytes(b"new")
            context.checked("k",self.path,self.validate)
            self.assertEqual(self.calls,2)
            def changing():
                self.file.write_bytes(b"alien")
                return "not stable"
            with self.assertRaisesRegex(BalagError,"during"):
                context.checked("other",self.path,changing)
            self.assertNotIn("other",context.values)
    def test_measured_hash_and_copy_outputs_are_unchanged(self):
        import hashlib
        import io
        import shutil
        expected=hashlib.sha256(b"owned").hexdigest()
        with measure() as stats:
            value=hashlib.sha256(b"ow")
            value.update(b"ned")
            self.assertEqual(value.hexdigest(),expected)
            self.assertEqual(hashlib.file_digest(io.BytesIO(b"owned"),"sha256").hexdigest(),expected)
            out=io.BytesIO()
            shutil.copyfileobj(io.BytesIO(b"owned"),out)
            self.assertEqual(out.getvalue(),b"owned")
        self.assertEqual(stats["sha256_bytes"],10)
        self.assertEqual(stats["helper_copy_bytes"],5)

    def test_pure_plans_bind_all_values_engine_and_fresh_scope(self):
        inputs = {"frames": [0, 12], "scene": {"height": 0}}
        def compute():
            self.calls += 1
            return {"frames": inputs["frames"][:]}
        with proof.scope() as context:
            result = context.pure("geometry", inputs, "engine1", compute)
            result["frames"].append(99)
            self.assertEqual(context.pure("geometry", inputs, "engine1", compute), {"frames": [0,12]})
            self.assertEqual(self.calls, 1)
            inputs["scene"]["height"] = 20
            context.pure("geometry", inputs, "engine1", compute)
            context.pure("geometry", inputs, "engine2", compute)
            with context.fresh():
                context.pure("geometry", inputs, "engine2", compute)
            self.assertEqual(self.calls, 4)
        with proof.scope() as restarted:
            restarted.pure("geometry", inputs, "engine2", compute)
        self.assertEqual(self.calls, 5)

    def test_pure_computation_cannot_mutate_inputs_or_fill_unbounded_cache(self):
        with proof.scope() as context:
            values = {"n": 0}
            def mutate():
                values["n"] = 1
            with self.assertRaisesRegex(BalagError, "mutated"):
                context.pure("geometry", values, "engine", mutate)
            self.assertEqual(context.pure_values, {})
            for n in range(300):
                context.pure("bounded", n, "engine", lambda: n)
            self.assertEqual(len(context.pure_values), 256)


if __name__=="__main__":
    unittest.main()
