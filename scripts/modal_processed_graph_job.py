"""Bounded Modal graph adapter; private attempts, one canonical coordinator."""

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import uuid

import modal

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from scripts.modal_circuit_probe import worker  # noqa:E402
from scripts.processed_remote_setup import setup, bind_coordinator  # noqa:E402
from scripts.ci_stream import run_checked  # noqa:E402
from scripts.expanded_transport import committed_source, receive_pack, stream_pack  # noqa:E402
from scripts.qualification_transport import pack, unpack  # noqa:E402
from scripts import compiled_worker_attempt as worker_attempts  # noqa:E402

if os.environ.get("BALAG_GRAPH_INPUT") and modal.is_local():
    from scripts.honey_modal_upload import configure
    configure()  # Before App initialization/mount upload, not inside main.

app = modal.App("balag-processed-graph")
volume = modal.Volume.from_name("balag-render-artifacts-v1", create_if_missing=True, version=2)
owners = modal.Dict.from_name("balag-render-owners-v1", create_if_missing=True)
image = worker.add_local_python_source(
    "scripts.expanded_transport",
    "scripts.qualification_transport",
    "scripts.modal_circuit_probe",
    "scripts.processed_remote_setup",
    "scripts.ci_stream",
    "scripts.synthesis_limits",
    "scripts.compiled_worker_attempt",
)
if os.environ.get("BALAG_GRAPH_INPUT"):
    image = image.add_local_dir(
        os.environ["BALAG_GRAPH_INPUT"], remote_path="/graph-input", copy=False
    )

STAGE = re.compile(r"(?:source-[a-f0-9]{64}|(?:field|master|receiver)-[0-9]{1,3})\Z")


def task_path(graph_key, stage, slot):
    if (
        re.fullmatch(r"[a-f0-9]{64}-[a-f0-9]{40}(?:-[a-f0-9]{64})?", graph_key) is None
        or STAGE.fullmatch(stage) is None
        or re.fullmatch("[a-f0-9]{32}", slot) is None
    ):
        raise ValueError("Invalid private graph task locator")
    return Path("/artifacts").resolve(strict=True) / "graphs" / graph_key / "tasks" / stage / slot


@app.function(
    image=image, volumes={"/artifacts": volume}, memory=3072, cpu=2, timeout=3600, max_containers=3
)
def component_job(archive, commit, graph_key, stage, slot, task_id):
    volume.reload()
    storage = task_path(graph_key, stage, slot)
    with tempfile.TemporaryDirectory(prefix="graph-component-") as folder:
        root = Path(folder)
        env, _ = setup(root, archive, commit)
        code = """import sys,json,shutil
from pathlib import Path
sys.path[:0]=[str(Path.cwd()/'wheel-build/installed'),str(Path.cwd())]
import balag
assert Path(balag.__file__).parent==Path.cwd()/'wheel-build/installed/balag'
from balag import processed_graph_component as component
from balag import jobs
inputs=Path(sys.argv[1]);output=Path(sys.argv[2]);task_id=sys.argv[3]
value=component.execute(inputs,Path.cwd()/'result',expected_id=task_id,cache_directory=sys.argv[4])
output.mkdir()
for name in ('packet.tar.gz','result.json'):
 with (output/name).open('xb') as target:
  jobs._hash_file(Path.cwd()/'result'/name,copy_to=target,maximum=512*1024**2)
component.read_result(output,expected_task_id=task_id,expected_result_id=value['id'],expected_commit=sys.argv[5])
"""
        started = time.time_ns()
        run_checked(
            [
                "nice",
                "-n",
                "10",
                "uv",
                "run",
                "python",
                "-I",
                "-c",
                code,
                str(storage / "input"),
                str(storage / "output"),
                task_id,
                str(Path("/artifacts").resolve() / "renderer-stages"),
                commit,
            ],
            cwd=root,
            env=env,
            phase="graph-component",
            timeout=3000,
        )
        result = json.loads((storage / "output/result.json").read_text())
        event = {
            "stage": stage,
            "slot": slot,
            "task_id": task_id,
            "result_id": result["id"],
            "source_commit": commit,
            "provider_task_id": os.environ.get("MODAL_TASK_ID", "missing"),
            "started_utc_ns": started,
            "finished_utc_ns": time.time_ns(),
        }
        with (storage / "event.json").open("x") as stream:
            json.dump(event, stream)
        volume.commit()
        return event


class Adapter:
    """One coordinator admits returned capsules; SDK waits use three small threads."""

    def __init__(self, archive, commit, session_id, *, request_id=None):
        self.archive, self.commit, self.session_id = archive, commit, session_id
        self.graph_key = session_id + "-" + commit
        if request_id is not None:
            if re.fullmatch("[a-f0-9]{64}", request_id) is None:
                raise ValueError("Graph recovery requires an exact immutable request ID")
            self.graph_key += "-" + request_id
        self.calls = {}
        self.futures = {}
        self.finished = {}
        self.requests = {}
        self.events = []
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.sequence = 0
        self.attempt = uuid.uuid4().hex
        self.base = Path("/artifacts").resolve() / "graphs" / self.graph_key
        (self.base / "checkpoints" / self.attempt).mkdir(parents=True)

    def submit(self, node, *, root, config, intent, dependencies):
        from balag.processed_graph_component import capture

        slot = uuid.uuid4().hex
        storage = task_path(self.graph_key, node["key"], slot)
        storage.mkdir(parents=True)
        task = capture(root, node, storage / "input", expected_session_id=config["id"])
        volume.commit()
        self.requests[node["key"]] = {"slot": slot, "task_id": task["id"]}
        call = component_job.spawn(
            self.archive, self.commit, self.graph_key, node["key"], slot, task["id"]
        )
        self.calls[node["key"]] = call
        self.futures[node["key"]] = self.pool.submit(call.get, timeout=3660)
        self.events.append(
            {
                "event": "submitted",
                "stage": node["key"],
                "call_id": call.object_id,
                "task_id": task["id"],
                "slot": slot,
                "utc_ns": time.time_ns(),
            }
        )
        return call.object_id

    def wait(self, active):
        from balag.processed_graph_component import read_result

        if set(active) != set(self.futures) or any(
            active[k] != self.calls[k].object_id for k in active
        ):
            raise ValueError("Graph SDK calls differ from coordinator active stages")
        done, _ = wait([self.futures[k] for k in active], return_when=FIRST_COMPLETED)
        key = next(k for k in active if self.futures[k] in done)
        event = self.futures.pop(key).result()
        if (
            event["stage"] != key
            or event["source_commit"] != self.commit
            or any(event[k] != self.requests[key][k] for k in ("slot", "task_id"))
        ):
            raise ValueError("Foreign graph component response")
        volume.reload()
        result = read_result(
            task_path(self.graph_key, key, event["slot"]) / "output",
            expected_task_id=event["task_id"],
            expected_result_id=event["result_id"],
            expected_commit=self.commit,
        )
        self.finished[key] = event
        self.events.append({"event": "received", "stage": key, "utc_ns": time.time_ns()})
        del self.calls[key]
        return key, result

    def recover(self, *, root, config, intent):
        from balag import spatial_processed_session as session
        from balag import processed_graph_component as component
        from balag.bounded_io import read_json

        for key, kind, item in session._specs(intent):
            _, _, _, state = session._read(root, config["id"])
            if key in state["packets"]:
                continue
            node = {
                "key": key,
                "kind": kind,
                "item": item,
                "dependencies": session._dependencies(intent, kind, item),
            }
            parent = self.base / "tasks" / key
            candidates = sorted(parent.glob("*/event.json")) if parent.exists() else []
            if len(candidates) > 16:
                raise ValueError("Graph stage retains at most16private attempts")
            recovered = []
            for path in candidates:
                event = read_json(path, 65536)
                if event.get("source_commit") != self.commit or event.get("stage") != key:
                    continue
                storage = task_path(self.graph_key, key, event["slot"])
                if storage != path.parent:
                    raise ValueError("Foreign graph recovery locator")
                task = read_json(storage / "input/task.json", component.MAX_META)
                if not component.matches(task, node, config, intent, state["packets"]):
                    continue
                component.read_task(storage / "input", expected_id=event["task_id"])
                result = component.read_result(
                    storage / "output",
                    expected_task_id=event["task_id"],
                    expected_result_id=event["result_id"],
                    expected_commit=self.commit,
                )
                recovered.append((event, result))
            if len({r["sha256"] for _, r in recovered}) > 1:
                raise ValueError(
                    "Ambiguous closed graph attempts; preserve and inspect before adoption"
                )
            if recovered:
                event, result = recovered[0]
                self.finished[key] = event
                self.events.append({"event": "recovered", "stage": key, "utc_ns": time.time_ns()})
                yield key, result

    def checkpoint(self, state):
        value = {
            **state,
            "session_id": self.session_id,
            "source_commit": self.commit,
            "attempt": self.attempt,
            "sequence": self.sequence,
            "utc_ns": time.time_ns(),
            "admitted": {k: self.finished[k] for k in state["completed"] if k in self.finished},
            "requests": {
                k: self.requests[k]
                for k in (*state["active"], state["dispatching"])
                if k in self.requests
            },
        }
        path = self.base / "checkpoints" / self.attempt / (str(self.sequence).zfill(6) + ".json")
        with path.open("x") as stream:
            json.dump(value, stream)
        self.sequence += 1
        volume.commit()
        print(
            "GRAPH_PROGRESS="
            + json.dumps(
                {k: value[k] for k in ("sequence", "outcome", "dispatching", "completed", "active")}
            ),
            flush=True,
        )

    def close(self, *, failed=False):
        if failed:
            for call in self.calls.values():
                call.cancel()  # Owned tasks only; no redispatch follows cancellation.
        self.pool.shutdown(wait=True, cancel_futures=failed)


@app.cls(image=image, volumes={"/artifacts": volume}, memory=3072, cpu=2,
         timeout=900, max_containers=8, scaledown_window=120)
