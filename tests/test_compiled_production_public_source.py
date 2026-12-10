"""Public compiled input/native context/saved-master controls, without DSP."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs, master_programme as programme, production_graph_remote as remote
from balag import render_compile_input as bootstrap, render_engine as engine
from balag import compiled_programme
from balag.cli import parser, dispatch
from balag.errors import BalagError
from balag.project import digest
from balag.render_compile import source
from balag.spatial_master_stage import seal


class NativeEngineTests(unittest.TestCase):
    def test_spatial_matrix_auditor_checks_exact_nodes_instead_of_source_only_counts(self):
        from scripts.window_pool_probe import check_spatial_matrix_cache_outcomes

        kick = {'raw/kick', 'insert/kick', 'send/kick/room', 'contribution/track/kick'}
        source = kick | {'raw/harmony', 'insert/harmony', 'send/harmony/room',
            'contribution/track/harmony', 'bus-input/room', 'return-fx/room', 'contribution/bus/room'}
        spatial = {f'{kind}/{index}' for kind in ('field', 'master') for index in range(3)}
        nodes = source | spatial
        cases = {'cold': nodes, 'warm': set(), 'fader': spatial | {'contribution/bus/room'},
                 'scene': spatial, 'patch': nodes-kick}
        for case, missed in cases.items():
            outcomes = {name: 'miss' if name in missed else 'hit' for name in nodes}
            check_spatial_matrix_cache_outcomes(case, outcomes)
            for name in nodes:
                invalid = {**outcomes, name: 'hit' if outcomes[name] == 'miss' else 'miss'}
                with self.assertRaises(AssertionError):
                    check_spatial_matrix_cache_outcomes(case, invalid)
        with self.assertRaises(AssertionError):
            check_spatial_matrix_cache_outcomes('warm', {name: 'hit' for name in source})
        with self.assertRaises(AssertionError):
            check_spatial_matrix_cache_outcomes('warm', {name: 'unknown' for name in nodes})

    def test_closed_archive_evidence_does_not_invent_or_require_provider_termination(self):
        from scripts.window_pool_probe import compiled_provider_evidence

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            provider = {'app_id': 'ap-' + 'a'*22, 'commit': '1'*40}
            (root/'provider.json').write_text(json.dumps(provider))
            self.assertEqual(compiled_provider_evidence(root), (provider, None))
            stopped = {'app_id': provider['app_id'], 'state': 'stopped'}
            path = root/'provider-stopped.json'
            path.write_text(json.dumps(stopped))
            self.assertEqual(compiled_provider_evidence(root), (provider, stopped))
            for invalid in ({**stopped, 'state': 'ephemeral'}, {**stopped, 'app_id': 'other'}):
                path.write_text(json.dumps(invalid))
                with self.assertRaises(AssertionError):
                    compiled_provider_evidence(root)
            path.unlink()
            path.symlink_to(root/'missing')
            with self.assertRaises(BalagError):
                compiled_provider_evidence(root)

    def test_authored_assets_are_verified_and_derived_caches_stay_in_private_scratch(self):
        from balag.authoring import _publish_new
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "shared"
            source.mkdir()
            (source / "sample.bin").write_bytes(b"owned-input")
            inventory = {"sample.bin": jobs._hash_file(source / "sample.bin")}
            target = engine.materialize_assets(source, inventory, root / "private/assets")
            self.assertEqual(jobs._hash_file(target / "sample.bin"), inventory["sample.bin"])
            derived = target / ".balag-cache"
            derived.mkdir()
            stage = derived / "derived-table"
            stage.mkdir()
            (stage / "table.bin").write_bytes(b"derived-recipe-bytes")
            _publish_new(stage, derived / "table")
            self.assertEqual({p.name for p in source.iterdir()}, {"sample.bin"})
            (source / "sample.bin").write_bytes(b"changed-input")
            with self.assertRaisesRegex(BalagError, "immutable input witness"):
                engine.materialize_assets(source, inventory, root / "failed/assets")
            self.assertFalse((root / "failed/assets").exists())

    def test_engine_is_bound_to_actual_bytes_and_refuses_unregistered_members(self):
        with tempfile.TemporaryDirectory() as folder:
            key = engine.publish(folder, b"owned-engine", "1"*40, "2"*64)
            root = Path(folder) / "compiled-engines" / key
            self.assertEqual(engine.read(root, expected_id=key)["native"], None)
            self.assertEqual(engine.publish(folder, b"owned-engine", "1"*40, "2"*64), key)
            (root / "native").mkdir()
            with self.assertRaisesRegex(BalagError, "Unregistered"):
                engine.read(root, expected_id=key)
            (root / "native").rmdir()
            (root / "engine.tar.gz").write_bytes(b"changed-engine")
            with self.assertRaisesRegex(BalagError, "binding differs"):
                engine.read(root, expected_id=key)

    def test_native_activation_is_once_and_context_is_correct_across_method_threads(self):
        active, entered = ContextVar("compiled-native-test", default=None), []

        @contextmanager
        def binding(directory, **kwargs):
            entered.append(directory)
            token = active.set("owned-native")
            try:
                yield
            finally:
                active.reset(token)

        with patch("balag.circuit_runtime.binding", binding):
            runtime = engine.NativeRuntime(Path("owned-native"))
            runtime.__enter__()
            self.assertIsNone(active.get())
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: runtime.run(active.get), range(4)))
                pool.submit(runtime.__exit__, None, None, None).result()
            self.assertEqual(results, ["owned-native"]*4)
            self.assertEqual(entered, [Path("owned-native")])
            self.assertIsNone(active.get())


class CompiledInputTests(unittest.TestCase):
    def setUp(self):
        from test_production_graph_remote_source import RemoteGraphTests
        self.fixture = RemoteGraphTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root

    def create(self, workers=None):
        f = self.fixture
        with patch.object(remote.controller, "_committed", return_value="1"*40), patch.object(
                remote, "_package", side_effect=f.package):
            return dispatch(parser().parse_args(["production", "graph-create", str(f.fixture.folder),
                "--session-id", f.fixture.session_id, "--source-job", str(f.fixture.job),
                "--compiled", "--output", str(self.root / "compiled-handle"), "--json",
                *(["--workers", str(workers)] if workers is not None else [])]))

    def test_explicit_controller_capture_is_separate_and_reauthenticates_its_bytes(self):
        self.create()
        root = self.root/'compiled-handle'
        original = (root/'engine.tar.gz').read_bytes()
        with patch.object(remote, '_package', side_effect=self.fixture.package):
            target, fact = remote._repair_controller(root, '2'*40)
        self.assertEqual((root/'engine.tar.gz').read_bytes(), original)
        self.assertEqual(jobs._hash_file(target/'engine.tar.gz'), fact)
        (target/'engine.tar.gz').write_bytes(b'changed')
        with patch.object(remote, '_package', side_effect=AssertionError('No silent recapture')):
            with self.assertRaisesRegex(BalagError, 'controller bytes changed'):
                remote._repair_controller(root, '2'*40)

    def test_controller_repair_launch_preserves_music_engine_and_records_exact_driver(self):
        status = self.create()
        root = self.root/'compiled-handle'
        original = (root/'engine.tar.gz').read_bytes()
        captured = {}
        def extract(raw, target, *, expected_commit):
            captured.update(archive=raw, directory=target, commit=expected_commit)
        def launch(command, log, persist, *, env, cwd):
            captured.update(command=command, env=env, cwd=cwd)
            raise OSError('controlled launcher interruption')
        with patch.object(remote, '_package', side_effect=self.fixture.package), \
                patch('scripts.expanded_transport.extract_source', side_effect=extract), \
                patch.object(remote.controller, '_launch', side_effect=launch):
            with self.assertRaisesRegex(OSError, 'controlled launcher'):
                dispatch(parser().parse_args(['production','graph-run',str(root),'--handle-id',
                    status['handle_id'],'--controller-commit','2'*40,'--json']))
        self.assertEqual((root/'engine.tar.gz').read_bytes(), original)
        self.assertEqual(captured['commit'], '2'*40)
        self.assertEqual(captured['cwd'], root/('controller-'+'2'*40)/'engine')
        self.assertEqual(captured['env']['BALAG_GRAPH_INPUT'], str(root/'input'))
        self.assertEqual(captured['command'][-2:], ['--controller-commit','2'*40])
        attempt = jobs._unseal(json.loads((root/'attempt-001.json').read_text()), 'id')
        self.assertEqual(attempt['controller_commit'], '2'*40)
        self.assertEqual(attempt['controller_engine'], jobs._hash_file(root/('controller-'+'2'*40)/'engine.tar.gz'))
        self.assertEqual(attempt['state'], 'uncertain')
        self.assertIn('2'*40, remote.inspect(root, expected_id=status['handle_id'])['resume_command'])

    def test_controller_repair_cannot_capture_or_launch_over_a_live_or_unknown_provider(self):
        from balag.processed_session_wire import save

        status = self.create()
        root = self.root/'compiled-handle'
        save(root,'attempt-001.json',seal({'contract':remote.ATTEMPT,'index':1,
            'handle_id':status['handle_id'],'state':'uncertain','dispatch_started_at':'owned',
            'finished_at':'owned'}))
        save(root,'attempt-001-provider.json',seal({'handle_id':status['handle_id'],
            'attempt_index':1,'app_id':'ap-'+'a'*22}))
        for state in ('ephemeral','stopping...','unknown'):
            with patch.object(remote.controller,'_observe',return_value={'state':state}), \
                    patch.object(remote,'_repair_controller',side_effect=AssertionError('No capture before stop')):
                with self.assertRaisesRegex(BalagError,'live or unknown'):
                    remote.run(root,expected_id=status['handle_id'],controller_commit='2'*40)
        self.assertFalse((root/'attempt-002.json').exists())

    def test_repaired_return_must_match_the_recorded_controller(self):
        status = self.create()
        root, bound = remote._read(self.root/'compiled-handle', status['handle_id'])
        result = seal({'contract':remote.RESULT,'handle_id':bound['id'],'dispatch_id':bound['dispatch_id'],
            **{k:bound['request'][k] for k in ('session_id','intent_id','source_commit')},
            'complete':True,'render_mode':'compiled','workers':8,
            'programme':{'programme_id':'a'*64},'controller_commit':'2'*40})
        path = self.root/'returned.json'
        path.write_text(json.dumps(result))
        def received(_root, _attempt, _commit, validate):
            return {'bytes':1,'sha256':'0'*64}, validate(path)
        with patch.object(remote.exports,'_closed_return',side_effect=received):
            with self.assertRaisesRegex(BalagError,'controller repair'):
                remote._result_from_archive(root,bound,{'index':1,'controller_commit':'3'*40})

    def test_capture_excludes_old_audio_and_restores_one_exact_unrendered_input(self):
        status = self.create()
        handle = self.root / "compiled-handle"
        _, bound = remote._read(handle, status["handle_id"], verify_input=True)
        self.assertEqual(bound["contract"], remote.COMPILED)
        self.assertEqual(status["render_mode"], "compiled")
        self.assertEqual(status["workers"], 8)
        self.assertEqual(bound["workers"], 8)
        inputs = handle / "input"
        self.assertEqual({p.name for p in inputs.iterdir()}, {"dispatch.json", "intent.json", "source.tar.gz"})
        shutil.rmtree(self.fixture.fixture.folder)
        _, intent, request = bootstrap.restore(inputs, self.root / "restored", expected_dispatch_id=bound["dispatch_id"])
        self.assertEqual(request["source_id"], intent["source_id"])
        self.assertFalse(jobs.status(self.root / "restored/job")["verified_stages"])
        self.assertEqual(request["selection"]["gain_backend"], "streaming")

    def test_worker_limit_is_frozen_and_historical_handles_keep_three(self):
        status = self.create(workers=4)
        handle = self.root / "compiled-handle"
        _, bound = remote._read(handle, status["handle_id"])
        self.assertEqual(bound["workers"], 4)
        result = seal({"contract": remote.RESULT, "handle_id": bound["id"], "dispatch_id": bound["dispatch_id"],
            **{k: bound["request"][k] for k in ("session_id", "intent_id", "source_commit")},
            "complete": True, "render_mode": "compiled", "programme": {"programme_id": "a"*64}, "workers": 4})
        result_path = self.root / "result.json"
        result_path.write_text(json.dumps(result))
        self.assertEqual(remote.read_result(result_path, bound)["workers"], 4)
        result_path.write_text(json.dumps(seal({**{k: v for k, v in result.items() if k != "id"}, "workers": 8})))
        with self.assertRaisesRegex(BalagError, "differs from its request"):
            remote.read_result(result_path, bound)
        for workers in (0, 9, True):
            changed = seal({**{k: v for k, v in bound.items() if k != "id"}, "workers": workers})
            (handle / "remote.json").write_text(json.dumps(changed))
            with self.subTest(workers=workers), self.assertRaisesRegex(BalagError, "allocation"):
                remote._read(handle, changed["id"])
        legacy = seal({k: v for k, v in bound.items() if k not in ("id", "workers")})
        (handle / "remote.json").write_text(json.dumps(legacy))
        self.assertEqual(remote.inspect(handle, expected_id=legacy["id"])["workers"], 3)

    def test_changed_compiled_input_refuses_before_provider_submission(self):
        status = self.create()
        handle = self.root / "compiled-handle"
        packet = handle / "input/source.tar.gz"
        packet.write_bytes(packet.read_bytes() + b"changed")
        with patch.object(remote.controller, "_launch", side_effect=AssertionError("Provider denied")), self.assertRaisesRegex(
                BalagError, "input bytes changed"):
            remote.run(handle, expected_id=status["handle_id"])

    def test_old_renderer_is_provenance_while_authoring_native_and_gain_remain_exact(self):
        f = self.fixture
        path = f.fixture.job / "request.json"
        old = json.loads(path.read_text())
        old["implementation"]["files_sha256"]["schemas.py"] = "0"*64
        old["implementation"]["identity"] = digest(old["implementation"]["files_sha256"])
        old = jobs._seal({k: v for k, v in old.items() if k != "job_id"}, "job_id")
        path.write_text(json.dumps(old))
        intent = deepcopy(f.fixture.intent)
        intent["source_windows"][0]["job_id"] = old["job_id"]
        window = intent["source_windows"][0]
        intent["source_windows"][0] = seal({k: v for k, v in window.items() if k != "id"})
        intent = seal({k: v for k, v in intent.items() if k != "id"})
        # Owned source-only migration fixture, not a legacy rendered-output receipt.
        config = {"id": f.fixture.session_id}
        with patch.object(bootstrap.session, "_read", return_value=(f.fixture.folder, config, intent, {"id": "2"*64})):
            value = bootstrap.prepare(f.fixture.folder, self.root / "migrated", expected_session_id=f.fixture.session_id,
                handle_id="3"*64, source_commit="1"*40, source_jobs=[f.fixture.job])
        self.assertEqual(value["original_job_id"], old["job_id"])
        self.assertEqual(value["origin_renderer_id"], old["implementation"]["identity"])
        self.assertNotEqual(value["job_id"], old["job_id"])
        _, _, current = bootstrap.restore(self.root / "migrated", self.root / "migration-restore",
                                         expected_dispatch_id=value["id"])
        self.assertEqual(current["source_files_sha256"], old["source_files_sha256"])
        self.assertEqual(current["selection"], old["selection"])
        self.assertEqual(current["implementation"], jobs.implementation_identity())


class CompiledProgrammeTests(unittest.TestCase):
    def setUp(self):
        from test_render_production_source import ProductionTests
        from test_render_calls_source import Backend
        self.fixture = ProductionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        binding = {"backend": Backend().identity(), "contract": "source-only-runtime-test"}
        f.source = source(f.project, backend_identity=Backend().identity(), runtime_id=digest(binding), runtime=binding)
        self.compiled = f.compile()
        self.values, _ = f.run_case("saved", self.compiled)
        self.output = f.root / "programme"
        self.published = self.create(self.output)

    def create(self, output):
        return compiled_programme.create(self.compiled, self.values, self.fixture.storage, output,
            session_id="a"*64, intent_id="b"*64, selection=[512, 1536])

    def rewrite(self, value):
        previous = None
        for row in value["chunks"]:
            record = row["producer"]
            record["predecessor_id"] = None if previous is None else previous["id"]
            row["producer"] = seal({k: v for k, v in record.items() if k != "id"})
            previous = row["producer"]
        value = seal({k: v for k, v in value.items() if k != "id"})
        (self.output / "programme.json").write_text(json.dumps(value))
        return value["id"]

    def test_standalone_compiled_programme_keeps_stable_content_id_and_existing_cache_reader(self):
        from scripts.master_programme_export_child import cached_programme
        key = self.published["programme_id"]
        self.assertEqual(self.create(self.fixture.root / "programme-copy")["programme_id"], key)
        value = programme.read(self.output, expected_id=key)
        self.assertEqual(value["contract"], "master-programme-v2")
        self.assertNotIn("receipt", value["chunks"][0])
        cache = self.fixture.root / "durable-programmes"
        target, hit = cached_programme(cache, key, self.output)
        self.assertFalse(hit)
        shutil.rmtree(self.fixture.storage)
        shutil.rmtree(self.output)
        self.assertTrue(cached_programme(cache, key)[1])
        self.assertEqual(programme.read(target, expected_id=key), value)

    def test_valid_but_discontinuous_state_or_missing_history_cannot_be_resealed_as_complete(self):
        value = programme.read(self.output, expected_id=self.published["programme_id"])
        changed = deepcopy(value)
        state = changed["chunks"][1]["producer"]["state_in"]
        state["envelope"] = .1
        state["id"] = digest({k: v for k, v in state.items() if k != "id"})
        key = self.rewrite(changed)
        with self.assertRaisesRegex(BalagError, "discontinuous"):
            programme.read(self.output, expected_id=key)
        changed = deepcopy(value)
        changed["chunks"].pop()
        key = self.rewrite(changed)
        with self.assertRaisesRegex(BalagError, "every original-zero"):
            programme.read(self.output, expected_id=key)

    def test_matching_content_hash_does_not_excuse_a_foreign_multichannel_header(self):
        value = programme.read(self.output, expected_id=self.published["programme_id"])
        path = self.output / value["chunks"][0]["file"]
        raw = bytearray(path.read_bytes())
        raw[40] ^= 1
        path.write_bytes(raw)
        value["chunks"][0]["producer"]["pcm"] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        key = self.rewrite(value)
        with self.assertRaisesRegex(BalagError, "header differs"):
            programme.read(self.output, expected_id=key)
