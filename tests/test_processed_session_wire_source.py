"""Incremental receipt framing and crash recovery; no codecs, DSP or provider."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from balag import processed_session_wire as wire
from balag.errors import BalagError


class WireTests(unittest.TestCase):
    def test_storage_refusal_precedes_payload_write_and_preserves_prior_files(self):
        output=self.output('storage-admission')
        def refuse(header):
            raise BalagError('Controlled storage pause')
        with self.assertRaisesRegex(BalagError,'storage pause'):
            wire.receive([*wire.stream(self.path,self.value,self.dispatch),self.terminal()],output,
                         self.dispatch,lambda *_:self.fail('No adoption'),admit_packet=refuse)
        self.assertFalse(list(output.glob('file-*')))

    def test_canonical_reference_recovery_hashes_retained_bytes_and_refuses_bad_bindings(self):
        output=self.output('referenced')
        canonical=self.root/'canonical.tar.gz'
        def adopt(header,path):
            if not canonical.exists():
                canonical.write_bytes(path.read_bytes())
            self.assertEqual(path.read_bytes(),self.path.read_bytes())
        frames=[*wire.stream(self.path,self.value,self.dispatch),self.terminal()]
        wire.receive(frames,output,self.dispatch,adopt,retained_packet=lambda _:canonical)
        folder=output/'file-0000'
        self.assertFalse((folder/'payload.bin').exists())
        reference=folder/'payload-reference.json'
        expected=reference.read_bytes()
        wire.recover(output,self.dispatch,adopt,retained_packet=lambda _:canonical)
        with self.assertRaisesRegex(BalagError,'unsupported'):
            wire.recover(output,self.dispatch,adopt)
        with self.assertRaisesRegex(BalagError,'authenticated retained'):
            wire.recover(output,self.dispatch,adopt,retained_packet=lambda _:None)
        canonical.write_bytes(b'changed')
        with self.assertRaisesRegex(BalagError,'changed'):
            wire.recover(output,self.dispatch,lambda *_:self.fail('No adoption'),retained_packet=lambda _:canonical)
        canonical.write_bytes(self.path.read_bytes())
        reference.unlink()
        with self.assertRaisesRegex(BalagError,'reference is missing'):
            wire.recover(output,self.dispatch,adopt,retained_packet=lambda _:canonical)
        reference.write_bytes(expected)
        reference.write_text(json.dumps({'contract':'processed-canonical-packet-reference-v1','file_id':'f'*64}))
        with self.assertRaisesRegex(BalagError,'reference'):
            wire.recover(output,self.dispatch,adopt,retained_packet=lambda _:canonical)
        reference.write_bytes(expected)
        (folder/'adopted.json').unlink()
        with self.assertRaises((BalagError,FileNotFoundError)):
            wire.recover(output,self.dispatch,adopt,retained_packet=lambda _:canonical)
        self.assertTrue(canonical.exists())

    def test_failed_or_nonindependent_compaction_preserves_transport_bytes(self):
        for mode in ('before-adoption','unregistered','same-path','wrong-canonical'):
            with self.subTest(mode=mode):
                output=self.output(mode)
                def adopt(header,path):
                    if mode=='before-adoption':
                        raise RuntimeError('Controlled failure before adoption')
                def resolver(header):
                    if mode=='unregistered':
                        return None
                    if mode=='same-path':
                        return output/'file-0000/payload.bin'
                    return self.root/'wrong'
                (self.root/'wrong').write_bytes(b'wrong bytes')
                with self.assertRaises((BalagError,RuntimeError)):
                    wire.receive([*wire.stream(self.path,self.value,self.dispatch),self.terminal()],output,
                                 self.dispatch,adopt,retained_packet=resolver)
                self.assertEqual((output/'file-0000/payload.bin').read_bytes(),self.path.read_bytes())
                self.assertFalse((output/'file-0000/payload-reference.json').exists())

    def test_trilogy_review_has_exact_clock_and_evidence_without_large_worker_admission(self):
        from balag.spatial_review_policy import (TRILOGY_I_PREVIEW_INTENT,TRILOGY_I_FULL_INTENT,
            TRILOGY_I_PRESENCE_INTENT,TRILOGY_I_RICHNESS_INTENT,TRILOGY_I_CHARACTER_INTENT,TRILOGY_I_EXPRESSION_INTENT,TRILOGY_I_ENVELOPMENT_INTENT,TRILOGY_FULL_INTENTS,
            HONEY_IMMERSIVE_INTENTS, immersive_clock, immersive_levels, surround_filename)
        self.assertNotIn(TRILOGY_I_PREVIEW_INTENT,HONEY_IMMERSIVE_INTENTS)
        self.assertEqual(immersive_clock(TRILOGY_I_PREVIEW_INTENT),(1440000,5760000))
        self.assertEqual(immersive_levels(TRILOGY_I_PREVIEW_INTENT)['raw_target_lufs'],-20.)
        self.assertEqual(surround_filename(TRILOGY_I_PREVIEW_INTENT,streamed=True),'Copper-and-Air-I-bars17-64-surround.mp4')
        self.assertNotIn(TRILOGY_I_FULL_INTENT,HONEY_IMMERSIVE_INTENTS)
        self.assertEqual(immersive_clock(TRILOGY_I_FULL_INTENT),(0,20160000))
        self.assertEqual(immersive_levels(TRILOGY_I_FULL_INTENT)['raw_target_lufs'],-20.)
        self.assertEqual(surround_filename(TRILOGY_I_FULL_INTENT,streamed=True),'Copper-and-Air-I-full-surround.mp4')
        self.assertNotIn(TRILOGY_I_PRESENCE_INTENT,TRILOGY_FULL_INTENTS)
        self.assertNotIn(TRILOGY_I_PRESENCE_INTENT,HONEY_IMMERSIVE_INTENTS)
        self.assertEqual(immersive_clock(TRILOGY_I_PRESENCE_INTENT),immersive_clock(TRILOGY_I_PREVIEW_INTENT))
        self.assertEqual(immersive_levels(TRILOGY_I_PRESENCE_INTENT),immersive_levels(TRILOGY_I_PREVIEW_INTENT))
        self.assertEqual(surround_filename(TRILOGY_I_PRESENCE_INTENT,streamed=True),
                         'Copper-and-Air-I-bars17-64-presence-v2-surround.mp4')
        self.assertNotIn(TRILOGY_I_RICHNESS_INTENT,TRILOGY_FULL_INTENTS)
        self.assertNotIn(TRILOGY_I_RICHNESS_INTENT,HONEY_IMMERSIVE_INTENTS)
        self.assertEqual(immersive_clock(TRILOGY_I_RICHNESS_INTENT),immersive_clock(TRILOGY_I_PRESENCE_INTENT))
        self.assertEqual(immersive_levels(TRILOGY_I_RICHNESS_INTENT),immersive_levels(TRILOGY_I_PRESENCE_INTENT))
        self.assertEqual(surround_filename(TRILOGY_I_RICHNESS_INTENT,streamed=True),
                         'Copper-and-Air-I-bars17-64-richness-v3-surround.mp4')
        self.assertNotIn(TRILOGY_I_CHARACTER_INTENT,TRILOGY_FULL_INTENTS)
        self.assertNotIn(TRILOGY_I_CHARACTER_INTENT,HONEY_IMMERSIVE_INTENTS)
        self.assertEqual(immersive_clock(TRILOGY_I_CHARACTER_INTENT),immersive_clock(TRILOGY_I_PRESENCE_INTENT))
        self.assertEqual(immersive_levels(TRILOGY_I_CHARACTER_INTENT),immersive_levels(TRILOGY_I_PRESENCE_INTENT))
        self.assertEqual(surround_filename(TRILOGY_I_CHARACTER_INTENT,streamed=True),
                         'Copper-and-Air-I-bars17-64-character-v4-surround.mp4')
        self.assertNotIn(TRILOGY_I_EXPRESSION_INTENT,TRILOGY_FULL_INTENTS)
        self.assertNotIn(TRILOGY_I_EXPRESSION_INTENT,HONEY_IMMERSIVE_INTENTS)
        self.assertEqual(immersive_clock(TRILOGY_I_EXPRESSION_INTENT),immersive_clock(TRILOGY_I_CHARACTER_INTENT))
        self.assertEqual(immersive_levels(TRILOGY_I_EXPRESSION_INTENT),immersive_levels(TRILOGY_I_CHARACTER_INTENT))
        self.assertEqual(surround_filename(TRILOGY_I_EXPRESSION_INTENT,streamed=True),
                         'Copper-and-Air-I-bars17-64-expression-v5-surround.mp4')
        self.assertNotIn(TRILOGY_I_ENVELOPMENT_INTENT,TRILOGY_FULL_INTENTS)
        self.assertNotIn(TRILOGY_I_ENVELOPMENT_INTENT,HONEY_IMMERSIVE_INTENTS)
        self.assertEqual(immersive_clock(TRILOGY_I_ENVELOPMENT_INTENT),immersive_clock(TRILOGY_I_EXPRESSION_INTENT))
        self.assertEqual(immersive_levels(TRILOGY_I_ENVELOPMENT_INTENT),immersive_levels(TRILOGY_I_EXPRESSION_INTENT))
        self.assertEqual(surround_filename(TRILOGY_I_ENVELOPMENT_INTENT,streamed=True),
                         'Copper-and-Air-I-bars17-64-envelopment-v6-surround.mp4')
        dispatch={**self.dispatch,'intent_id':TRILOGY_I_PREVIEW_INTENT}
        capsule={'kind':'evidence','artifact_id':'d'*64,'bytes':128*1024**2,'sha256':'e'*64}
        value=wire.header(dispatch,'honey-immersive-review',capsule,evidence=True)
        self.assertEqual(wire.validate(value,dispatch),value)
        revised={**dispatch,'intent_id':TRILOGY_I_PRESENCE_INTENT}
        header=wire.header(revised,'honey-immersive-review',capsule,evidence=True)
        self.assertEqual(wire.validate(header,revised),header)
        richer={**dispatch,'intent_id':TRILOGY_I_RICHNESS_INTENT}
        header=wire.header(richer,'honey-immersive-review',capsule,evidence=True)
        self.assertEqual(wire.validate(header,richer),header)
        character={**dispatch,'intent_id':TRILOGY_I_CHARACTER_INTENT}
        header=wire.header(character,'honey-immersive-review',capsule,evidence=True)
        self.assertEqual(wire.validate(header,character),header)
        expressive={**dispatch,'intent_id':TRILOGY_I_EXPRESSION_INTENT}
        header=wire.header(expressive,'honey-immersive-review',capsule,evidence=True)
        self.assertEqual(wire.validate(header,expressive),header)
        surrounding={**dispatch,'intent_id':TRILOGY_I_ENVELOPMENT_INTENT}
        header=wire.header(surrounding,'honey-immersive-review',capsule,evidence=True)
        self.assertEqual(wire.validate(header,surrounding),header)
        with self.assertRaisesRegex(BalagError,'evidence role'):
            wire.validate(wire.header(dispatch,'honey-immersive-review',
                {**capsule,'bytes':128*1024**2+1},evidence=True),dispatch)
        with self.assertRaisesRegex(BalagError,'evidence role'):
            wire.validate(wire.header({**dispatch,'intent_id':'f'*64},'honey-immersive-review',capsule,evidence=True),
                {**dispatch,'intent_id':'f'*64})

    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.dispatch={"id":"a"*64,"session_id":"b"*64,"source_commit":"c"*40}
        self.path=self.root/"owned.bin"
        self.path.write_bytes(b"owned framing bytes"*100)
        self.value=wire.header(self.dispatch,"field-0",{"kind":"field","artifact_id":"d"*64,
            "bytes":self.path.stat().st_size,"sha256":hashlib.sha256(self.path.read_bytes()).hexdigest()})

    def output(self,name):
        path=self.root/name
        path.mkdir()
        return path

    def terminal(self):
        return {"type":"result","dispatch_id":self.dispatch["id"],"session_id":self.dispatch["session_id"],
            "source_commit":self.dispatch["source_commit"],"outcome":"bounded_partial","worker":{}}

    def test_complete_framing_and_terminal(self):
        output=self.output("complete")
        seen=[]
        frames=[*wire.stream(self.path,self.value,self.dispatch),self.terminal()]
        self.assertEqual(wire.receive(frames,output,self.dispatch,lambda h,p:seen.append(p.read_bytes())),self.terminal())
        self.assertEqual(seen,[self.path.read_bytes()])
        self.assertTrue((output/"file-0000/adopted.json").is_file())

    def test_durable_payload_recovered_after_callback_interruption(self):
        output=self.output("interrupted")
        def fail(header,path):
            self.assertTrue(path.exists())
            raise RuntimeError("Controlled ledger interruption")
        with self.assertRaisesRegex(RuntimeError,"Controlled"):
            wire.receive(wire.stream(self.path,self.value,self.dispatch),output,self.dispatch,fail)
        payload=output/"file-0000/payload.bin"
        before=(payload.stat().st_ino,payload.stat().st_mtime_ns,payload.read_bytes())
        self.assertFalse((payload.parent/"adopted.json").exists())
        seen=[]
        wire.recover(output,self.dispatch,lambda h,p:seen.append(p.read_bytes()))
        self.assertEqual(seen,[self.path.read_bytes()])
        self.assertEqual(before,(payload.stat().st_ino,payload.stat().st_mtime_ns,payload.read_bytes()))

    def test_truncation_and_foreign_dispatch_remain_unclaimed(self):
        output=self.output("truncated")
        with self.assertRaisesRegex(BalagError,"Truncated"):
            wire.receive([self.value,b"partial"],output,self.dispatch,lambda *_:self.fail("No adoption"))
        self.assertEqual((output/"file-0000/payload.part").read_bytes(),b"partial")
        self.assertFalse((output/"file-0000/payload.bin").exists())
        self.assertEqual(wire.recover(output,self.dispatch,lambda *_:self.fail("No adoption")),1)
        with self.assertRaisesRegex(BalagError,"foreign dispatch"):
            wire.validate(self.value,{**self.dispatch,"id":"0"*64})

    def test_review_evidence_requires_exact_intent_and_unchanged_bound(self):
        dispatch={**self.dispatch,"intent_id":"4ca4fccaa84776adb369367b1707324f8f6e300a759627904dbe2f7197e8bd01"}
        capsule={"kind":"evidence","artifact_id":"d"*64,"bytes":32*1024**2,"sha256":"e"*64}
        value=wire.header(dispatch,"honey-review",capsule,evidence=True)
        self.assertEqual(wire.validate(value,dispatch),value)
        for other in (self.dispatch,{**dispatch,"intent_id":"f"*64}):
            with self.assertRaisesRegex(BalagError,"evidence role"):
                wire.validate(value,other)
        for stage,size in (("honey-review",32*1024**2+1),("installed-wheel",8*1024**2+1),("unknown",1)):
            with self.assertRaisesRegex(BalagError,"evidence role"):
                wire.validate(wire.header(dispatch,stage,{**capsule,"bytes":size},evidence=True),dispatch)

    def test_corruption_and_component_limits_refuse(self):
        output=self.output("corrupt")
        def fail(*_):
            raise RuntimeError("before adoption")
        with self.assertRaises(RuntimeError):
            wire.receive(wire.stream(self.path,self.value,self.dispatch),output,self.dispatch,fail)
        payload=output/"file-0000/payload.bin"
        payload.write_bytes(b"changed")
        with self.assertRaisesRegex(BalagError,"changed"):
            wire.recover(output,self.dispatch,lambda *_:self.fail("No adoption"))
        large=wire.header(self.dispatch,"master-0",{"kind":"master","artifact_id":"d"*64,
            "bytes":33*1024**2,"sha256":"e"*64})
        with self.assertRaisesRegex(BalagError,"component bound"):
            wire.validate(large,self.dispatch)

    def test_immersive_evidence_has_its_own_frozen_role_and_bound(self):
        from balag.spatial_review_policy import HONEY_IMMERSIVE_INTENT, HONEY_IMMERSIVE_INTENTS, HONEY_IMMERSIVE_EVIDENCE_BYTES
        dispatch = {**self.dispatch,"intent_id":HONEY_IMMERSIVE_INTENT}
        capsule = {"kind":"evidence","artifact_id":"d"*64,"bytes":HONEY_IMMERSIVE_EVIDENCE_BYTES,"sha256":"e"*64}
        header = wire.header(dispatch,"honey-immersive-review",capsule,evidence=True)
        self.assertEqual(wire.validate(header,dispatch),header)
        for identity in HONEY_IMMERSIVE_INTENTS:
            target = {**dispatch,'intent_id':identity}
            self.assertEqual(wire.validate(wire.header(target,'honey-immersive-review',capsule,evidence=True),target)['bytes'],HONEY_IMMERSIVE_EVIDENCE_BYTES)
        for value, target in (({**capsule,"bytes":HONEY_IMMERSIVE_EVIDENCE_BYTES+1},dispatch),
                              (capsule,{**dispatch,"intent_id":"f"*64})):
            with self.assertRaisesRegex(BalagError,"evidence role"):
                wire.validate(wire.header(target,"honey-immersive-review",value,evidence=True),target)
        with self.assertRaisesRegex(BalagError,"evidence role"):
            wire.validate(wire.header(dispatch,"honey-review",capsule,evidence=True),dispatch)


if __name__=="__main__":
    unittest.main()