class CompiledWorker:
    """Install one pinned engine per warm container, then execute compiled calls."""
    engine_id: str = modal.parameter()

    @modal.enter()
    def start(self):
        import hashlib

        if re.fullmatch("[a-f0-9]{64}", self.engine_id) is None:
            raise ValueError("Invalid pinned compiled engine")
        volume.reload()
        engine_root = Path("/artifacts").resolve() / "compiled-engines" / self.engine_id
        request = json.loads((engine_root / "request.json").read_text())
        body = {k: v for k, v in request.items() if k != "id"}
        expected = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        if request.get("id") != self.engine_id or expected != self.engine_id:
            raise ValueError("Compiled worker received a foreign immutable request")
        archive = (engine_root / "engine.tar.gz").read_bytes()
        if len(archive) > 32*1024**2 or {"bytes": len(archive), "sha256": hashlib.sha256(archive).hexdigest()} != request["engine"]:
            raise ValueError("Compiled worker engine differs from its request")
        self.temporary = tempfile.TemporaryDirectory(prefix="compiled-warm-runtime-")
        self.root = Path(self.temporary.name)
        started = time.monotonic()
        env, self.wheel = setup(self.root, archive, request["source_commit"])
        bind_coordinator(self.root, env)
        from balag.render_engine import NativeRuntime, read as read_engine
        if request.get("contract") == "compiled-engine-v2":
            read_engine(engine_root, expected_id=self.engine_id)
        self.native_runtime = NativeRuntime(engine_root / "native" if request.get("native") else None,
                                            parent=self.root)
        self.native_runtime.__enter__()
        from balag.backends.supercollider import SuperCollider
        from balag.bus_render import _ffmpeg_version
        from balag.project import digest
        from balag.render_compile import runtime_binding

        self.backend = SuperCollider()
        self.runtime = self.native_runtime.run(lambda: digest(runtime_binding(self.backend.identity(), _ffmpeg_version())))
        if self.runtime != request["runtime_id"]:
            raise ValueError("Actual compiled worker backend/runtime differs from its linked plan")
        self.plans = {}
        self.asset_roots = {}
        self.bootstrap_seconds = time.monotonic() - started

    @modal.method()
    def ready(self, barrier: str = "", slots: int = 1):
        waited = time.monotonic()
        if barrier:
            if re.fullmatch("[a-f0-9]{32}", barrier) is None or type(slots) is not int or not 1 <= slots <= 8:
                raise ValueError("Invalid bounded worker-readiness barrier")
            prefix = "compiled-ready:" + barrier + ":"
            task_id = os.environ.get("MODAL_TASK_ID", "missing")
            claimed = False
            for index in range(slots):
                if owners.get(prefix + str(index)) == task_id or owners.put(prefix + str(index), task_id, skip_if_exists=True):
                    claimed = True
                    break
            if not claimed:
                raise ValueError("More workers than the readiness allocation")
            while not all(owners.get(prefix + str(index)) is not None for index in range(slots)):
                if time.monotonic() - waited > 45:
                    raise ValueError("Bounded worker readiness timed out; do not dispatch DSP")
                time.sleep(0.2)
        return {"provider_task_id": os.environ.get("MODAL_TASK_ID", "missing"),
                "bootstrap_seconds": self.bootstrap_seconds, "runtime_id": self.runtime,
                "readiness_wait_seconds": time.monotonic() - waited}

    @modal.method()
    def execute(self, execution, request_id, call_id, slot, task_id, budget_scope=None,
                task_document=None, wave_id=None):
        from balag import render_calls as calls

        if (re.fullmatch("[a-f0-9]{32}", execution) is None or re.fullmatch("[a-f0-9]{64}", request_id) is None
                or re.fullmatch("call:[0-9]{1,4}", call_id) is None
                or re.fullmatch("[a-f0-9]{32}", slot) is None):
            raise ValueError("Invalid compiled-call locator")
        volume.reload()
        source = Path("/artifacts").resolve() / "compiled-executions" / execution
        request = calls._sealed(source / "request.json", request_id)
        if request.get("engine_id") != self.engine_id or request["runtime_id"] != self.runtime:
            raise ValueError("Compiled execution differs from this warm engine/runtime")
        plan_id = request["plan_id"]
        if plan_id not in self.plans:
            if len(self.plans) >= 2:
                retired = next(iter(self.plans))
                self.plans.pop(retired)
                if retired in self.asset_roots:
                    shutil.rmtree(self.asset_roots.pop(retired))
            self.plans[plan_id] = calls.read_compiled(source / "compiled", expected_id=plan_id)
        compiled = self.plans[plan_id]
        if plan_id not in self.asset_roots:
            from balag.render_engine import materialize_assets
            self.asset_roots[plan_id] = materialize_assets(source / "assets", request.get("asset_files", {}),
                                                        self.root / "compiled-assets" / plan_id)
        base = source / "calls" / call_id.replace(":", "-") / slot
        wave = None
        if task_document is not None:
            if re.fullmatch('[a-f0-9]{64}', wave_id or '') is None:
                raise ValueError('RPC task requires its durable dispatch wave')
            wave = calls.check_dispatch_wave(owners.get('compiled-dispatch-wave:'+wave_id), task_document,
                expected_id=wave_id, execution=execution, request_id=request_id,
                call_id=call_id, slot=slot, attempt=budget_scope)
            task, call = calls.check_task_document(compiled, task_document, expected_id=task_id)
            if call.id != call_id:
                raise ValueError('RPC task names a foreign physical call')
        else:
            task,call = calls.read_task(compiled,base/'input',expected_id=task_id)
            if call.id != call_id:
                raise ValueError('Filesystem task names a foreign physical call')
        from balag.render_artifact_cache import authenticate_once
        one_pass = authenticate_once()  # Approved one-pass publication within this invocation.
        one_pass.__enter__()
        try:
            return self._execute_call(compiled, base, task, wave, calls, plan_id, call_id, slot, task_id,
                                      budget_scope, wave_id, task_document, worker_attempts)
        finally:
            one_pass.__exit__(None, None, None)

    def _execute_call(self, compiled, base, task, wave, calls, plan_id, call_id, slot, task_id,
                      budget_scope, wave_id, task_document, worker_attempts):
        from unittest.mock import patch
        recovered = worker_attempts.replay(compiled,base,task,wave,calls)
        if recovered is not None:
            physical_attempt,leaf,result,publication = recovered
        else:
            physical_attempt,leaf = worker_attempts.create(base,task,wave,calls)
            with tempfile.TemporaryDirectory(prefix="operation-", dir=self.root) as work:
                with patch("balag.project.load", side_effect=AssertionError("DSP source reload")), patch(
                    "balag.performance15.compile_performance", side_effect=AssertionError("DSP performance recompile")
                ):
                    result = self.native_runtime.run(calls.execute, compiled, leaf / "input", expected_id=task_id,
                        storage=Path("/artifacts").resolve(), output=leaf / "output", work=Path(work) / "scratch",
                        backend=self.backend, runtime_id=self.runtime, asset_root=self.asset_roots[plan_id])
            from balag.render_artifact_cache import publication_budget, Reservations
            if budget_scope is None:
                raise ValueError('Compiled publication requires shared cache byte reservations')
            reservation = Reservations(owners, budget_scope)
            with publication_budget(Path('/artifacts').resolve()/'renderer-stages', reservation.reserve):
                publication = calls.publish_result(compiled, leaf/'output', task_directory=leaf/'input',
                    expected_task_id=task_id, expected_result_id=result['id'], storage=Path('/artifacts').resolve(),
                    asset_root=self.asset_roots[plan_id], owned=True)
        volume.commit()  # Closed result and actual PCM precede its SDK response.
        calls.release_private(leaf/'output', storage=Path('/artifacts').resolve(), expected_result_id=result['id'])
        return {"call_id": call_id, "slot": slot, "task_id": task_id, "result_id": result["id"],
                "worker_attempt":physical_attempt,"replayed":recovered is not None,
                "publication_id": publication['id'],
                **({'wave_id': wave_id, 'result_document': result,
                    'publication_document': publication} if task_document is not None else {}),
                "provider_task_id": result["provider_task_id"],
                "response_provider_task_id":os.environ.get("MODAL_TASK_ID", "missing")}

    @modal.exit()
    def stop(self):
        if hasattr(self, "native_runtime"):
            self.native_runtime.__exit__(None, None, None)
        if hasattr(self, "temporary"):
            self.temporary.cleanup()


def _content(value):
    """Compare causal values by content, allowing immutable locator relocation."""
    return worker_attempts.content(value)


