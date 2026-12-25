"""Reuse public export capture/recovery and the existing account budget; no API."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs, production_programme_remote as remote
from balag.errors import BalagError
from balag.spatial_master_stage import seal
from scripts.programme_atmos_upload import request

ROOT = Path(__file__).resolve().parents[1]


class UploadHandleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root/'repo'
        self.repo.mkdir()
        self.budget = self.repo/'.balag-cache/aws-atmos-budget.json'
        self.budget.parent.mkdir()
        self.budget.write_text(json.dumps({'ceiling_us_cents':1000,'reservations':{}}))
        self.spec = request('d'*64,{'source_id':'a'*64,'scene_id':'b'*64,
                                  'intent_id':'c'*64,'selection':[0,8]},
                            'balag-atmos-000000000000-us-east-2')

    def capture(self):
        def package(root, commit, qualification):
            (root/'engine.tar.gz').write_bytes(b'owned captured-source byte fixture')
            return jobs._hash_file(root/'engine.tar.gz')
        output = self.root/'handle'
        with patch.object(remote.controller,'REPOSITORY',self.repo), \
                patch.object(remote.controller,'_committed',return_value='1'*40), \
                patch.object(remote,'_package',side_effect=package):
            value = remote.create(None,output,expected_programme_id='d'*64,atmos_request=self.spec)
        return remote._read(output,value['handle_id'])

    def engine(self):
        engine = self.root/'engine'
        (engine/'scripts').mkdir(parents=True)
        shutil.copyfile(ROOT/'scripts/aws_atmos_pilot.py',engine/'scripts/aws_atmos_pilot.py')
        return engine

    def test_offline_plan_binds_completed_graph_without_reserving(self):
        from balag import production_graph_remote
        graph = {"complete": True, "intent_id": "c"*64, "programme": {
            "source_id": "a"*64, "scene_id": "b"*64, "selection": [0, 48000],
            "programme_id": "d"*64}}
        path = self.root / "request.json"
        args = dict(graph=self.root, handle_id="f"*64, programme_id="d"*64, bucket=self.spec["bucket"])
        with patch.object(production_graph_remote, "inspect", return_value=graph) as inspect:
            with self.assertRaises(BalagError):
                remote.plan_atmos(path, **dict(args, programme_id="e"*64))
            graph["complete"] = False
            with self.assertRaises(BalagError):
                remote.plan_atmos(path, **args)
            graph["complete"] = True
            result = remote.plan_atmos(path, **args)
            inspect.assert_called_with(self.root, expected_id="f"*64)
            with self.assertRaises(FileExistsError):
                remote.plan_atmos(path, **args)
        spec = json.loads(path.read_text())
        self.assertEqual(result["request_id"], spec["id"])
        self.assertEqual(spec["delivery"], "official-atmos")
        self.assertEqual(spec["expected"]["intent_id"], graph["intent_id"])
        self.assertEqual(json.loads(self.budget.read_text())["reservations"], {})

    def test_atmos_create_rejects_upload_only_and_check_does_not_spend(self):
        from balag import cli
        path = self.root / "request.json"
        path.write_text(json.dumps(self.spec))
        with self.assertRaisesRegex(BalagError, "official request"):
            cli.dispatch(cli.parser().parse_args([
                "atmos", "create", "--request", str(path), "--output", str(self.root/"handle")]))
        with patch.object(remote.controller, "_observe", side_effect=AssertionError("No query")), \
                patch.object(remote.controller, "_launch", side_effect=AssertionError("No launch")), \
                patch.object(remote, "ledger_path", return_value=self.budget):
            result = cli.dispatch(cli.parser().parse_args(["atmos", "check", "--json"]))
            self.assertTrue(result["offline_tools"])
            self.assertEqual(json.loads(self.budget.read_text())["reservations"], {})

    def test_check_handles_malformed_ledger_without_changing_it(self):
        from balag import cli
        self.budget.write_text("[]")
        with patch.object(remote, "ledger_path", return_value=self.budget):
            result = cli.dispatch(cli.parser().parse_args(["atmos", "check", "--json"]))
        self.assertEqual(result["ledger"], "unavailable")
        self.assertFalse(result["local_dispatch_checks_pass"])
        self.assertEqual(self.budget.read_text(), "[]")

    def test_identity_check_reads_only_sts_and_returns_no_key_material(self):
        import ast
        source = (ROOT/'scripts/modal_atmos_identity.py').read_text()
        tree = ast.parse(source)
        calls = {node.func.attr for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
        self.assertIn('get_caller_identity', calls)
        self.assertFalse(calls & {'put_object', 'create_job', 'upload_file', 'create_multipart_upload'})
        self.assertEqual(source.count("session.client("), 1)
        returned = [node for node in ast.walk(tree) if isinstance(node, ast.Return)]
        keys = {k.value for node in returned if isinstance(node.value, ast.Dict)
                for k in node.value.keys}
        self.assertEqual(keys, {'account_matches', 'principal_is_balag_atmos'})
        self.assertNotIn('add_local', source)

    def test_upload_image_installs_its_sdk_before_any_local_files(self):
        # Modal refuses a build step after add_local_* (first live dispatch, 2026-12-09).
        import ast
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root/'scripts/modal_master_programme.py').read_text())
        value = next(n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == 'upload_image' for t in n.targets))
        steps, node = [], value.body
        while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            steps.append(node.func.attr)
            node = node.func.value
        self.assertEqual((ast.unparse(node), steps[::-1]),
                         ('worker_base', ['pip_install_from_requirements', 'add_local_python_source']))
        probe = ast.parse((root/'scripts/modal_circuit_probe.py').read_text())
        base = next(n.value for n in ast.walk(probe) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == 'worker_base' for t in n.targets))
        self.assertNotIn('add_local', ast.unparse(base))

    def test_upload_worker_resolves_the_volume_mount_before_bounded_reads(self):
        # Modal's /artifacts is a symlink; authoring._directory refuses it (2026-12-09).
        text = (Path(__file__).resolve().parents[1]/'scripts/modal_master_programme.py').read_text()
        worker = text.split('def atmos_upload(', 1)[1].split('\n@app.', 1)[0]
        self.assertIn("cache = Path('/artifacts').resolve()/'atmos-source-metadata'", worker)
        self.assertNotIn("Path('/artifacts/", worker)

    def test_capture_is_inert_and_binds_one_existing_global_ledger(self):
        root, handle = self.capture()
        self.assertEqual(handle['contract'],remote.UPLOAD_CONTRACT)
        self.assertEqual((root/handle['budget_path']).resolve(),self.budget)
        self.assertEqual(json.loads(self.budget.read_text())['reservations'],{})
        self.assertEqual(handle['atmos_request'],self.spec)
        self.assertIsNone(handle['programme_path'])

    def test_public_cli_routes_the_exact_request_without_a_local_programme(self):
        from balag.cli import parser, dispatch
        path = self.root/'request.json'
        path.write_text(json.dumps(self.spec))
        args = parser().parse_args(['production','master-export-create','--programme-id','d'*64,
            '--atmos-request',str(path),'--output',str(self.root/'handle'),'--json'])
        with patch.object(remote,'create',return_value={'captured':True}) as create:
            self.assertEqual(dispatch(args),{'captured':True})
        create.assert_called_once_with(None,str(self.root/'handle'),expected_programme_id='d'*64,
                                       atmos_request=self.spec)

    def test_private_binding_and_shared_budget_precede_dispatch_and_reserve_once(self):
        root, handle = self.capture()
        engine = self.engine()
        # No local AWS credentials are needed: the worker reads the named Modal secret.
        keys = {k:'synthetic-unit-only' for k in ('AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN')}
        with patch.dict(os.environ,{},clear=True):
            first = remote._upload_grant(root,handle,engine)
        with patch.dict(os.environ,keys,clear=True):
            second = remote._upload_grant(root,handle,engine)
        self.assertEqual(first,second)
        rows = json.loads(self.budget.read_text())['reservations']
        self.assertEqual(set(rows),{self.spec['id']})
        self.assertEqual(sum(v['us_cents'] for v in rows.values()),200)
        self.assertNotIn('synthetic-unit-only',json.dumps(first))

    def test_completed_official_job_settles_its_reservation_once(self):
        root, handle = self.capture()
        handle = {**handle, 'atmos_request': self.spec}
        engine = self.engine()
        remote._upload_grant(root,handle,engine)
        done = {'official_atmos':{'status':'COMPLETE','request_id':self.spec['id'],'job':{'job_id':'1796-abc'}}}
        for bad in ({'official_atmos':{**done['official_atmos'],'status':'PROGRESSING'}},
                    {'official_atmos':{**done['official_atmos'],'request_id':'b'*64}}):
            with self.assertRaises(BalagError):
                remote._settle(root,handle,bad)
        remote._settle(root,handle,{'upload':{}})  # Input-only deliveries leave the row alone.
        self.assertNotIn('job_id',json.loads(self.budget.read_text())['reservations'][self.spec['id']])
        remote._settle(root,handle,done)
        remote._settle(root,handle,done)
        row = json.loads(self.budget.read_text())['reservations'][self.spec['id']]
        self.assertEqual((row['state'],row['job_id'],row['us_cents']),('COMPLETE','1796-abc',200))
        with self.assertRaisesRegex(BalagError,'different job'):
            remote._settle(root,handle,{'official_atmos':{**done['official_atmos'],'job':{'job_id':'other'}}})
        with self.assertRaisesRegex(BalagError,'terminal'):
            remote._upload_grant(root,handle,engine)

    def test_missing_or_exhausted_account_ledger_cannot_start_a_fresh_budget(self):
        root, handle = self.capture()
        engine = self.engine()
        self.budget.unlink()
        with patch.dict(os.environ,{k:'synthetic' for k in ('AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN')}):
            with self.assertRaises(BalagError):
                remote._upload_grant(root,handle,engine)
            self.assertFalse(self.budget.exists())
            self.budget.write_text(json.dumps({'ceiling_us_cents':1000,'reservations':{'a'*64:{'us_cents':850}}}))
            with self.assertRaisesRegex(ValueError,'exhausted'):
                remote._upload_grant(root,handle,engine)

    def close_return(self, root, handle):
        from scripts.qualification_transport import pack
        output = self.root/'return'
        output.mkdir()
        value = {'contract':'master-programme-atmos-upload-result-v1','programme_id':handle['programme_id'],
            'source_commit':handle['source_commit'],'source_restore':'not_started','master_processing':'not_started',
            'upload':{'request_id':self.spec['id']}}
        (output/'attempt.json').write_text(json.dumps(value))
        (output/'control.txt').write_text('Synthetic closed-return transport fixture')
        pack(output,root/'attempt-001-return.tar.gz',handle['source_commit'])

    def test_closed_upload_recovers_before_credentials_provider_or_new_submission(self):
        root, handle = self.capture()
        remote._save(root,'attempt-001.json',seal({'contract':'master-export-attempt-v1',
            'handle_id':handle['id'],'index':1,'state':'uncertain','controller':None,'child':None,
            'dispatch_started_at':'synthetic interrupted call'}))
        self.close_return(root,handle)
        self.budget.unlink()
        with patch.dict(os.environ,{'XDG_CACHE_HOME':str(self.root/'locks')},clear=True), \
                patch.object(remote.controller,'_observe',side_effect=AssertionError('No provider query')), \
                patch.object(remote.controller,'_launch',side_effect=AssertionError('No dispatch')):
            self.assertTrue(remote.run(root,expected_id=handle['id'])['complete'])
            self.assertTrue(remote.run(root,expected_id=handle['id'])['complete'])

    def test_real_controller_selects_upload_image_and_keeps_secrets_out_of_argv(self):
        root, handle = self.capture()
        observed = []

        def extract(archive, destination, **kwargs):
            (destination/'scripts').mkdir(exist_ok=True)
            shutil.copyfile(ROOT/'scripts/aws_atmos_pilot.py',destination/'scripts/aws_atmos_pilot.py')

        def launch(command, log, callback, *, env, cwd):
            self.assertEqual(env['BALAG_MASTER_ATMOS_UPLOAD'],'1')
            self.assertNotIn('synthetic-unit-only',repr(command))
            self.assertTrue(any(a == 'run' and str(b).endswith('scripts/modal_master_programme.py')
                                for a,b in zip(command,command[1:])))
            self.close_return(root,handle)
            observed.append(command)
            return 0

        keys = {k:'synthetic-unit-only' for k in ('AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN')}
        with patch.dict(os.environ,{**keys,'XDG_CACHE_HOME':str(self.root/'locks')}), \
                patch('scripts.expanded_transport.extract_source',side_effect=extract), \
                patch.object(remote.controller,'_launch',side_effect=launch):
            self.assertTrue(remote.run(root,expected_id=handle['id'])['complete'])
        self.assertEqual(len(observed),1)
        self.assertEqual(sum(r['us_cents'] for r in json.loads(self.budget.read_text())['reservations'].values()),200)

    def official_fixture(self, *binding):
        from test_programme_atmos_encoding_source import fixture
        from scripts.programme_atmos_encoding import request as encoding_request
        self.spec, upload = fixture(*binding)
        root, handle = self.capture()
        request, uri = encoding_request(self.spec,upload)
        official = {'contract':'saved-master-official-atmos-v1','request_id':self.spec['id'],
            'programme_id':handle['programme_id'],'status':'COMPLETE','output_uri':uri,
            'source_content_sha256':upload['objects']['source']['file']['sha256'],
            'original_frames':self.spec['expected']['selection'],
            'job':{'request_token':request['ClientRequestToken'],'job_id':'owned-job'}}
        value = {'contract':'master-programme-atmos-upload-result-v1','programme_id':handle['programme_id'],
            'source_commit':handle['source_commit'],'source_restore':'not_started',
            'master_processing':'not_started','upload':upload,'official_atmos':jobs._seal(official,'id')}
        media = root/uri.rsplit('/',1)[1]
        media.write_bytes(b'Synthetic final-file transport fixture, not encoded media')
        value['official_media'] = {'file':media.name,**jobs._hash_file(media)}
        return root, handle, value, media

    def test_official_return_requires_the_exact_output_source_and_original_clock(self):
        root, handle, value, media = self.official_fixture()
        official = jobs._unseal(value['official_atmos'],'id')
        official = {k:v for k,v in official.items() if k!='id'}
        path = root/'result.json'
        path.write_text(json.dumps(value))
        self.assertEqual(remote._validate_result(path,handle),value)
        for field, wrong in (('output_uri','s3://foreign/output.mp4'),
                              ('source_content_sha256','0'*64),('original_frames',[1,2])):
            with self.subTest(field=field):
                changed = {**value,'official_atmos':jobs._seal({**official,field:wrong},'id')}
                path.write_text(json.dumps(changed))
                with self.assertRaisesRegex(BalagError,'official encoding differs'):
                    remote._validate_result(path,handle)

    def test_official_received_archive_recovers_and_inspects_without_a_duplicate_mp4(self):
        from scripts.qualification_transport import pack
        root, handle, value, media = self.official_fixture("c"*64, 48001)
        output = self.root/'official-return'
        output.mkdir()
        shutil.move(media,output/media.name)
        (output/'attempt.json').write_text(json.dumps(value))
        pack(output,root/'attempt-001-return.tar.gz',handle['source_commit'])
        shutil.rmtree(output)
        remote._save(root,'attempt-001.json',seal({'contract':'master-export-attempt-v1',
            'handle_id':handle['id'],'index':1,'state':'uncertain','controller':None,'child':None,
            'dispatch_started_at':'synthetic interrupted official export'}))
        self.budget.unlink()
        with patch.dict(os.environ,{'XDG_CACHE_HOME':str(self.root/'locks')},clear=True), \
                patch.object(remote.controller,'_observe',side_effect=AssertionError('No provider query')), \
                patch.object(remote.controller,'_launch',side_effect=AssertionError('No new dispatch')):
            status = remote.run(root,expected_id=handle['id'])
            self.assertTrue(status['complete'])
            self.assertEqual(status['return_archive'],str(root/'attempt-001-return.tar.gz'))
            self.assertEqual(status['official_media'],value['official_media'])
            self.assertTrue(remote.inspect(root,expected_id=handle['id'])['complete'])
            self.assertTrue(remote.run(root,expected_id=handle['id'])['complete'])
            target = self.root / "published"
            delivery = remote.extract_atmos(root, target, expected_id=handle["id"])
            self.assertEqual(list(target.iterdir()), [Path(delivery["media_path"])])
            self.assertEqual(jobs._hash_file(target/media.name)["sha256"], value["official_media"]["sha256"])
            with self.assertRaises(BalagError):
                remote.extract_atmos(root, target, expected_id=handle["id"])
            record = root/'attempt-001.json'
            original = json.loads(record.read_text())
            body = {k:v for k,v in original.items() if k not in ('id','result_digest')}
            remote._save(root,record.name,seal(body))
            # Old completion metadata can still authenticate the actual archive.
            self.assertTrue(remote.inspect(root,expected_id=handle['id'])['complete'])
            remote._save(root,record.name,original)
            cached = root/'attempt-001-result.json'
            cached.write_text(json.dumps({**value,'scope':'changed cached metadata'}))
            with self.assertRaisesRegex(BalagError,'result metadata changed'):
                remote.inspect(root,expected_id=handle['id'])
            cached.write_text(json.dumps(value))
            archive = root/'attempt-001-return.tar.gz'
            before = archive.stat()
            raw = archive.read_bytes()
            archive.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
            os.utime(archive,ns=(before.st_atime_ns,before.st_mtime_ns))
            with self.assertRaisesRegex(BalagError,'export archive changed'):
                remote.inspect(root,expected_id=handle['id'])
        self.assertFalse(media.exists())
