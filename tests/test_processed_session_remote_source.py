"""Owned stage packets, remote liveness guards and offline restore; no DSP/API."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs, production_remote as controller
from balag import production_processed_remote as remote
from balag import processed_session_transfer as transfer, processed_session_wire as wire
from balag import spatial_processed_session as session
from balag.errors import BalagError
from balag.cli import dispatch as cli_dispatch, parser
from balag.spatial_master_stage import seal
import test_spatial_processed_session_source as fixtures

APP = "ap-" + "Z" * 22


class ImmersiveDeliveryResumeTests(unittest.TestCase):
    def test_complete_core_does_not_hide_missing_or_failed_delivery(self):
        from balag.spatial_review_policy import HONEY_IMMERSIVE_INTENT
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            handle = {"intent_id":HONEY_IMMERSIVE_INTENT}
            self.assertFalse(remote._delivery_complete(root,handle))
            attempt = root / "attempt-001-received"
            folder = attempt / "file-0000"
            folder.mkdir(parents=True)
            review = {"bytes":4,"sha256":"e"*64}
            result = {"outcome":"complete","worker":{"honey_immersive_review":review}}
            (attempt / "result.json").write_text(json.dumps(result))
            (folder / "header.json").write_text(json.dumps({"stage":"honey-immersive-review",**review}))
            self.assertFalse(remote._delivery_complete(root,handle))
            (folder / "payload.bin").write_bytes(b"test")
            (folder / "adopted.json").write_text("{}")
            self.assertTrue(remote._delivery_complete(root,handle))
            result["outcome"] = "failed"
            (attempt / "result.json").write_text(json.dumps(result))
            self.assertFalse(remote._delivery_complete(root,handle))
            self.assertTrue(remote._delivery_complete(root,{"intent_id":"legacy"}))

    def test_unknown_provider_blocks_delivery_retry_even_with_complete_core(self):
        from balag.spatial_review_policy import HONEY_IMMERSIVE_INTENT
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "control.lock").touch()
            handle = {"id":"a"*64,"intent_id":HONEY_IMMERSIVE_INTENT}
            prior = [{"finished_at":"ended","dispatch_started_at":"started"}]
            with patch.dict(os.environ,{"XDG_CACHE_HOME":str(root / "cache")}), \
                    patch.object(remote,"_read",return_value=(root,handle,root)), \
                    patch.object(remote,"recover",return_value={"complete":True}), \
                    patch.object(remote,"_attempts",return_value=prior), \
                    patch.object(remote,"_provider",return_value=APP), \
                    patch.object(controller,"_observe",return_value={"state":"unknown"}), \
                    patch.object(transfer,"prepare",side_effect=AssertionError("No duplicate dispatch")):
                with self.assertRaisesRegex(BalagError,"live or unknown"):
                    remote.run(root,expected_id=handle["id"])


class ProcessedRemoteTests(unittest.TestCase):
    def test_full_packet_reference_binds_real_registered_capsule_and_replays_without_duplicate(self):
        from balag.spatial_review_policy import TRILOGY_I_FULL_INTENT
        self.fixture.work(max_steps=1)
        _,dispatch=self.prepare()
        state=json.loads((self.folder/'progress.json').read_text())
        stage,capsule=next((key,row['capsule']) for key,row in state['packets'].items())
        original=self.folder/'packets'/(stage+'.tar.gz')
        value=wire.header(dispatch,stage,capsule)
        resolver=remote._retained_packets(self.folder,{'intent_id':TRILOGY_I_FULL_INTENT,'session_id':self.sid})
        self.assertEqual(resolver(value),original)
        output=self.root/'canonical-received'
        output.mkdir()
        terminal={'type':'result','dispatch_id':dispatch['id'],'session_id':self.sid,
                  'source_commit':dispatch['source_commit'],'outcome':'bounded_partial','worker':{}}
        wire.receive([*wire.stream(original,value,dispatch),terminal],output,dispatch,
                     transfer.adopter(self.folder,dispatch),retained_packet=resolver)
        self.assertFalse((output/'file-0000/payload.bin').exists())
        wire.recover(output,dispatch,transfer.adopter(self.folder,dispatch),retained_packet=resolver)
        self.assertEqual(json.loads((self.folder/'progress.json').read_text()),state)
        wrong=wire.header(dispatch,stage,{**capsule,'artifact_id':'f'*64})
        with self.assertRaisesRegex(BalagError,'not registered'):
            resolver(wrong)
        self.assertIsNone(remote._retained_packets(self.folder,{'intent_id':'ordinary'}))

    def test_full_disk_admission_reserves_expansion_and_skips_registered_replay(self):
        from balag.spatial_review_policy import TRILOGY_I_FULL_INTENT
        from types import SimpleNamespace
        bound={'intent_id':TRILOGY_I_FULL_INTENT,'session_id':self.sid}
        gate=remote._packet_admission(self.folder,bound)
        intent=json.loads((self.folder/'intent/intent.json').read_text())
        window=intent['source_windows'][0]
        header={'type':'packet','kind':'source','stage':'source-'+window['job_id'],
                'artifact_id':'d'*64,'bytes':1024,'sha256':'e'*64}
        needed=2048+window['budget']['maximum_selected_return_bytes']+1024**3
        import shutil
        with patch.object(shutil,'disk_usage',return_value=SimpleNamespace(free=needed-1)):
            with self.assertRaisesRegex(BalagError,'disk headroom'):
                gate(header)
        with patch.object(shutil,'disk_usage',return_value=SimpleNamespace(free=needed)):
            gate(header)
        self.fixture.work(max_steps=1)
        state=json.loads((self.folder/'progress.json').read_text())
        stage,row=next(iter(state['packets'].items()))
        replay={'type':'packet','stage':stage,**row['capsule']}
        with patch.object(shutil,'disk_usage',side_effect=AssertionError('No allocation for closed replay')):
            gate(replay)
        self.assertIsNone(remote._packet_admission(self.folder,{'intent_id':'ordinary'}))

    def setUp(self):
        self.fixture=fixtures.ProcessedSessionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root,self.folder,self.sid=self.fixture.root,self.fixture.folder,self.fixture.session_id
        self.handle=self.root/"handle"
        def package(root,commit,qualification):
            (root/"engine.tar.gz").write_bytes(b"owned pinned source archive")
            return jobs._hash_file(root/"engine.tar.gz")
        with patch.object(controller,"_committed",return_value="c"*40),patch.object(remote,"_package",side_effect=package):
            self.hid=cli_dispatch(parser().parse_args(["production","processed-remote-create",str(self.folder),
                "--session-id",self.sid,"--output",str(self.handle),"--json"]))["handle_id"]

    def prepare(self, name="input", max_steps=4):
        path=self.root/name
        value=transfer.prepare(self.folder,path,expected_session_id=self.sid,handle_id=self.hid,
            source_commit="c"*40,source_jobs=[self.fixture.job],max_steps=max_steps)
        return path,value

    def test_launch_uses_captured_working_directory_and_import_environment(self):
        engine=self.root/'captured-engine'
        engine.mkdir()
        def launch(command,log,callback,*,env,cwd):
            self.assertEqual(cwd,engine)
            self.assertEqual(env['PYTHONPATH'],os.pathsep.join((str(engine),str(engine/'src'))))
            self.assertEqual(env['UV_PROJECT_ENVIRONMENT'],str(engine/'.venv'))
            self.assertIn(str(engine/'scripts/modal_processed_session_job.py'),command)
            self.assertNotIn('BALAG_TRILOGY_FULL_TRANSPORT',env)
            raise RuntimeError('Owned pre-provider launch boundary')
        with patch.dict(os.environ,{'PYTHONPATH':str(self.root/'mutable-checkout'),
                                    'XDG_CACHE_HOME':str(self.root/'cache')}), \
                patch.object(remote,'_engine',return_value=engine), \
                patch.object(controller,'_launch',side_effect=launch) as launched:
            with self.assertRaisesRegex(RuntimeError,'Owned pre-provider'):
                remote.run(self.handle,expected_id=self.hid,source_jobs=[self.fixture.job],max_steps=4)
            launched.assert_called_once()

    def test_full_launch_records_bounded_resources_and_upload_before_sdk_start(self):
        engine=self.root/'full-captured-engine'
        engine.mkdir()
        handle=json.loads((self.handle/'remote.json').read_text())
        def launch(command,log,callback,*,env,cwd):
            self.assertEqual(env['BALAG_TRILOGY_FULL_TRANSPORT'],'1')
            self.assertEqual(cwd,engine)
            self.assertIn(str(engine/'scripts/modal_processed_session_job.py'),command)
            raise RuntimeError('Owned full pre-provider boundary')
        with patch.dict(os.environ,{'BALAG_HONEY_LARGE_WORKER':'0','XDG_CACHE_HOME':str(self.root/'cache')}), \
                patch.object(remote,'TRILOGY_FULL_INTENTS',(handle['intent_id'],)), \
                patch.object(remote,'_engine',return_value=engine), \
                patch.object(controller,'_launch',side_effect=launch):
            with self.assertRaisesRegex(RuntimeError,'Owned full pre-provider'):
                remote.run(self.handle,expected_id=self.hid,source_jobs=[self.fixture.job],max_steps=4)
        attempt=json.loads((self.handle/'attempt-001.json').read_text())
        self.assertEqual(attempt['execution_resources'],{'memory_mib':3072,'cpu':2,
            'timeout_seconds':10800,'max_containers':1,'native_threads':1})

    def test_nonpreemptible_refuses_foreign_intent_and_records_exact_opt_in(self):
        handle=json.loads((self.handle/'remote.json').read_text())
        with patch.dict(os.environ,{'BALAG_TRILOGY_NONPREEMPTIBLE':'1','BALAG_HONEY_LARGE_WORKER':'0'}), \
                patch.object(remote,'recover') as recover:
            with self.assertRaisesRegex(BalagError,'restricted to frozen full movement I'):
                remote.run(self.handle,expected_id=self.hid)
            recover.assert_not_called()
        engine=self.root/'premium-captured-engine'
        engine.mkdir()
        def launch(command,log,callback,*,env,cwd):
            self.assertEqual(env['BALAG_TRILOGY_NONPREEMPTIBLE'],'1')
            self.assertEqual(env['BALAG_TRILOGY_FULL_TRANSPORT'],'1')
            self.assertEqual(cwd,engine)
            raise RuntimeError('Owned premium pre-provider boundary')
        with patch.dict(os.environ,{'BALAG_TRILOGY_NONPREEMPTIBLE':'1','BALAG_HONEY_LARGE_WORKER':'0'}), \
                patch.object(remote,'TRILOGY_I_FULL_INTENT',handle['intent_id']), \
                patch.object(remote,'TRILOGY_FULL_INTENTS',(handle['intent_id'],)), \
                patch.object(remote,'_engine',return_value=engine), \
                patch.object(controller,'_launch',side_effect=launch):
            with self.assertRaisesRegex(RuntimeError,'Owned premium pre-provider'):
                remote.run(self.handle,expected_id=self.hid,source_jobs=[self.fixture.job],max_steps=4)
        resources=json.loads((self.handle/'attempt-001.json').read_text())['execution_resources']
        self.assertEqual(resources,{'memory_mib':3072,'cpu':2,'timeout_seconds':10800,
            'max_containers':1,'native_threads':1,'nonpreemptible':True,'maximum_cpu':2,
            'maximum_memory_mib':3072,'list_price_multiplier':3})

    def test_recovery_without_received_bindings_verifies_prefix_once(self):
        self.fixture.work(max_steps=4)
        before=self.fixture.facts(self.folder)
        with patch.object(session,'inspect',wraps=session.inspect) as inspected:
            result=remote.recover(self.handle,expected_id=self.hid)
        self.assertEqual(result['artifact_verification'],'verified')
        self.assertEqual(sum(call.kwargs.get('verify',False) for call in inspected.call_args_list),1)
        self.assertEqual(self.fixture.facts(self.folder),before)

    def sourced_snapshot(self):
        self.fixture.work(max_steps=1)
        path=self.handle/'attempt-001-input'
        value=transfer.prepare(self.folder,path,expected_session_id=self.sid,handle_id=self.hid,
            source_commit='c'*40,source_jobs=[],max_steps=4)
        attempt={'contract':'processed-remote-attempt-v1','handle_id':self.hid,'index':1,
            'source_commit':'c'*40,'state':'uncertain','controller':None,'child':None,
            'dispatch_started_at':'owned-start','finished_at':'owned-end',
            'dispatch_id':value['id'],'log':'attempt-001.log'}
        handle=json.loads((self.handle/'remote.json').read_text())
        return path,value,attempt,handle

    def test_stopped_unchanged_retry_reuses_actual_snapshot_without_second_copy(self):
        path,value,attempt,handle=self.sourced_snapshot()
        before=self.fixture.facts(path)
        wire.save(self.handle,'attempt-001.json',seal(attempt))
        (self.handle/'attempt-001.log').write_text('https://modal.com/apps/fixture/main/'+APP+'\n')
        with patch.dict(os.environ,{'XDG_CACHE_HOME':str(self.root/'cache')}), \
                patch.object(controller,'_observe',return_value={'app_id':APP,'state':'stopped'}), \
                patch.object(transfer,'prepare',side_effect=AssertionError('No second snapshot')), \
                patch.object(remote,'_engine',side_effect=RuntimeError('Owned pre-transport boundary')):
            with self.assertRaisesRegex(RuntimeError,'Owned pre-transport'):
                remote.run(self.handle,expected_id=self.hid,source_jobs=[],max_steps=4)
        second=json.loads((self.handle/'attempt-002.json').read_text())
        self.assertEqual(second['input_index'],1)
        self.assertEqual(remote._dispatch(self.handle,second),value)
        self.assertFalse((self.handle/'attempt-002-input').exists())
        self.assertEqual(self.fixture.facts(path),before)

    def test_snapshot_reuse_refuses_changed_prefix_parameters_bytes_and_bad_index(self):
        path,value,attempt,handle=self.sourced_snapshot()
        def reuse(**kwargs):
            return remote._reusable_input(self.handle,handle,self.folder,[attempt],
                source_jobs=kwargs.get('source_jobs',[]),max_steps=kwargs.get('max_steps',4))
        self.assertEqual(reuse(),(path,value,1))
        self.assertIsNone(reuse(max_steps=3))
        self.assertIsNone(reuse(source_jobs=[self.fixture.job]))
        for index in (0,2,'../',True):
            with self.assertRaisesRegex(BalagError,'input index'):
                remote._input_path(self.handle,{**attempt,'input_index':index})
        with self.assertRaisesRegex(BalagError,'another session/intent'):
            remote._reusable_input(self.handle,{**handle,'source_commit':'d'*40},self.folder,[attempt],
                                   source_jobs=[],max_steps=4)
        self.fixture.work(max_steps=1)
        self.assertIsNone(reuse())
        packet=next((path/'packets').glob('*.tar.gz'))
        raw=packet.read_bytes()
        packet.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        with self.assertRaises(BalagError):
            reuse()

    def test_retry_step_bounds_are_checked_before_recovery_or_provider_access(self):
        with patch.object(remote,'recover',side_effect=AssertionError('No recovery')):
            for steps in (0,417,True,1.5):
                with self.assertRaisesRegex(BalagError,'integer steps'):
                    remote.run(self.handle,expected_id=self.hid,max_steps=steps)

    def refusal_log(self):
        return ('HONEY_UPLOAD_BOUNDS={"modal_version":"1.6.4"}\n'
                'Error: Workspace ac-OWNEDFIXTURE has exceeded its spend limit\n')

    def test_only_explicit_pre_worker_spend_rejection_can_clear_dispatch_uncertainty(self):
        log=self.handle/'attempt-001.log'
        attempt={'index':1,'log':log.name,'returncode':1,'dispatch_started_at':'owned-time'}
        log.write_text(self.refusal_log())
        proof=remote._submission_rejection(self.handle,attempt)
        self.assertEqual(proof['reason'],'workspace_spend_limit')
        self.assertTrue(proof['worker_not_started'])
        for change in ({'returncode':True},{'log':'../outside.log'},{'index':True}):
            self.assertIsNone(remote._submission_rejection(self.handle,{**attempt,**change}))
        for extra in ('Initialized.\n','HONEY_WORKER_RESOURCES={}\n','BALAG_PROGRESS={}\n',APP+'\n'):
            log.write_text(self.refusal_log()+extra)
            self.assertIsNone(remote._submission_rejection(self.handle,attempt))
        log.write_text('Error: provider unavailable\n')
        self.assertIsNone(remote._submission_rejection(self.handle,attempt))
        log.write_text(self.refusal_log())
        received=self.handle/'attempt-001-received'
        received.mkdir()
        (received/'provider.json').write_text('{}')
        self.assertIsNone(remote._submission_rejection(self.handle,attempt))
        remote._record_rejection(attempt,proof)
        self.assertNotIn('dispatch_started_at',attempt)
        self.assertEqual(attempt['dispatch_attempted_at'],'owned-time')
        self.assertEqual(attempt['state'],'not_dispatched')

    def test_refused_start_resumes_same_snapshot_without_unknown_provider_bypass(self):
        path,value,attempt,handle=self.sourced_snapshot()
        attempt['returncode']=1
        wire.save(self.handle,'attempt-001.json',seal(attempt))
        (self.handle/'attempt-001.log').write_text(self.refusal_log())
        with patch.dict(os.environ,{'XDG_CACHE_HOME':str(self.root/'cache')}), \
                patch.object(controller,'_observe',side_effect=AssertionError('No provider was started')), \
                patch.object(transfer,'prepare',side_effect=AssertionError('No second snapshot')), \
                patch.object(remote,'_engine',side_effect=RuntimeError('Owned pre-transport boundary')):
            with self.assertRaisesRegex(RuntimeError,'Owned pre-transport'):
                remote.run(self.handle,expected_id=self.hid,source_jobs=[],max_steps=4)
        first=json.loads((self.handle/'attempt-001.json').read_text())
        self.assertEqual(first['state'],'not_dispatched')
        self.assertEqual(first['provider_rejection']['reason'],'workspace_spend_limit')
        (self.handle/'attempt-002.json').unlink()
        with (self.handle/'attempt-001.log').open('a') as stream:
            stream.write('\n')
        with patch.dict(os.environ,{'XDG_CACHE_HOME':str(self.root/'cache')}), \
                patch.object(controller,'_observe',side_effect=AssertionError('No provider access')), \
                patch.object(remote,'_engine',side_effect=AssertionError('No launch')):
            with self.assertRaisesRegex(BalagError,'rejection proof changed'):
                remote.run(self.handle,expected_id=self.hid,source_jobs=[],max_steps=4)

    def test_snapshot_prefix_and_source_restore_without_original_paths(self):
        self.fixture.work(max_steps=4)
        inputs,dispatch=self.prepare()
        self.assertEqual(transfer.inspect(inputs,expected_dispatch_id=dispatch["id"]),dispatch)
        before=self.fixture.facts(inputs)
        self.folder.rename(self.root/"original-session-unavailable")
        self.fixture.job.rename(self.root/"original-job-unavailable")
        restored=self.root/"restored"
        with patch.object(session,"_render",side_effect=AssertionError("No DSP")), \
                patch.object(controller,"_launch",side_effect=AssertionError("No provider")):
            transfer.restore(inputs,restored,expected_dispatch_id=dispatch["id"])
            self.assertEqual(session.inspect(restored,expected_id=self.sid,verify=True)["completed_chunks"],1)
        self.assertEqual(json.loads((restored/"progress.json").read_text())["id"],dispatch["seed_progress_id"])
        self.assertEqual(self.fixture.facts(inputs),before)
        remote.locate(self.handle,restored,expected_id=self.hid)
        self.assertEqual(remote.inspect(self.handle,expected_id=self.hid)["session"]["completed_chunks"],1)
        with self.assertRaises(BalagError):
            remote.inspect(self.handle,expected_id="0"*64)

    def test_closed_snapshot_refuses_unknown_linked_and_changed_payloads(self):
        inputs,value=self.prepare()
        foreign=inputs/"foreign-secret.txt"
        foreign.write_text("owned unknown bytes")
        with self.assertRaisesRegex(BalagError,"unknown or linked"):
            transfer.inspect(inputs,expected_dispatch_id=value["id"])
        foreign.unlink()
        name=next(n for n in value["files"] if n.startswith("source-inputs/"))
        payload=inputs/name
        raw=payload.read_bytes()
        payload.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        with self.assertRaisesRegex(BalagError,"inventory differs"):
            transfer.inspect(inputs,expected_dispatch_id=value["id"])
        payload.write_bytes(raw)
        payload.unlink()
        payload.symlink_to(self.root/"outside")
        with self.assertRaises(BalagError):
            transfer.inspect(inputs,expected_dispatch_id=value["id"])

    def test_actual_received_stage_survives_interruption_before_adoption(self):
        inputs,dispatch=self.prepare()
        self.fixture.work(max_steps=4)
        progress=json.loads((self.folder/"progress.json").read_text())
        restored=self.root/"restored-receiver-session"
        transfer.restore(inputs,restored,expected_dispatch_id=dispatch["id"])
        remote.locate(self.handle,restored,expected_id=self.hid)
        received=self.root/"received"
        received.mkdir()
        stages=[s[0] for s in session._specs(self.fixture.intent)][:4]
        def frames():
            self.assertEqual(json.loads((received/"provider.json").read_text())["app_id"],APP)
            for key in stages:
                row=progress["packets"][key]["capsule"]
                yield from wire.stream(self.folder/"packets"/(key+".tar.gz"),wire.header(dispatch,key,row),dispatch)
        with self.assertRaisesRegex(RuntimeError,"durable packet"):
            remote.consume(self.handle,inputs,received,frames(),expected_id=self.hid,app_id=APP,interrupt_after="receiver-0")
        self.assertEqual(session.inspect(restored,expected_id=self.sid)["next_missing_stage"],"receiver-0")
        saved=received/"file-0003/payload.bin"
        before=(saved.stat().st_ino,saved.stat().st_mtime_ns,saved.read_bytes())
        with patch.object(session,"_render",side_effect=AssertionError("No DSP")):
            wire.recover(received,dispatch,transfer.adopter(restored,dispatch))
        self.assertEqual(session.inspect(restored,expected_id=self.sid,verify=True)["completed_chunks"],1)
        self.assertEqual(before,(saved.stat().st_ino,saved.stat().st_mtime_ns,saved.read_bytes()))
        with self.assertRaises(BalagError):
            remote.consume(self.handle,inputs,received,[],expected_id=self.hid,app_id="not-an-app")

    def test_unknown_and_live_provider_refuse_new_dispatch(self):
        attempt={"contract":"processed-remote-attempt-v1","handle_id":self.hid,"index":1,
                 "source_commit":"c"*40,"state":"uncertain","controller":None,"child":None,
                 "dispatch_started_at":"owned-before-interruption","log":"attempt-001.log"}
        wire.save(self.handle,"attempt-001.json",seal(attempt))
        (self.handle/"attempt-001.log").write_text("https://modal.com/apps/fixture/main/"+APP+"\n")
        for state in ("unknown","ephemeral","stopping..."):
            with patch.object(controller,"_observe",return_value={"app_id":APP,"state":state}) as observe, \
                    patch.object(controller,"_launch",side_effect=AssertionError("No duplicate launch")), \
                    patch.object(transfer,"prepare",side_effect=AssertionError("No new snapshot")):
                with self.assertRaisesRegex(BalagError,"live or unknown"):
                    remote.run(self.handle,expected_id=self.hid)
                observe.assert_called_once_with(APP,description=remote.APP_DESCRIPTION)
        attempt["controller"]=controller._pid()
        wire.save(self.handle,"attempt-001.json",seal(attempt))
        with patch.object(controller,"_observe",side_effect=AssertionError("Do not replace live controller")):
            with self.assertRaisesRegex(BalagError,"controller is live"):
                remote.run(self.handle,expected_id=self.hid)
        self.assertEqual(len(list(self.handle.glob("attempt-???.json"))),1)

    def test_foreign_commit_and_provider_receipt_refuse_before_stream_advances(self):
        inputs,value=self.prepare()
        received=self.root/"foreign-received"
        received.mkdir()
        def frames():
            raise AssertionError("Foreign stream must never advance")
            yield
        changed=seal({**{k:v for k,v in value.items() if k!="id"},"source_commit":"e"*40})
        wire.save(inputs,"dispatch.json",changed)
        with self.assertRaisesRegex(BalagError,"another handle"):
            remote.consume(self.handle,inputs,received,frames(),expected_id=self.hid,app_id=APP)
        self.assertEqual(list(received.iterdir()),[])
        wire.save(inputs,"dispatch.json",value)
        wire.save(received,"provider.json",{"contract":"processed-remote-provider-v1",
            "dispatch_id":value["id"],"app_id":"ap-"+"Y"*22})
        before=(received/"provider.json").read_bytes()
        with self.assertRaisesRegex(BalagError,"preserve its original"):
            remote.consume(self.handle,inputs,received,frames(),expected_id=self.hid,app_id=APP)
        self.assertEqual((received/"provider.json").read_bytes(),before)

    def test_cached_inspection_and_complete_run_are_provider_free(self):
        before=self.fixture.facts(self.handle)
        with patch.object(controller,"_observe",side_effect=AssertionError("No API")), \
                patch.object(controller,"_launch",side_effect=AssertionError("No provider")):
            value=cli_dispatch(parser().parse_args(["production","processed-remote-inspect",str(self.handle),
                "--handle-id",self.hid,"--json"]))
            self.assertEqual(value["attempts"],0)
        self.assertEqual(self.fixture.facts(self.handle),before)
        self.fixture.work()
        before=self.fixture.facts()
        with patch.object(session,"_render",side_effect=AssertionError("No DSP")), \
                patch.object(controller,"_observe",side_effect=AssertionError("No API")), \
                patch.object(controller,"_launch",side_effect=AssertionError("No provider")), \
                patch.object(transfer,"prepare",side_effect=AssertionError("No snapshot")):
            self.assertTrue(remote.run(self.handle,expected_id=self.hid)["session"]["complete"])
        self.assertEqual(self.fixture.facts(),before)
        with self.assertRaises(BalagError):
            remote.inspect(self.handle,expected_id=self.hid,max_bytes=True)


if __name__=="__main__":
    unittest.main()