class CompiledAdapter:
    def __init__(self, compiled, base, worker, *, request_id=None, cache_policy=None, warm=None):
        self.compiled, self.base, self.worker = compiled, base, worker
        self.storage = Path("/artifacts").resolve()
        self.request_id, self.cache_policy = request_id, cache_policy
        self.warm = warm
        self.requests, self.active, self.futures, self.events = {}, {}, {}, []
        self.pool = ThreadPoolExecutor(max_workers=8)
        self.attempt = uuid.uuid4().hex
        self.checkpoint_root = base / "checkpoints" / self.attempt
        self.local_metadata = tempfile.TemporaryDirectory(prefix='compiled-coordinator-metadata-')
        self.local_root = Path(self.local_metadata.name)
        self.tasks, self.pending_metadata = {}, []
        self.last_flush = time.monotonic()
        self.coordination = {'dispatch_waves': 0, 'rpc_completions': 0,
                             'progress_commits': 0, 'volume_reloads': 0}
        self.sequence = 0
        self.budget_scope = None

    def location(self, call_id, slot):
        if re.fullmatch("call:[0-9]{1,4}", call_id) is None or re.fullmatch("[a-f0-9]{32}", slot) is None:
            raise ValueError("Invalid compiled result locator")
        return self.base / "calls" / call_id.replace(":", "-") / slot

    def prepare(self, batch, values):
        from balag import jobs
        from balag.render_calls import task_document, save, MAX_META

        if self.budget_scope is None:
            from balag.render_artifact_cache import Reservations
            cache_root = self.storage/'renderer-stages'
            cache_root.mkdir(exist_ok=True)
            used = sum(p.stat().st_size for p in cache_root.rglob('*') if p.is_file())
            Reservations.start(owners, self.attempt, used)
            self.budget_scope = self.attempt
        if self.warm is not None:
            self.warm()
            self.warm = None  # Recovery reaches no provider until real work is missing.
        tasks = {}
        for call in batch:
            slot = uuid.uuid4().hex
            task = task_document(self.compiled, call.id, values, cache_policy=self.cache_policy)
            tasks[call.id] = {'slot': slot, 'task': task}
            self.tasks[call.id] = task
            self.requests[call.id] = {"slot": slot, "task_id": task["id"]}
        wave = jobs._seal({'contract': 'compiled-dispatch-wave-v1', 'attempt': self.attempt,
            'execution': self.base.name, 'request_id': self.request_id, 'tasks': tasks}, 'id')
        if len(json.dumps(wave, allow_nan=False).encode()) > MAX_META:
            raise ValueError('Compiled dispatch wave exceeds16MiB')
        if not owners.put('compiled-dispatch-wave:'+wave['id'], wave, skip_if_exists=True):
            raise ValueError('Compiled dispatch wave already exists; preserve it')
        self.coordination['dispatch_waves'] += 1
        directory = self.local_root/'waves'
        directory.mkdir(exist_ok=True)
        relative = Path('waves')/(wave['id']+'.json')
        save(self.local_root/relative, wave)
        self.pending_metadata.append(relative)
        for call in batch:
            self.requests[call.id]['wave_id'] = wave['id']

    def submit(self, call, values):
        row = self.requests[call.id]
        slot, task_id = row["slot"], row["task_id"]
        remote = self.worker.execute.spawn(self.base.name, self.request_id, call.id, slot, task_id,
            self.budget_scope, self.tasks[call.id], row['wave_id'])
        self.active[call.id] = remote
        self.futures[call.id] = self.pool.submit(remote.get, timeout=960)
        self.events.append({"event": "submitted", "call": call.id, "provider_call_id": remote.object_id,
                            "slot": slot, "task_id": task_id, "utc_ns": time.time_ns()})
        return remote.object_id

    def wait(self, active):
        if set(active) != set(self.active) or any(active[k] != self.active[k].object_id for k in active):
            raise ValueError("Compiled coordinator/provider active calls disagree")
        finished, _ = wait(list(self.futures.values()), return_when=FIRST_COMPLETED)
        key = next(k for k, f in self.futures.items() if f in finished)
        result = self.futures.pop(key).result()
        del self.active[key]
        if result["call_id"] != key or any(result[k] != self.requests[key][k] for k in ("slot", "task_id")):
            raise ValueError("Foreign compiled provider response")
        worker_attempts.directory(self.base,result.get('worker_attempt'))
        if 'wave_id' in self.requests[key]:
            if (result.get('wave_id') != self.requests[key]['wave_id']
                    or 'result_document' not in result or 'publication_document' not in result):
                raise ValueError('Foreign compiled RPC publication envelope')
            self.coordination['rpc_completions'] += 1
        else:
            volume.reload()  # Historical filesystem handoff only.
            self.coordination['volume_reloads'] += 1
        return key, result

    def admit(self, call, result):
        from balag.render_calls import read_result, promote_result, read_published, check_published_documents

        if 'publication_document' in result:
            closed = check_published_documents(self.compiled, self.tasks[call.id], result['result_document'],
                result['publication_document'], expected_task_id=result['task_id'],
                expected_result_id=result['result_id'], expected_publication_id=result['publication_id'])
            row = {k: v for k, v in result.items() if k not in ('result_document', 'publication_document')}
            if 'worker_attempt' in result:
                self.requests[call.id]['worker_attempt'] = result['worker_attempt']
            self.events.append({'event': 'admitted', 'call': call.id, **row, 'utc_ns': time.time_ns()})
            return closed['outputs']
        path = worker_attempts.directory(self.location(call.id,result['slot']),result.get('worker_attempt'))
        if 'publication_id' in result:
            closed = read_published(self.compiled, path/'output', task_directory=path/'input',
                expected_task_id=result['task_id'], expected_result_id=result['result_id'],
                expected_publication_id=result['publication_id'])
            self.events.append({'event': 'admitted', 'call': call.id, **result, 'utc_ns': time.time_ns()})
            return closed['outputs']
        if self.cache_policy is not None:
            outputs = promote_result(self.compiled, path / "output", task_directory=path / "input",
                expected_task_id=result["task_id"], expected_result_id=result["result_id"], storage=self.storage,
                asset_root=self.base / "assets")
            volume.commit()  # Canonical cache publication precedes dependent task capture.
            self.events.append({"event": "admitted", "call": call.id, **result, "utc_ns": time.time_ns()})
            return outputs
        value = read_result(self.compiled, path / "output", task_directory=path / "input",
            expected_task_id=result["task_id"], expected_result_id=result["result_id"], storage=self.storage)
        self.events.append({"event": "admitted", "call": call.id, **result, "utc_ns": time.time_ns()})
        return value["outputs"]

    def recover(self, call, values):
        from balag.render_calls import read_task, read_result, read_published, external_refs, check_dispatch_wave
        from balag.bounded_io import read_json
        from balag.errors import BalagError

        candidates = worker_attempts.closed_results(self.base/'calls'/call.id.replace(':','-'))
        found = []
        for logical_slot, physical_attempt, path in candidates:
            task_dir = path.parent.parent / "input"
            task_id = read_json(task_dir / "task.json", 16*1024**2)["id"]
            task, _ = read_task(self.compiled, task_dir, expected_id=task_id)
            expected = {name: values[name] for name in external_refs(self.compiled, call)}
            if _content(task["inputs"]) != _content(expected):
                continue
            result_id = read_json(path, 16*1024**2)["id"]
            row = {"call_id": call.id, "slot": logical_slot,
                   "task_id": task_id, "result_id": result_id}
            if physical_attempt is not None:
                row['worker_attempt'] = physical_attempt
            wave_path = path.parent.parent/'wave.json'
            if wave_path.exists():
                wave = read_json(wave_path, 16*1024**2)
                check_dispatch_wave(wave, task, expected_id=wave['id'], execution=self.base.name,
                    request_id=self.request_id, call_id=call.id, slot=row['slot'], attempt=wave['attempt'])
                row['wave_id'] = wave['id']
            publication = path.parent.parent/'publication.json'
            if publication.exists():
                row['publication_id'] = read_json(publication, 16*1024**2)['id']
                value = read_published(self.compiled, path.parent, task_directory=task_dir,
                    expected_task_id=task_id, expected_result_id=result_id,
                    expected_publication_id=row['publication_id'])
            else:
                value = read_result(self.compiled, path.parent, task_directory=task_dir,
                    expected_task_id=task_id, expected_result_id=result_id, storage=self.storage)
            found.append((row, value))
        if len({json.dumps(_content(v["outputs"]), sort_keys=True) for _, v in found}) > 1:
            raise BalagError("Conflicting completed compiled results; preserve all attempts")
        if found:
            row, _ = found[0]
            self.requests[call.id] = {k: row[k] for k in ("slot", "task_id")}
            if 'worker_attempt' in row:
                self.requests[call.id]['worker_attempt'] = row['worker_attempt']
            self.events.append({"event": "recovered", "call": call.id, **row})
            return row
        return None

    def checkpoint(self, value):
        from balag.render_calls import save

        relative = Path(str(self.sequence).zfill(6)+'.json')
        save(self.local_root/relative,
             {**value, "requests": self.requests, "utc_ns": time.time_ns()})
        self.pending_metadata.append(relative)
        self.sequence += 1
        print("COMPILED_PROGRESS=" + json.dumps(value), flush=True)
        terminal = value['outcome'] in ('complete', 'recovered_closed_only', 'uncertain')
        if terminal or time.monotonic()-self.last_flush >= 30:
            from balag.render_artifact_cache import publish_closed
            for relative in self.pending_metadata:
                target = self.checkpoint_root/relative
                target.parent.mkdir(parents=True, exist_ok=True)
                raw = (self.local_root/relative).read_bytes()
                if target.exists():
                    if target.read_bytes() != raw:
                        raise ValueError('Conflicting coordinator progress; preserve it')
                else:
                    publish_closed(target, raw)
            volume.commit()
            self.coordination['progress_commits'] += 1
            self.pending_metadata.clear()
            self.last_flush = time.monotonic()
        if value['outcome'] in ('complete', 'recovered_closed_only'):
            volume.reload()  # One final handoff to programme assembly/audit.
            self.coordination['volume_reloads'] += 1

    def close(self, *, failed=False):
        if failed:
            for call in self.active.values():
                call.cancel()
        self.pool.shutdown(wait=True, cancel_futures=failed)
        self.local_metadata.cleanup()


def register_compiled_engine(storage, archive, commit, runtime_id, *, native_directory=None):
    from balag.render_engine import publish
    return publish(storage, archive, commit, runtime_id, native_directory=native_directory)


@app.function(image=image, volumes={"/artifacts": volume}, memory=3072, cpu=2,
              timeout=1800, max_containers=1, single_use_containers=True)
def compiled_fixture_graph(archive, commit, ownership, execution="", request_id="", cache_case="off", spatial=False, matrix_nonce=None):
    """Existing fixture, actual compiled calls and fresh-coordinator recovery."""
    if owners.get(f"render-owner:{ownership['epoch']:06d}") != ownership:
        raise ValueError("Compiled coordinator has no matching render ownership")
    volume.reload()
    storage = Path("/artifacts").resolve()
    with tempfile.TemporaryDirectory(prefix="compiled-coordinator-") as folder:
        root = Path(folder)
        env, wheel = setup(root, archive, commit)
        bind_coordinator(root, env)
        from balag import jobs, render_calls as calls
        from balag.backends.supercollider import SuperCollider
        from balag.bus_render import _ffmpeg_version
        from balag.project import Project, digest, load
        from balag.render import render
        from balag.render_compile import source, runtime_binding
        from balag.render_call_graph import drive
        from scripts.window_pool_probe import compare_compiled_contributions, deny_processing

        recovered_run = bool(execution)
        if not recovered_run:
            execution = uuid.uuid4().hex
            base = storage / "compiled-executions" / execution
            base.mkdir(parents=True)
            project = load(root / "examples/spatial-processed-output-study")
            if matrix_nonce is not None:
                from scripts.window_pool_probe import compiled_cache_matrix_source
                if not spatial:
                    raise ValueError('Isolated matrix inputs require spatial qualification')
                project = compiled_cache_matrix_source(project.root, root/'matrix-source', cache_case, matrix_nonce)
            elif cache_case == "fader":
                project.config["buses"][0]["gain_db"] += 3
            elif cache_case == "patch":
                project.instruments["held"]["nodes"][0]["op"] = "saw"
            elif cache_case not in ("off", "cold", "warm", "spatial"):
                raise ValueError("Unknown compiled cache control case")
            backend = SuperCollider()
            binding = runtime_binding(backend.identity(), _ffmpeg_version())
            runtime = digest(binding)
            engine_id = register_compiled_engine(storage, archive, commit, runtime)
            compiled = source(project, backend_identity=backend.identity(), runtime_id=runtime, runtime=binding)
            if spatial:
                if matrix_nonce is None and cache_case not in ("cold", "off", "spatial"):
                    raise ValueError("Spatial qualification initially requires one cold reference control")
                from scripts.window_pool_probe import compiled_spatial_reference
                from balag.render_production_compile import production
                from balag.spatial_master import immersive_profile

                scene_override = None
                if cache_case == 'scene':
                    scene_override = json.loads((root/'experiments/spatial-processed-routing-v1/scene.json').read_text())
                    scene_override['sources'][1]['position_m'][1] = -2
                reference, scene = compiled_spatial_reference(root, project, base, scene_override)
                compiled = production(compiled, scene, master_profile=immersive_profile(),
                                      checkpoint_frames=96000, until_frame=288000)
            calls.write_compiled(compiled, base / "compiled")
            if spatial:
                pass  # The genuine ordinary source/field/master reference is already closed.
            elif cache_case == "warm":
                reference_root = storage / "compiled-reference-controls" / engine_id / project.identity
                retained = calls._sealed(reference_root / "reference.json")
                if retained["source_id"] != project.identity or retained["engine_id"] != engine_id:
                    raise ValueError("Warm reference belongs to a different frozen control")
                for member, fact in retained["files"].items():
                    if jobs._hash_file(reference_root / member, maximum=256*1024**2) != fact:
                        raise ValueError("Retained warm reference changed")
                reference = {group: {name: str(reference_root / member) for name, member in rows.items()}
                             for group, rows in retained["members"].items()}
            else:
                reference = render(project, stems=True, backend=backend, cache_directory=root / "reference-cache")
            reference_paths, reference_facts = {}, {}
            (base / "reference").mkdir()
            for group in ("stems", "bus_stems"):
                reference_paths[group] = {}
                for name, path in reference[group].items():
                    member = "reference/" + group + "-" + name + ".wav"
                    with (base / member).open("xb") as target:
                        reference_facts[member] = jobs._hash_file(Path(path), copy_to=target, maximum=256*1024**2)
                    reference_paths[group][name] = member
            if cache_case == "cold" and not spatial:
                retained_root = storage / "compiled-reference-controls" / engine_id / project.identity
                retained_root.mkdir(parents=True, exist_ok=True)
                if not (retained_root / "reference.json").exists():
                    for member in reference_facts:
                        target = retained_root / member
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(base / member, target)
                    calls.save(retained_root / "reference.json", jobs._seal({"contract": "compiled-frozen-reference-v1",
                        "source_id": project.identity, "engine_id": engine_id,
                        "members": reference_paths, "files": reference_facts}, "id"))
            (base / "assets").mkdir()
            (base / "engine.tar.gz").write_bytes(archive)
            request = jobs._seal({"contract": "compiled-execution-control-v1", "source_commit": commit,
                "plan_id": compiled.plan.identity, "runtime_id": runtime,
                "engine_id": engine_id, "cache_case": cache_case,
                "spatial": spatial,
                "matrix_nonce": matrix_nonce,
                "engine": jobs._hash_file(base / "engine.tar.gz", maximum=32*1024**2),
                "geometry": {k: project.config[k] for k in ("schema_version", "bars", "tempo", "beats_per_bar", "sample_rate")},
                "reference": reference_paths, "reference_facts": reference_facts}, "id")
            calls.save(base / "request.json", request)
            request_id = request["id"]
            volume.commit()
            print("COMPILED_EXECUTION_BOUND=" + json.dumps({"execution": execution,
                "request_id": request_id, "plan_id": compiled.plan.identity,
                "engine_id": engine_id, "cache_case": cache_case}), flush=True)
        else:
            if re.fullmatch("[a-f0-9]{32}", execution) is None:
                raise ValueError("Invalid retained compiled execution")
            base = storage / "compiled-executions" / execution
            request = calls._sealed(base / "request.json", request_id)
            if request["source_commit"] != commit:
                raise ValueError("Recovery must use the captured compiler engine")
            compiled = calls.read_compiled(base / "compiled", expected_id=request["plan_id"])
            project = Project(base / "assets", request["geometry"], {}, {}, [])
            engine_id = request["engine_id"]
            cache_case = request["cache_case"]
            spatial = request.get("spatial", False)
            matrix_nonce = request.get('matrix_nonce')
        from balag.render_plan import lower, schedule
        spans = schedule(lower(compiled.plan))["spans"]
        warm_slots = max(sum(s["start"] <= at["start"] < s["end"] for s in spans) for at in spans)
        worker = CompiledWorker(engine_id=engine_id)
        readiness = []
        if not recovered_run:
            barrier = uuid.uuid4().hex
            pending = [worker.ready.spawn(barrier, warm_slots) for _ in range(warm_slots)]
            readiness = [call.get(timeout=660) for call in pending]
            if len({row["provider_task_id"] for row in readiness}) != warm_slots:
                raise ValueError("Worker-readiness responses do not prove distinct warm containers")
            print("COMPILED_WORKERS_READY=" + json.dumps(readiness), flush=True)
        policy = None if cache_case == "off" else {"allowed_misses": [] if cache_case == "warm" else
            ["contribution/bus/room"] if cache_case == "fader" else
            [f"{kind}/{index}" for kind in ("field", "master") for index in range(3)] if cache_case == "spatial" else None}
        expected_misses = None
        if matrix_nonce is not None:
            from balag.render_node_cache import OPS
            affected = set()
            if cache_case == 'cold':
                affected = {n.id for n in compiled.plan.nodes}
            elif cache_case == 'fader':
                affected = {'contribution/bus/room'}
            elif cache_case == 'patch':
                affected = {'raw/harmony'}
            elif cache_case == 'scene':
                affected = {f'field/{i}' for i in range(3)}
            for node in compiled.plan.ordered():
                if node.dependencies & affected:
                    affected.add(node.id)
            expected_misses = {n.id for n in compiled.plan.nodes if n.id in affected and n.operation in OPS}
            policy = {'allowed_misses': sorted(expected_misses)}
        adapter = CompiledAdapter(compiled, base, worker, request_id=request_id, cache_policy=policy)
        started = time.monotonic()
        failed = True
        try:
            with deny_processing():  # Production orchestration itself performs no DSP.
                result = drive(compiled, adapter)
            failed = False
        finally:
            adapter.close(failed=failed)
        graph_seconds = time.monotonic() - started
        cache_outcomes = {}
        if expected_misses is not None:
            for call_id, row in adapter.requests.items():
                closed = calls._sealed(worker_attempts.directory(adapter.location(call_id,row['slot']),
                    row.get('worker_attempt'))/'output/result.json')
                cache_outcomes.update({name: record['status'] for name, record in closed['cache_records'].items()})
            if {name for name, status in cache_outcomes.items() if status == 'miss'} != expected_misses:
                raise ValueError('Actual spatial cache misses differ from predeclared dependency targets')
        output = root / "result"
        output.mkdir()
        reference = {}
        for member, fact in request["reference_facts"].items():
            if jobs._hash_file(base / member, maximum=256*1024**2) != fact:
                raise ValueError("Retained reference audio changed")
        for group, members in request["reference"].items():
            reference[group] = {name: str(base / member) for name, member in members.items()}
        decoded = {name: calls._decode(value, storage, compiled, {}) for name, value in result["outputs"].items()}
        if spatial:
            from scripts.window_pool_probe import compare_compiled_spatial
            spatial_comparison = compare_compiled_spatial(base / "legacy", compiled, result["values"], storage, output)
            pairs = {}
        else:
            spatial_comparison = None
            pairs = compare_compiled_contributions(project, reference, decoded, output)
        value = {"contract": "compiled-distributed-source-control-v1", "source_commit": commit,
                 "execution": execution, "request_id": request_id, "plan_id": compiled.plan.identity,
                 "source_id": compiled.plan.provenance["source_id"], "recovery": recovered_run,
                 "engine_id": engine_id, "cache_case": cache_case,
                 "matrix_nonce": matrix_nonce, "cache_outcomes": cache_outcomes,
                 "logical_nodes": len(compiled.plan.nodes), "calls": result["completed"],
                 "graph_seconds": graph_seconds, "readiness": readiness, "events": adapter.events,
                 "coordination": adapter.coordination,
                 "pairs": pairs, "ownership": ownership, "all_checks_pass": True,
                 **({"spatial": spatial_comparison} if spatial else {}),
                 "scope": "Actual compiled fixture calls and declared cache case, with optional legacy spatial/master comparison; no native full-study or full beta qualification."}
        calls.save(output / "attempt.json", value)
        target = output / wheel["file"]
        target.parent.mkdir(parents=True)
        shutil.copyfile(root / "wheel-evidence" / wheel["file"], target)
        calls.save(output / "installed-wheel.json", wheel)
        # Explicit qualification-only snapshot; ordinary production must keep bulk remote.
        shutil.copytree(base, output / "store/compiled-executions" / execution)
        shutil.copytree(storage / "compiled-engines" / engine_id, output / "store/compiled-engines" / engine_id)
        if cache_case != "off":
            from balag.render_node_cache import Cache

            cache = Cache(storage)
            nodes = {n.id: n for n in compiled.plan.nodes}
            selected = {}
            for call_id, row in adapter.requests.items():
                closed = calls._sealed(worker_attempts.directory(adapter.location(call_id,row['slot']),
                    row.get('worker_attempt'))/'output/result.json')
                for name, record in closed['cache_records'].items():
                    selected[name] = (nodes[name], record['key'])
            cache.snapshot(output/'store', selected.values())
        receipt = pack(output, root / "return.tar.gz", commit)
        yield from stream_pack(root / "return.tar.gz", receipt)


@app.local_entrypoint()
def compiler_fixture(output: str, execution: str = "", request_id: str = "", source_commit: str = "", cache_case: str = "off", spatial: bool = False, fixture_nonce: int = 0):
    from scripts.modal_render_ownership import claim
    from balag.project import digest
    from balag.render_calls import save

    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    if bool(execution) != bool(request_id) or bool(execution) != bool(source_commit):
        raise ValueError("Recovery requires execution, request-id and captured source-commit together")
    if spatial and not execution and not (Path(os.environ.get('BALAG_GRAPH_INPUT', '/missing-graph-input'))/'receiver').is_dir():
        raise ValueError('Spatial reference needs BALAG_GRAPH_INPUT containing the retained receiver directory before dispatch')
    archive, commit = committed_source(inputs=("examples/spatial-processed-output-study",
        *(("experiments/spatial-processed-routing-v1/scene.json",) if spatial else ())), commit=source_commit or None)
    if spatial and cache_case not in ("off", "cold", "spatial", "matrix") or not spatial and cache_case in ("spatial", "scene"):
        raise ValueError("Spatial qualification supports one cold control or its closed recovery")
    if cache_case not in ("off", "cold", "warm", "fader", "patch", "spatial", "matrix") or cache_case == "matrix" and execution:
        raise ValueError("Choose off, cold, warm, fader, patch, spatial or a new matrix")
    if (type(fixture_nonce) is not int or not 0 <= fixture_nonce < 2**31
            or fixture_nonce and (execution or not spatial or cache_case != 'cold')):
        raise ValueError('A fixture nonce isolates one new spatial cold case only')
    matrix_nonce = fixture_nonce or None
    cases = ("cold", "warm", "fader", "scene", "patch") if spatial and cache_case == 'matrix' else (
        ("cold", "warm", "fader", "patch") if cache_case == 'matrix' else (cache_case,))
    if spatial and cache_case == 'matrix':
        matrix_nonce = int(uuid.uuid4().hex[:8], 16) % (2**31-1) + 1
        save(output/'matrix.json', {'contract':'compiled-spatial-edit-matrix-v1','source_commit':commit,
            'fixture_nonce':matrix_nonce,'cases':list(cases),'expected_miss_counts':{'cold':17,'warm':0,'fader':7,'scene':6,'patch':13},
            'scope':'Frozen source attack offset, then unchanged, return fader, scene and one voice edits; exact serial FOA/master/state comparison in every case.'})
    ownership = claim(owners, volume, app_id=app.app_id, description="balag-processed-graph",
                      request_id=digest({"fixture": "compiled", "commit": commit, "execution": execution,
                                         'matrix_nonce':matrix_nonce}))
    save(output / "owner.json", ownership)
    for case in cases:
        target = output / case if cache_case == "matrix" else output
        if target != output:
            target.mkdir()
        save(target / "provider.json", {"app_id": app.app_id, "commit": commit})
        if target != output:
            save(target / "owner.json", ownership)
        receipt = receive_pack(compiled_fixture_graph.remote_gen(archive, commit, ownership, execution, request_id, case, spatial, matrix_nonce),
                               target / "return.tar.gz", commit)
        save(target / "return-receipt.json", receipt)
        unpack(target / "return.tar.gz", target / "returned", commit)
        value = json.loads((target / "returned/attempt.json").read_text())
        assert value["all_checks_pass"] and value["source_commit"] == commit
        print("COMPILED_DISTRIBUTED_CONTROL=" + json.dumps(value), flush=True)


def compiled_production(root, archive, commit, handle, inputs, ownership, wheel, controller_commit=""):
    """Supported compiled mode; small bootstrap, closed-call recovery, saved PCM."""
    from balag import jobs, render_calls as calls, render_compile_input as bootstrap
    from balag import compiled_programme, production_graph_remote as remote
    from balag.project import digest, load
    from scripts.master_programme_export_child import cached_programme
    from scripts.window_pool_probe import deny_processing

    dispatch = bootstrap.inspect(inputs, expected_dispatch_id=handle["dispatch_id"])
    frozen = handle["request"]
    if (dispatch["handle_id"] != frozen["id"] or commit != frozen["source_commit"]
            or any(dispatch[k] != frozen[k] for k in frozen if k != "id")
            or ownership["request_id"] != handle["id"]):
        raise ValueError("Compiled production bootstrap/ownership differs from the pinned handle")
    storage = Path("/artifacts").resolve()
    workers = handle.get("workers", 3)  # Historical handles retain their frozen three-child policy.
    if type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError("Compiled production exceeds its authorized worker allocation")
    resources = {"slots": workers, "cpu": workers*2, "memory_mib": workers*3072}
    binding_root = storage / "compiled-productions" / handle["id"]
    binding_root.mkdir(parents=True, exist_ok=True)
    locator = binding_root / "bootstrap.json"
    if locator.exists():
        bound = calls._sealed(locator)
        if (bound["contract"] != "compiled-production-bootstrap-v1" or bound["handle_id"] != handle["id"]
                or bound["dispatch_id"] != dispatch["id"]):
            raise ValueError("Existing compiled bootstrap belongs to a different frozen request")
        execution = bound["execution"]
        base = storage / "compiled-executions" / execution
        request = calls._sealed(base / "request.json", bound["request_id"])
        if (request["handle_id"] != handle["id"] or request["source_commit"] != commit
                or request["dispatch_id"] != dispatch["id"]):
            raise ValueError("Retained compiled execution differs from this handle")
        compiled = calls.read_compiled(base / "compiled", expected_id=request["plan_id"])
        intent = json.loads((inputs / "intent.json").read_text())
    else:
        marked = [time.monotonic()]

        def mark(phase):
            # Timing evidence only; separate prefix so no progress validator sees it.
            now = time.monotonic()
            print("COMPILED_BOOTSTRAP=" + json.dumps({"phase": phase, "elapsed_seconds": round(now - marked[0], 3)}),
                  flush=True)
            marked[0] = now

        _, intent, source_request = bootstrap.restore(inputs, root / "bootstrap", expected_dispatch_id=dispatch["id"])
        mark("restore-inputs")
        job = root / "bootstrap/job"
        from balag.circuit_runtime import job_binding
        from balag.backends.supercollider import SuperCollider
        from balag.bus_render import _ffmpeg_version
        from balag.render_compile import source, runtime_binding
        from balag.render_production_compile import production

        with job_binding(job, source_request):
            project = load(job / "source")
            mark("load-source")
            backend = SuperCollider()
            runtime = runtime_binding(backend.identity(), _ffmpeg_version())
            runtime_id = digest(runtime)
            mark("bind-runtime")
            engine_id = register_compiled_engine(storage, archive, commit, runtime_id,
                native_directory=job / "native" if source_request.get("native_dependency") else None)
            mark("register-engine")
            compiled = production(source(project, backend_identity=backend.identity(), runtime_id=runtime_id,
                runtime=runtime, gain_backend=source_request["selection"]["gain_backend"]), intent["scene"],
                master_profile=intent["master_profile"], checkpoint_frames=intent["profile"]["checkpoint_frames"],
                until_frame=intent["processing_original_frames"][1], pose_id=intent["profile"]["pose_id"])
            mark("compile-plan")
        execution = uuid.uuid4().hex
        base = storage / "compiled-executions" / execution
        base.mkdir(parents=True)
        calls.write_compiled(compiled, base / "compiled")
        mark("write-plan")
        asset_files = bootstrap.assets(job, source_request, base / "assets")
        mark("publish-assets")
        request = jobs._seal({"contract": "compiled-production-execution-v1", "handle_id": handle["id"],
            "dispatch_id": dispatch["id"], "source_commit": commit, "plan_id": compiled.plan.identity,
            "engine_id": engine_id, "runtime_id": runtime_id, "asset_files": asset_files,
            "job_id": source_request["job_id"]}, "id")
        calls.save(base / "request.json", request)
        volume.commit()
        calls.save(locator, jobs._seal({"contract": "compiled-production-bootstrap-v1", "handle_id": handle["id"],
            "dispatch_id": dispatch["id"], "execution": execution, "request_id": request["id"]}, "id"))
        volume.commit()
        mark("commit-execution")
    print("COMPILED_EXECUTION_BOUND=" + json.dumps({"execution": execution, "request_id": request["id"],
        "plan_id": compiled.plan.identity, "engine_id": request["engine_id"]}), flush=True)
    completion = base/'completion.json'
    if completion.exists():
        closed = calls._sealed(completion)
        previous = jobs._unseal(closed.get('result', {}), 'id')
        if (closed.get('contract') != 'compiled-production-completion-v1'
                or closed.get('execution') != execution or closed.get('request_id') != request['id']
                or previous.get('contract') != remote.RESULT or previous.get('render_mode') != 'compiled'
                or previous.get('handle_id') != handle['id'] or previous.get('compiled_plan_id') != compiled.plan.identity
                or previous.get('dispatch_id') != handle['dispatch_id'] or previous.get('compiled_execution') != execution
                or previous.get('session_id') != frozen['session_id'] or previous.get('intent_id') != frozen['intent_id']
                or previous.get('compiled_request_id') != request['id'] or previous.get('source_commit') != commit
                or not previous.get('complete')):
            raise ValueError('Completed production differs from its captured execution')
        target, _ = cached_programme(storage/'programmes', previous['programme']['programme_id'])
        from balag.master_programme import read
        saved = read(target, expected_id=previous['programme']['programme_id'], verify=False)
        if saved.get('compiled_plan', {}).get('id') != compiled.plan.identity:
            raise ValueError('Completed production differs from its saved-master plan')
        value = {k:v for k,v in previous.items() if k not in ('id','controller_commit')}
        value.update(completion_recovered=True, completion_result_id=previous['id'])
        if controller_commit:
            value.update(controller_commit=controller_commit,
                         producer_controller_commit=previous.get('controller_commit', commit))
        return jobs._seal(value, 'id')
    worker = CompiledWorker(engine_id=request["engine_id"])

    # Actual ready calls scale the bounded worker class. A whole-plan readiness
    # barrier would block serial recovery waiting for workers it cannot use.
    adapter = CompiledAdapter(compiled, base, worker, request_id=request["id"],
                              cache_policy={"allowed_misses": None})
    started, failed = time.monotonic(), True
    try:
        with deny_processing():
            from balag.render_call_graph import drive
            result = drive(compiled, adapter, **resources)
        failed = False
    finally:
        adapter.close(failed=failed)
    published = compiled_programme.create(compiled, result["values"], storage, root / "programme",
        session_id=frozen["session_id"], intent_id=frozen["intent_id"], selection=intent["audition_original_frames"])
    target, hit = cached_programme(storage / "programmes", published["programme_id"], root / "programme")
    volume.commit()
    from balag.master_programme import read
    read(target, expected_id=published["programme_id"], verify=False)  # Lookup already authenticated PCM in this operation.
    state = jobs._seal({"contract": remote.RESULT, "render_mode": "compiled", "handle_id": handle["id"],
        "dispatch_id": dispatch["id"], "session_id": frozen["session_id"], "intent_id": frozen["intent_id"],
        "source_commit": commit, "complete": True, "programme": published, "programme_cache_hit": hit,
        **({'controller_commit':controller_commit} if controller_commit else {}),
        "ownership": ownership, "compiled_execution": execution, "compiled_request_id": request["id"],
        "compiled_plan_id": compiled.plan.identity, "engine_id": request["engine_id"],
        **({"workers": workers} if "workers" in handle else {}),
        "events": adapter.events, "coordination": adapter.coordination,
        "wall_seconds": time.monotonic() - started, "installed_wheel": wheel,
        "provider_task_id": os.environ.get("MODAL_TASK_ID", "missing"),
        "scope": "Compiled authoring/native bootstrap, source/parallel field/ordered master calls and durable saved programme; no codec, independent PCM audit, hearing or Atmos acceptance."}, "id")
    from balag.render_artifact_cache import publish_closed
    closed = jobs._seal({'contract':'compiled-production-completion-v1','execution':execution,
                        'request_id':request['id'],'result':state}, 'id')
    raw = json.dumps(closed, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    if len(raw) > calls.MAX_META:
        raise ValueError('Compiled completion metadata exceeds its bound')
    partial = completion.with_name('.completion.json.partial')
    if partial.exists() or partial.is_symlink():
        if partial.is_symlink() or not partial.is_file():
            raise ValueError('Foreign incomplete completion marker')
        os.rename(partial, completion.with_name('.completion-'+uuid.uuid4().hex+'.interrupted'))
    publish_closed(completion, raw)
    volume.commit()  # A self-contained saved master precedes cache eviction eligibility.
    return state


@app.function(image=image, volumes={"/artifacts": volume}, memory=3072, cpu=2,
              timeout=1800, max_containers=1, single_use_containers=True)
def audit_programme(archive, commit, programme_id, include_pcm=False, reference_programme_id=""):
    """Independent passive saved-master audit; optional bounded small-fixture copy."""
    from unittest.mock import patch
    volume.reload()
    with tempfile.TemporaryDirectory(prefix="programme-audit-") as folder:
        root = Path(folder)
        env, wheel = setup(root, archive, commit)
        bind_coordinator(root, env)
        from balag import master_programme as programme, spatial_master_stage as master
        from balag import jobs
        from balag.render_calls import save
        from scripts.master_programme_export_child import cached_programme

        reference_checks = None
        with patch("balag.render_source_ops.SourceOps.execute", side_effect=AssertionError("Audit DSP denied")), patch(
                "balag.render_production_ops.ProductionOps.execute", side_effect=AssertionError("Audit DSP denied")):
            target, hit = cached_programme(Path("/artifacts").resolve() / "programmes", programme_id)
            assert hit
            value = programme.read(target, expected_id=programme_id)
            geometries = {}
            for index, row in enumerate(value["chunks"]):
                a, b = programme.chunk_frames(row)
                fact = master.speaker_info(target / row["file"], b - a, value["profile"])
                assert {k: fact[k] for k in ("bytes", "sha256")} == programme.chunk_fact(row)
                geometries[str(index)] = fact
            if reference_programme_id:
                reference_path, reference_hit = cached_programme(Path("/artifacts").resolve() / "programmes", reference_programme_id)
                assert reference_hit
                reference = programme.read(reference_path, expected_id=reference_programme_id)
                assert value["contract"] == "master-programme-v2"
                checks = {"same_" + name: value[name] == reference[name]
                          for name in ("source_id", "scene_id", "selection", "profile", "channels", "sample_rate")}
                chunks = []

                def numbers(state):
                    # Same numbers under a new implementation identity (e.g. a compiled kernel).
                    return {k: v for k, v in state.items() if k not in ("id", "implementation_id")}
                numeric = []
                for actual, expected in zip(value["chunks"], reference["chunks"]):
                    producer = actual["producer"]
                    state_in = (expected["producer"]["state_in"]["id"] if "producer" in expected else expected["receipt"]["state_in_id"])
                    state_out = (expected["producer"]["state_out"]["id"] if "producer" in expected else expected["receipt"]["state_out_id"])
                    chunks.append({"frames_equal": programme.chunk_frames(actual) == programme.chunk_frames(expected),
                        "pcm_equal": programme.chunk_fact(actual) == programme.chunk_fact(expected),
                        "state_in_equal": producer["state_in"]["id"] == state_in,
                        "state_out_equal": producer["state_out"]["id"] == state_out})
                    numeric.append("producer" in expected
                        and numbers(producer["state_in"]) == numbers(expected["producer"]["state_in"])
                        and numbers(producer["state_out"]) == numbers(expected["producer"]["state_out"]))
                checks["chunk_count_equal"] = len(value["chunks"]) == len(reference["chunks"])
                reference_checks = {"programme_id": reference_programme_id, "checks": checks, "chunks": chunks,
                    "all_equal": all(checks.values()) and all(all(c.values()) for c in chunks),
                    "numerically_equal": (all(checks.values()) and len(numeric) == len(reference["chunks"])
                        and all(numeric) and all(c["frames_equal"] and c["pcm_equal"] for c in chunks))}
            output = root / "result"
            output.mkdir()
            if include_pcm:
                if programme.summary(value)["pcm_bytes"] > 32*1024**2:
                    raise ValueError("PCM audit copy is restricted to the existing32MiBsmall-control bound")
                shutil.copytree(target, output / "programme")
                assert programme.read(output / "programme", expected_id=programme_id) == value
        assert not {"numpy", "scipy", "soundfile", "supriya"} & sys.modules.keys()
        state = {"contract": "compiled-programme-passive-audit-v1", "programme": programme.summary(value),
                 "source_commit": commit, "installed_wheel": wheel, "geometry": geometries,
                 "programme_manifest": jobs._hash_file(target / "programme.json", maximum=programme.MAX_METADATA),
                 "included_pcm": include_pcm, "reference": reference_checks,
                 "all_checks_pass": reference_checks is None or reference_checks["all_equal"],
                 "scope": "Independent closed programme, actual finite12-channel PCM, silent LFE and checkpoint lineage inspection; no DSP replay, native-host activation, hearing, true-peak/codec or Atmos acceptance."}
        save(output / "attempt.json", state)
        destination = output / wheel["file"]
        destination.parent.mkdir(parents=True)
        shutil.copyfile(root / "wheel-evidence" / wheel["file"], destination)
        receipt = pack(output, root / "return.tar.gz", commit)
        yield from stream_pack(root / "return.tar.gz", receipt)


@app.local_entrypoint()
def programme_audit(output: str, programme_id: str, include_pcm: bool = False, reference_programme_id: str = ""):
    from balag.render_calls import save
    archive, commit = committed_source()
    target = Path(output)
    target.mkdir(parents=True, exist_ok=False)
    save(target / "provider.json", {"app_id": app.app_id, "commit": commit})
    receipt = receive_pack(audit_programme.remote_gen(archive, commit, programme_id, include_pcm, reference_programme_id),
                           target / "return.tar.gz", commit)
    save(target / "return-receipt.json", receipt)
    unpack(target / "return.tar.gz", target / "returned", commit)


@app.function(image=image, volumes={"/artifacts":volume}, memory=3072, cpu=2,
              timeout=3600, max_containers=1, single_use_containers=True)
def cache_retention(archive, commit, ownership, apply_plan="", pin_programme="", pin_execution="", unpin_id="", label="working"):
    """One exclusive maintenance operation; no render children or audio processing."""
    def exclusive():
        return owners.get(f"render-owner:{ownership['epoch']:06d}") == ownership
    if not exclusive():
        raise ValueError('Cache maintenance has no matching render ownership')
    volume.reload()
    storage = Path('/artifacts').resolve()
    with tempfile.TemporaryDirectory(prefix='cache-retention-') as folder:
        root = Path(folder)
        env, wheel = setup(root, archive, commit)
        bind_coordinator(root, env)
        from balag import jobs, render_cache_retention as retention
        from balag.render_calls import save, _sealed
        output = root/'result'
        output.mkdir()
        pin = None
        if unpin_id:
            retention.unpin(storage, unpin_id)
        if pin_programme or pin_execution:
            pin = retention.pin(storage, programmes=pin_programme.split(',') if pin_programme else (),
                executions=pin_execution.split(',') if pin_execution else (), label=label)
        if unpin_id or pin is not None:
            volume.commit()
        if apply_plan:
            result = retention.apply(storage, apply_plan, exclusive=exclusive, checkpoint=volume.commit)
            save(output/'sweep.json', result)
            result_summary = {k:result[k] for k in ('plan_id','removed_files','removed_bytes')}
        else:
            value = retention.plan(storage)
            plans = retention._mkdir(storage, 'retention', 'plans')
            path = plans/(value['id']+'.json')
            if path.exists():
                if _sealed(path) != value:
                    raise ValueError('Conflicting immutable retention plan')
            else:
                save(path, value)
            volume.commit()
            save(output/'plan.json', value)
            result_summary = retention.summary(value)
        save(output/'attempt.json', jobs._seal({'contract':'compiled-cache-maintenance-v1',
            'source_commit':commit,'ownership':ownership,'operation':'apply' if apply_plan else 'plan',
            'result':result_summary,'pin_id':pin['id'] if pin else None,
            'implementation':retention.implementation(),'all_checks_pass':True,
            'scope':'Owned compiled-cache maintenance. No DSP, saved-programme deletion, listening or render acceptance.'}, 'id'))
        save(output/'installed-wheel.json', wheel)
        target = output/wheel['file']
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root/'wheel-evidence'/wheel['file'], target)
        receipt = pack(output, root/'return.tar.gz', commit)
        yield from stream_pack(root/'return.tar.gz', receipt)


@app.local_entrypoint()
def cache_maintenance(output: str, apply_plan: str = "", pin_programme: str = "", pin_execution: str = "", unpin_id: str = "", label: str = "working"):
    from balag.render_calls import save
    from balag.project import digest
    from scripts.modal_render_ownership import claim
    if (any(value and re.fullmatch('[a-f0-9]{64}', value) is None for value in (apply_plan, unpin_id))
            or any(value and re.fullmatch(r'[a-f0-9]{'+str(size)+r'}(?:,[a-f0-9]{'+str(size)+r'}){0,127}', value) is None
                   for value,size in ((pin_programme,64),(pin_execution,32)))
            or re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', label) is None):
        raise ValueError('Cache maintenance requires bounded exact identities and a short label')
    if apply_plan and (pin_programme or pin_execution or unpin_id):
        raise ValueError('Apply the inspected plan without changing its roots; pin/unpin in the plan step')
    archive, commit = committed_source()
    target = Path(output)
    target.mkdir(parents=True, exist_ok=False)
    save(target/'provider.json', {'app_id':app.app_id,'commit':commit})
    ownership = claim(owners, volume, app_id=app.app_id, description='balag-processed-graph',
        request_id=digest({'operation':'cache-retention','commit':commit,'apply_plan':apply_plan,
            'pin_programme':pin_programme,'pin_execution':pin_execution,'unpin_id':unpin_id,'label':label}))
    save(target/'owner.json', ownership)
    receipt = receive_pack(cache_retention.remote_gen(archive, commit, ownership, apply_plan,
        pin_programme, pin_execution, unpin_id, label), target/'return.tar.gz', commit)
    save(target/'return-receipt.json', receipt)
    unpack(target/'return.tar.gz', target/'returned', commit)
    print('CACHE_MAINTENANCE='+json.dumps(json.loads((target/'returned/attempt.json').read_text())['result']), flush=True)


@app.function(image=image, volumes={"/artifacts": volume}, memory=3072, cpu=2,
              timeout=1800, max_containers=1, single_use_containers=True)
def recover_compiled(archive, commit, execution, request_id, ownership):
    """Admit durable closed calls only; missing work cannot start any child."""
    if owners.get(f"render-owner:{ownership['epoch']:06d}") != ownership:
        raise ValueError("Closed-call recovery has no matching ownership")
    volume.reload()
    with tempfile.TemporaryDirectory(prefix="compiled-recover-only-") as folder:
        root = Path(folder)
        env, wheel = setup(root, archive, commit)
        bind_coordinator(root, env)
        from balag import render_calls as calls
        from balag.render_compile import implementation as source_code
        from balag.render_production_compile import OPERATIONS, implementation as spatial_code
        from balag.render_call_graph import drive
        from scripts.window_pool_probe import deny_processing

        if re.fullmatch("[a-f0-9]{32}", execution) is None:
            raise ValueError("Invalid closed execution locator")
        base = Path("/artifacts").resolve() / "compiled-executions" / execution
        request = calls._sealed(base / "request.json", request_id)
        compiled = calls.read_compiled(base / "compiled", expected_id=request["plan_id"])
        source_id, spatial_id = source_code(), spatial_code()
        if any(n.implementation != (spatial_id if n.operation in OPERATIONS else source_id)
               for n in compiled.plan.nodes):
            raise ValueError("Closed recovery requires unchanged numerical implementations")
        adapter = CompiledAdapter(compiled, base, None, request_id=request_id, cache_policy={"allowed_misses": []})
        try:
            with deny_processing():
                result = drive(compiled, adapter, recover_only=True)
        finally:
            adapter.close()
        assert not [e for e in adapter.events if e["event"] == "submitted"]
        volume.commit()
        output = root / "result"
        output.mkdir()
        calls.save(output / "attempt.json", {"contract": "compiled-closed-only-recovery-v1", "execution": execution,
            "request_id": request_id, "source_commit": commit, "producer_commit": request["source_commit"],
            "plan_id": compiled.plan.identity, "complete": result["complete"], "completed_calls": result["completed"],
            "events": adapter.events, "new_submissions": 0, "ownership": ownership,
            "installed_wheel": wheel, "all_checks_pass": True,
            "scope": "Actual closed-call byte/causal admission and canonical cache promotion under unchanged numerical code; no source/field/master DSP or replacement of missing work."})
        destination = output / wheel["file"]
        destination.parent.mkdir(parents=True)
        shutil.copyfile(root / "wheel-evidence" / wheel["file"], destination)
        receipt = pack(output, root / "return.tar.gz", commit)
        yield from stream_pack(root / "return.tar.gz", receipt)


@app.local_entrypoint()
def recover_execution(output: str, execution: str, request_id: str):
    from balag.render_calls import save
    from balag.project import digest
    from scripts.modal_render_ownership import claim
    archive, commit = committed_source()
    target = Path(output)
    target.mkdir(parents=True, exist_ok=False)
    save(target / "provider.json", {"app_id": app.app_id, "commit": commit})
    owner = claim(owners, volume, app_id=app.app_id, description="balag-processed-graph",
                  request_id=digest({"execution": execution, "request_id": request_id}))
    receipt = receive_pack(recover_compiled.remote_gen(archive, commit, execution, request_id, owner),
                           target / "return.tar.gz", commit)
    save(target / "return-receipt.json", receipt)
    unpack(target / "return.tar.gz", target / "returned", commit)


@app.function(
    image=image, volumes={"/artifacts": volume}, memory=3072, cpu=2,
    timeout=10800, max_containers=1, single_use_containers=True,
)
def production_graph(archive, commit, handle, ownership, controller_commit=""):
    """One canonical session, remote immutable components and saved programme."""
    if owners.get(f"render-owner:{ownership['epoch']:06d}") != ownership:
        raise ValueError("Production coordinator has no matching render ownership")
    volume.reload()
    with tempfile.TemporaryDirectory(prefix="production-graph-") as folder:
        root = Path(folder)
        env, wheel = setup(root, archive, commit)
        bind_coordinator(root, env)
        from balag import processed_render_graph as graph, processed_session_transfer as transfer
        from balag import production_graph_remote as remote, master_programme as programme
        from balag.processed_session_wire import save
        from balag.spatial_master_stage import seal
        from scripts.master_programme_export_child import cached_programme

        inputs = Path("/graph-input").resolve(strict=True)
        if handle["contract"] == remote.COMPILED:
            state = compiled_production(root, archive, commit, handle, inputs, ownership, wheel, controller_commit)
            output = root / "result"
            output.mkdir()
            save(output, "attempt.json", state)
            (output / "wheel").mkdir()
            shutil.copyfile(root / "wheel-evidence" / wheel["file"], output / "wheel" / Path(wheel["file"]).name)
            receipt = pack(output, root / "return.tar.gz", commit)
            yield from stream_pack(root / "return.tar.gz", receipt)
            return
        dispatch = transfer.inspect(inputs, expected_dispatch_id=handle["dispatch_id"])
        request = handle["request"]
        if (dispatch["handle_id"] != request["id"] or commit != request["source_commit"]
                or any(dispatch[k] != request[k] for k in request if k != "id")
                or ownership["request_id"] != handle["id"]):
            raise ValueError("Production graph inputs or ownership differ from the pinned request")
        transfer.restore(inputs, root / "session", expected_dispatch_id=handle["dispatch_id"],
                         progress=lambda event: print("BALAG_PROGRESS=" + json.dumps(event), flush=True))
        adapter = Adapter(archive, commit, request["session_id"], request_id=handle["id"])
        failed = True
        started = time.monotonic()
        try:
            result = graph.work(root / "session", expected_session_id=request["session_id"], adapter=adapter)
            failed = False
        finally:
            adapter.close(failed=failed)
        published = programme.create(root / "session", root / "programme",
                                     expected_session_id=request["session_id"])
        target, hit = cached_programme(Path("/artifacts").resolve() / "programmes",
                                      published["programme_id"], root / "programme")
        volume.commit()  # Durable master precedes any consumer or return transport.
        output = root / "result"
        output.mkdir()
        state = seal({"contract": remote.RESULT, "handle_id": handle["id"],
                      "dispatch_id": dispatch["id"], "session_id": request["session_id"],
                      "intent_id": request["intent_id"], "source_commit": commit,
                      "complete": result["complete"], "programme": published,
                      "programme_cache_hit": hit, "ownership": ownership,
                      "graph_key": adapter.graph_key, "graph_id": result["graph_id"],
                      "components": adapter.finished, "events": adapter.events,
                      "wall_seconds": time.monotonic() - started, "installed_wheel": wheel,
                      "provider_task_id": os.environ.get("MODAL_TASK_ID", "missing"),
                      "scope": "Complete remote graph and closed saved master; no codec, local PCM verification, hearing or Atmos acceptance."})
        # Re-read the exact durable object, not a successful publication flag.
        programme.read(target, expected_id=published["programme_id"])
        save(output, "attempt.json", state)
        (output / "wheel").mkdir()
        shutil.copyfile(root / "wheel-evidence" / wheel["file"], output / "wheel" / Path(wheel["file"]).name)
        receipt = pack(output, root / "return.tar.gz", commit)
        yield from stream_pack(root / "return.tar.gz", receipt)


@app.local_entrypoint()
def main(handle: str, handle_id: str, attempt_index: int, controller_commit: str = ""):
    from balag import production_graph_remote as remote, production_remote as controller, jobs
    from scripts.modal_render_ownership import claim
    from balag.processed_session_wire import save
    from balag.spatial_master_stage import seal
    root, bound = remote._read(handle, handle_id, verify_input=True)
    if controller_commit:
        attempt = jobs._unseal(remote.read_json(root/f'attempt-{attempt_index:03d}.json', remote.MAX_META), 'id')
        if (bound['contract'] != remote.COMPILED or attempt['handle_id'] != handle_id
                or attempt.get('controller_commit') != controller_commit):
            raise ValueError('Controller repair differs from its recorded compiled attempt')
    if jobs._hash_file(root / "engine.tar.gz", maximum=32 * 1024**2) != bound["engine"]:
        raise ValueError("Captured production graph engine changed")
    if not isinstance(app.app_id, str) or controller.APP.fullmatch(app.app_id) is None:
        raise ValueError("Exact graph provider must be recorded before invocation")
    save(root, f"attempt-{attempt_index:03d}-provider.json",
         seal({"handle_id": handle_id, "attempt_index": attempt_index, "app_id": app.app_id}))
    ownership = claim(owners, volume, app_id=app.app_id, description=remote.APP_DESCRIPTION,
                      request_id=handle_id)
    save(root, f"attempt-{attempt_index:03d}-owner.json", ownership)
    returned = root / f"attempt-{attempt_index:03d}-return.tar.gz"
    receive_pack(production_graph.remote_gen((root / "engine.tar.gz").read_bytes(),
                 bound["request"]["source_commit"], bound, ownership,
                 **({'controller_commit':controller_commit} if controller_commit else {})), returned,
                 bound["request"]["source_commit"])
    recovered = remote._result_from_archive(root, bound, {"index": attempt_index,
        **({'controller_commit':controller_commit} if controller_commit else {})})
    if recovered is None:
        raise ValueError("Production graph has no closed return")
    print("PRODUCTION_GRAPH=" + json.dumps({"handle_id": handle_id,
          "programme": recovered[1]["programme"]}), flush=True)


@app.function(
    image=image,
    volumes={"/artifacts": volume},
    memory=3072,
    cpu=2,
    timeout=7200,
    max_containers=1,
    single_use_containers=True,
)
def fixture_graph(archive, commit):
    volume.reload()
    with tempfile.TemporaryDirectory(prefix="graph-coordinator-") as folder:
        root = Path(folder)
        env, wheel = setup(root, archive, commit)
        bind_coordinator(root, env)
        from balag import (
            jobs,
            processed_render_graph as graph,
            spatial_processed_session as session,
        )
        from balag import spatial_processed_sequence as sequence, spatial_master as master
        from balag.project import load

        source = root / "examples/spatial-processed-output-study"
        project = load(source)
        job = root / "input-job"
        jobs.create_job(source, job, bars="1-4", stems=True)
        scene = json.loads(
            (root / "experiments/spatial-processed-routing-v1/scene.json").read_text()
        )
        scene.update(schema_version=8, duration_seconds=8, control_quantum_frames=1024)
        for row in scene["sources"]:
            row["signal"]["source_id"] = project.identity
        intent = sequence.plan(
            [job],
            scene,
            bars="1-3",
            checkpoint_frames=96000,
            master_profile=master.immersive_profile(),
        )
        sequence.save(intent, root / "intent")
        receiver = Path("/graph-input/receiver").resolve(strict=True)
        created = session.create(
            root / "intent", receiver, root / "session", expected_intent_id=intent["id"]
        )
        adapter = Adapter(archive, commit, created["session_id"])
        failed = True
        try:
            result = graph.work(
                root / "session",
                expected_session_id=created["session_id"],
                source_jobs=[job],
                adapter=adapter,
            )
            failed = False
        finally:
            adapter.close(failed=failed)
        # Independently rerun legacy fields/master using the same genuine source
        # capsule. No child remains active while this serial reference runs.
        session.create(
            root / "intent", receiver, root / "reference", expected_intent_id=intent["id"]
        )
        _, _, _, progress = session._read(root / "session", created["session_id"])
        for key, kind, item in session._specs(intent):
            if kind != "source":
                continue
            row = progress["packets"][key]["capsule"]
            session.adopt(
                root / "reference",
                root / "session/packets" / (key + ".tar.gz"),
                expected_id=created["session_id"],
                stage=key,
                expected_artifact_id=row["artifact_id"],
                expected_sha256=row["sha256"],
            )
        reference = session.work(
            root / "reference", expected_id=created["session_id"], pool=root / "reference-pool"
        )
        assert reference["complete"] and result["complete"]
        compared = {}
        from balag.spatial_field_stream_export import read_export as field_read

        for row in intent["chunks"]:
            index = row["index"]
            a = root / "session/chunks" / str(index)
            b = root / "reference/chunks" / str(index)
            # Byte identity includes headers; actual closed readers check clocks,
            # finite PCM, declared geometry, predecessor state and source binding.
            assert (
                field_read(a / "field")[0]["files"]["field.wav"]
                == field_read(b / "field")[0]["files"]["field.wav"]
            )
            left, _ = session.master.read_export(a / "master")
            right, _ = session.master.read_export(b / "master")
            assert left["files"]["speakers.wav"] == right["files"]["speakers.wav"]
            assert (
                left["state_in_id"] == right["state_in_id"]
                and left["state_out_id"] == right["state_out_id"]
            )
            compared[str(index)] = {
                "field": field_read(a / "field")[0]["files"]["field.wav"],
                "master": left["files"]["speakers.wav"],
                "state_out_id": left["state_out_id"],
            }
        output = root / "result"
        output.mkdir()
        state = {
            "contract": "processed-graph-audio-control-v1",
            "source_commit": commit,
            "all_checks_pass": True,
            "session_id": created["session_id"],
            "intent_id": intent["id"],
            "graph_result": result,
            "reference_complete": reference["complete"],
            "compared": compared,
            "events": adapter.events,
            "components": adapter.finished,
            "installed_wheel": wheel,
            "scope": "Actual bounded distributed field/master pipeline and fresh serial reference comparison on an owned small fixture. No full movement speedup or Atmos delivery.",
        }
        (output / "attempt.json").write_text(json.dumps(state, indent=2) + "\n")
        (output / "component-results").mkdir()
        for stage, event in adapter.finished.items():
            shutil.copyfile(
                task_path(adapter.graph_key, stage, event["slot"]) / "output/result.json",
                output / "component-results" / (stage + ".json"),
            )
        (output / "wheel").mkdir()
        shutil.copyfile(
            root / "wheel-evidence" / wheel["file"], output / "wheel" / Path(wheel["file"]).name
        )
        # This is a deliberately small fixture control, not the production return
        # policy. Retain all genuine component capsules for independent audit.
        shutil.copytree(root / "session/packets", output / "packets")
        shutil.copytree(root / "session/intent", output / "intent")
        shutil.copytree(root / "session/receiver", output / "receiver")
        (output / "session.json").write_bytes((root / "session/session.json").read_bytes())
        volume.commit()
        receipt = pack(output, root / "return.tar.gz", commit)
        yield from stream_pack(root / "return.tar.gz", receipt)


@app.local_entrypoint()
def fixture(output: str):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    archive, commit = committed_source(
        inputs=(
            "examples/spatial-processed-output-study",
            "experiments/spatial-processed-routing-v1",
        )
    )
    (output / "provider.json").write_text(
        json.dumps({"app_id": app.app_id, "source_commit": commit})
    )
    from scripts.modal_render_ownership import claim
    from balag.project import digest

    ownership = claim(owners, volume, app_id=app.app_id,
        description="balag-processed-graph", request_id=digest({"fixture": str(output), "commit": commit}))
    (output / "owner.json").write_text(json.dumps(ownership) + "\n")
    receipt = receive_pack(
        fixture_graph.remote_gen(archive, commit), output / "return.tar.gz", commit
    )
    (output / "return-receipt.json").write_text(json.dumps(receipt) + "\n")
    unpack(output / "return.tar.gz", output / "returned", commit)
    value = json.loads((output / "returned/attempt.json").read_text())
    assert value["all_checks_pass"] and value["source_commit"] == commit
    print(
        "GRAPH_AUDIO_CONTROL="
        + json.dumps(
            {
                "session_id": value["session_id"],
                "chunks": len(value["compared"]),
                "all_checks_pass": True,
            }
        ),
        flush=True,
    )
