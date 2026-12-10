"""Installed source-window pool gate against real accepted Honey742 PCM."""

import argparse
from contextlib import ExitStack, contextmanager, nullcontext
import importlib.abc
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PACKAGE = "experiments/spatial-window-pool-v1"
DENIED_PROCESSING = (
    "balag.backends.supercollider.SuperCollider.render_track",
    "balag.backends.supercollider.SuperCollider.render_performed_track",
    "balag.depth14.StreamingDepthProcessor.process",
    "balag.studio_stream23.StreamingStudioProcessor.process",
    "balag.gain_streaming.StreamingGainProcessor.process",
    "balag.effects_dynamic.StreamingEffectProcessor.process",
    "balag.track_effects.FfmpegTrackProcessor.process",
    "balag.mix.FfmpegMixProcessor.process",
)


@contextmanager
def deny_processing():
    from unittest.mock import patch
    with ExitStack() as stack:
        for method in DENIED_PROCESSING:
            stack.enter_context(patch(method, side_effect=AssertionError("Fresh source/effect processing denied")))
        yield


def targets():
    return json.loads((ROOT / PACKAGE / "targets.json").read_text())


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def bindings(directory):
    from balag import jobs
    t = targets()
    rows = {"reference.tar.gz": t["reference"]}
    rows.update({n+"-input.tar.gz": v for n, v in t["inputs"].items()})
    actual = {n: jobs._hash_file(Path(directory) / n) for n in rows}
    assert actual == {n: {k: v[k] for k in ("bytes", "sha256")} for n, v in rows.items()}
    assert sum(v["bytes"] for v in actual.values()) <= t["maximum_input_bytes"]
    return actual


def prepare(output):
    from balag import jobs, processed_source_transport as transport
    from scripts.qualification_transport import unpack
    from scripts.spatial_ensemble_probe import restore_checkpoint

    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    t, retained = targets(), targets()["source_retention"]
    headers = {"Authorization": "token " + os.environ["BALAG_FORGEJO_TOKEN"],
               "User-Agent": "balag-window-pool-input/0.1"}
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        work = Path(folder)
        packet = work / "original.zip"
        request = urllib.request.Request(retained["artifact"]["archive_download_url"], headers=headers)
        with urllib.request.urlopen(request, timeout=90) as source, packet.open("xb") as sink:
            count = 0
            while block := source.read(1024**2):
                count += len(block)
                assert count <= retained["zip_bytes"] <= 160*1024**2
                sink.write(block)
        assert jobs._hash_file(packet) == {"bytes": retained["zip_bytes"], "sha256": retained["zip_sha256"]}
        with zipfile.ZipFile(packet) as stored:
            assert len(stored.namelist()) == len(set(stored.namelist()))
            assert stored.getinfo("return.tar.gz").file_size <= 160*1024**2
            with stored.open("return.tar.gz") as source, (work / "return.tar.gz").open("xb") as sink:
                shutil.copyfileobj(source, sink, 1024**2)
        unpack(work / "return.tar.gz", work / "returned", retained["source_commit"])
        row = restore_checkpoint(work / "returned", output / "reference.tar.gz")
        assert row == t["reference"]
        reference = work / "reference"
        transport.import_job(output / "reference.tar.gz", reference,
            expected_job_id=row["job_id"], expected_sha256=row["sha256"])
        for name, bars in (("first", "49-54"), ("late", "48-55")):
            job = work / name
            jobs.create_job(reference / "source", job, bars=bars, stems=True, native_bundle=reference / "native")
            actual = transport.export_job(job, output / (name+"-input.tar.gz"))
            assert all(actual[k] == t["inputs"][name][k] for k in ("job_id", "bytes", "sha256"))
    bindings(output)


def overlap(first, late):
    """Compare every retained reference PCM byte against its late-file offset."""
    from balag import jobs, processed_source
    from balag.job_worker import _receipt_files
    from scripts.verify_processed_source_probe import data_offset

    before, after = processed_source.inspect(first), processed_source.inspect(late)
    a, b = before["clock"]["selected_original_frames"]
    c, d = after["clock"]["selected_original_frames"]
    assert c <= a < b <= d and set(before["files"]) == set(after["files"])
    left = _receipt_files(first, jobs._request(first), "render")
    right = _receipt_files(late, jobs._request(late), "render")
    checked = 0
    for name in before["files"]:
        with left[name].open("rb") as x, right[name].open("rb") as y:
            x.seek(data_offset(left[name]))
            y.seek(data_offset(right[name])+(a-c)*8)
            remaining = (b-a)*8
            while remaining:
                count = min(remaining, 1024**2)
                assert x.read(count) == y.read(count)
                remaining -= count
        checked += b-a
    return {"wave_files": len(before["files"]), "frames_per_file": b-a,
            "stereo_frames_compared": checked, "overlap_original_frames": [a, b], "all_PCM_bytes_equal": True}


def native(output, installed):
    from balag import jobs, processed_source, processed_source_transport as transport
    from balag.cli import parser, dispatch
    from balag.spatial_binaural import _guard
    import balag

    _guard()
    output, installed = Path(output).resolve(), Path(installed).resolve()
    assert Path(balag.__file__).parent == installed / "balag"
    t = targets()
    work = output.parent / "pool-work"
    work.mkdir()
    state = {"contract": "window-pool-native-v1", "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
             "outcome": "started", "all_checks_pass": False, "checks": {}, "capsules": {}}
    mounted = Path(os.environ["BALAG_PROCESSED_FIELD_INPUT"])
    try:
        assert jobs.implementation_identity()["identity"] == t["source_renderer_identity"]
        assert list(DENIED_PROCESSING) == t["denied_processing"]
        assert shutil.disk_usage(work).free >= t["minimum_scratch_free_bytes"]
        with deny_processing():
            pass  # Verify every actual backend/processor hook before expensive work.
        bindings(mounted)
        for name, row in (("reference", t["reference"]), *t["inputs"].items()):
            source = mounted / ("reference.tar.gz" if name == "reference" else name+"-input.tar.gz")
            transport.import_job(source, work / name, expected_job_id=row["job_id"], expected_sha256=row["sha256"])
        reference = processed_source.inspect(work / "reference")
        frozen = jobs.artifacts(work / "reference")
        def run(name):
            return dispatch(parser().parse_args(["production", "processed-window-work", str(work / name),
                                                "--pool", str(work / "pool"), "--json"]))
        state["first"] = run("first")
        first = processed_source.inspect(work / "first")
        assert set(first["files"]) == set(reference["files"]) and len(first["files"]) == 21
        assert {n: r["pcm_sha256"] for n, r in first["files"].items()} == t["reference_PCM"]
        assert all(first["files"][n]["pcm_sha256"] == reference["files"][n]["pcm_sha256"] for n in first["files"])
        state["checks"]["all21_first_PCM_hashes_exact_742"] = True
        first_artifacts = jobs.artifacts(work / "first")
        with deny_processing():
            state["late"] = run("late")
        late = processed_source.inspect(work / "late")
        assert first["source_runtime"] == late["source_runtime"]
        assert state["late"]["pool_after"]["hits"] >= t["minimum_late_cache_hits"]
        state["checks"]["late_synthesis_effect_and_gain_processing_denied"] = True
        state["overlap"] = overlap(work / "first", work / "late")
        assert jobs.artifacts(work / "first") == first_artifacts and jobs.artifacts(work / "reference") == frozen
        state["checks"]["prior_canonical_artifacts_preserved"] = True
        state["manifests"] = {"first": first, "late": late}
        for name in ("first", "late"):
            state["capsules"][name] = transport.export_job(work / name, output / (name+"-job.tar.gz"),
                max_bytes=t["source_capsule_maximum_bytes"])
        script = '''import importlib.abc,json,sys,hashlib
from pathlib import Path
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','modal','pyloudnorm','matplotlib'}:raise AssertionError(fullname)
sys.meta_path.insert(0,Deny())
from balag import processed_source_transport as transport
from balag.processed_window_worker import execute
root=Path(sys.argv[1]);row=json.loads(sys.argv[3])
transport.import_job(sys.argv[2],root,expected_job_id=row['job_id'],expected_sha256=row['sha256'])
def facts():
 result={}
 for p in root.rglob('*'):
  if p.is_file():
   with p.open('rb') as stream:sha=hashlib.file_digest(stream,'sha256').hexdigest()
   result[p.relative_to(root).as_posix()]=(p.stat().st_ino,p.stat().st_mtime_ns,sha)
 return result
before=facts()
result=execute(root,root.parent/'nonexistent-pool')
assert result['execution']=='not_started_complete_render'
after=facts()
assert before==after
print(json.dumps(result))
'''
        subprocess.check_output([sys.executable, "-c", script, str(work / "restored"),
            str(output / "late-job.tar.gz"), json.dumps(state["capsules"]["late"])],
            env={**os.environ, "PYTHONPATH": str(installed)}, timeout=180)
        state["checks"]["fresh_capsule_completed_noop_without_pool_or_DSP"] = True
        state["loaded_balag_files"] = {n: str(Path(m.__file__).resolve()) for n, m in sys.modules.items()
            if n.startswith("balag") and getattr(m, "__file__", None)}
        assert all(Path(p).is_relative_to(installed / "balag") for p in state["loaded_balag_files"].values())
        state.update(outcome="complete", all_checks_pass=True)
    except BaseException:
        state.update(outcome="failed", traceback=traceback.format_exc())
    finally:
        for name in ("first", "late"):
            if name not in state["capsules"] and (work / name).exists():
                try:
                    state["capsules"][name] = transport.export_job(work / name, output / (name+"-job.tar.gz"),
                        max_bytes=t["source_capsule_maximum_bytes"])
                except BaseException:
                    state.setdefault("checkpoint_failures", {})[name] = traceback.format_exc()
        write(output / "native-attempt.json", state)
    assert sum(p.stat().st_size for p in output.rglob("*") if p.is_file()) <= t["maximum_return_bytes"]
    return state["all_checks_pass"]


def verify(directory, commit, output):
    class NoDSP(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in {"numpy", "scipy", "soundfile", "supriya", "modal", "pyloudnorm", "matplotlib"}:
                raise AssertionError(fullname)
    sys.meta_path.insert(0, NoDSP())
    from scripts.qualification_transport import unpack
    from scripts.verify_field_public import wheel_files
    from balag import processed_source_transport as transport, processed_source

    directory = Path(directory)
    controller = json.loads((directory / "controller.json").read_text())
    assert controller["returncode"] == 0 and len(controller["provider_stops"]) == 1
    assert controller["provider_stops"][0]["state"] == "stopped"
    with tempfile.TemporaryDirectory(dir=Path(output).parent) as folder:
        root = Path(folder)
        unpack(directory / "return.tar.gz", root / "returned", commit)
        state = json.loads((root / "returned/native-attempt.json").read_text())
        attempt = json.loads((root / "returned/attempt.json").read_text())
        assert state["all_checks_pass"] and attempt["all_checks_pass"] and state["source_commit"] == commit
        members = wheel_files(root / "returned", attempt["installed_wheel"], commit)
        for name in ("first", "late"):
            row = state["capsules"][name]
            transport.import_job(root / ("returned/"+name+"-job.tar.gz"), root / name,
                expected_job_id=row["job_id"], expected_sha256=row["sha256"])
            assert processed_source.inspect(root / name) == state["manifests"][name]
        assert {n: r["pcm_sha256"] for n, r in state["manifests"]["first"]["files"].items()} == targets()["reference_PCM"]
        actual = overlap(root / "first", root / "late")
        assert actual == state["overlap"]
    assert not {"numpy", "scipy", "soundfile", "supriya", "modal"} & sys.modules.keys()
    write(output, {"contract": "window-pool-independent-audit-v1", "source_commit": commit,
        "all_checks_pass": True, "installed_members": len(members), "overlap": actual,
        "native_checks": state["checks"], "capsules": state["capsules"], "scope": targets()["scope"]})


def durable(output, cache_directory, case):
    """Small real sidechain/shared-return control for the new durable executor."""
    from balag import jobs, processed_source, processed_cached_worker as cached
    from balag.processed_window_worker import execute as ordinary
    from time import monotonic

    if case not in ("cold", "warm", "fader", "patch", "parallel"):
        raise ValueError("Unknown durable cache case")
    output = Path(output)
    output.mkdir()
    with tempfile.TemporaryDirectory(prefix="durable-stage-") as folder:
        work = Path(folder)
        source = work / "source"
        shutil.copytree(ROOT / "examples/spatial-processed-output-study", source)
        if case == "fader":
            file = source / "balag.toml"
            file.write_text(file.read_text().replace("gain_db = -9", "gain_db = -6"))
        if case == "patch":
            file = source / "instruments/held.toml"
            file.write_text(file.read_text().replace('op = "sine"', 'op = "saw"'))
        for name in ("reference", "candidate"):
            jobs.create_job(source, work / name, bars="1-3", stems=True)
        ordinary(work / "reference", work / "reference-pool")
        start = monotonic()
        with deny_processing() if case == "warm" else nullcontext():
            result = cached.execute(work / "candidate", work / "candidate-pool", cache_directory)
        elapsed = monotonic() - start
        reference = processed_source.inspect(work / "reference", max_bytes=jobs.MAX_METADATA)
        candidate = processed_source.inspect(work / "candidate", max_bytes=jobs.MAX_METADATA)
        expected = {n: r["pcm_sha256"] for n, r in reference["files"].items()}
        actual = {n: r["pcm_sha256"] for n, r in candidate["files"].items()}
        assert expected == actual
        if case == "cold":
            assert result["stages"]["synthesis"]["producer_calls"] == 2
        if case in ("warm", "fader", "parallel"):
            assert result["stages"]["synthesis"]["producer_calls"] == 0
            assert result["stages"]["synthesis"]["cache_hits"] == 2
        if case == "patch":
            assert result["stages"]["synthesis"]["producer_calls"] == 1
            assert result["stages"]["synthesis"]["cache_hits"] == 1
        value = {
            "contract": "durable-stage-audio-control-v1",
            "case": case,
            "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
            "source_id": candidate["source_id"],
            "pcm_sha256": actual,
            "fresh_reference_pcm_equal": True,
            "cached_execution_seconds": elapsed,
            "result": result,
            "all_checks_pass": True,
        }
        write(output / "attempt.json", value)
    return value

def parallel_prepare(output):
    from balag import jobs, processed_source_transport as transport
    from balag.render_raw_tasks import prepare

    output = Path(output)
    output.mkdir()
    source = ROOT / "examples/spatial-processed-output-study"
    jobs.create_job(source, output / "pending-job", bars="1-3", stems=True)
    binding, plans = prepare(output / "pending-job")
    capsule = transport.export_job(output / "pending-job", output / "input.tar.gz")
    write(output / "plans.json", {"binding": binding, "plans": plans, "capsule": capsule})


def compiled_source_control(output):
    """Actual typed source DAG against fresh legacy PCM; no distributed-speed claim."""
    from dataclasses import asdict
    from time import monotonic
    from unittest.mock import patch
    from balag.backends.supercollider import SuperCollider
    from balag.bus_render import _ffmpeg_version
    from balag.project import load, digest
    from balag.render import render, raw_track_keys
    from balag.render_compile import source as compile_source
    from balag.render_plan import lower, schedule
    from balag.render_source_ops import SourceOps, execute_serial

    output = Path(output)
    output.mkdir()
    project = load(ROOT / "examples/spatial-processed-output-study")
    backend = SuperCollider()
    identity = backend.identity()
    runtime = digest({"backend": identity, "ffmpeg": _ffmpeg_version()})
    reference = render(project, stems=True, backend=backend, cache_directory=output.parent / "compiled-reference")
    started = monotonic()
    compiled = compile_source(project, backend_identity=identity, runtime_id=runtime)
    compile_seconds = monotonic() - started
    expected_keys = raw_track_keys(project, [t["id"] for t in project.tracks], identity)
    assert {v["track_id"]: v["raw_key"] for v in compiled.fragments.values()} == expected_keys
    # A genuinely empty source directory proves that no TOML/regions are needed.
    assets = output.parent / "compiled-assets"
    assets.mkdir()
    started = monotonic()
    with patch("balag.project.load", side_effect=AssertionError("DSP reloaded source")), patch(
        "balag.performance15.compile_performance", side_effect=AssertionError("DSP recompiled performance")
    ):
        ops = SourceOps(compiled, asset_root=assets, work=output.parent / "compiled-ops",
                        backend=backend, runtime_id=runtime)
        actual, outcomes = execute_serial(compiled, ops)
    execution_seconds = monotonic() - started
    pairs = compare_compiled_contributions(project, reference, actual, output)
    calls = lower(compiled.plan)
    value = {"contract": "compiled-source-audio-control-v1", "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
             "source_id": project.identity, "logical_plan_id": compiled.plan.identity,
             "logical_nodes": len(compiled.plan.nodes), "fused_calls": len(calls),
             "completed_nodes": outcomes, "raw_keys": expected_keys, "pairs": pairs,
             "compilation_seconds": compile_seconds, "serial_graph_seconds": execution_seconds,
             "declared_schedule": schedule(calls), "all_checks_pass": True,
             "scope": "Actual serial execution of typed source operations, independent legacy reference; no Modal-call overlap, cache/recovery or full spatial integration claim."}
    write(output / "logical-plan.json", asdict(compiled.plan))
    write(output / "physical-plan.json", [asdict(c) for c in calls])
    write(output / "attempt.json", value)
    return value


def compare_compiled_contributions(project, reference, actual, output):
    from hashlib import sha256
    from scripts.verify_processed_source_probe import data_offset

    output = Path(output)
    pcm = output / "pcm"
    pcm.mkdir()
    pairs = {}
    for name, audio in actual.items():
        group, item = name.split(":")
        expected = Path(reference["stems" if group == "track" else "bus_stems"][item])
        facts = {}
        for variant, path in (("reference", expected), ("compiled", audio.path)):
            target = pcm / (name.replace(":", "-") + "-" + variant + ".wav")
            shutil.copyfile(path, target)
            with target.open("rb") as stream:
                stream.seek(data_offset(target))
                payload = stream.read()
            facts[variant] = {"file": str(target.relative_to(output)), "pcm_bytes": len(payload),
                              "pcm_sha256": sha256(payload).hexdigest()}
        assert facts["reference"]["pcm_sha256"] == facts["compiled"]["pcm_sha256"], name
        assert facts["reference"]["pcm_bytes"] == facts["compiled"]["pcm_bytes"] == round(project.duration_seconds*48000)*8
        pairs[name] = facts
    return pairs


def compiled_cache_matrix_source(original, output, case, nonce):
    """One frozen isolated fixture shared across cold/warm/edit cases; no DSP."""
    from balag.authoring import read_source, _dump_toml
    from balag.project import load

    if type(nonce) is not int or not 1 <= nonce < 2**31 or case not in ('cold', 'warm', 'fader', 'scene', 'patch'):
        raise ValueError('Invalid frozen spatial cache matrix input')
    shutil.copytree(original, output)
    value = read_source(output)
    # This real, finite patch change isolates computation keys from prior runs.
    # It is identical in every case and retained in the matrix's predeclared input.
    for patch in value['instruments'].values():
        patch['envelope']['attack'] += nonce*1e-13
    if case == 'fader':
        value['config']['buses'][0]['gain_db'] += 3
    elif case == 'patch':
        value['instruments']['held']['nodes'][0]['op'] = 'saw'
    (output/'balag.toml').write_text(_dump_toml(value['config']))
    for name, patch in value['instruments'].items():
        (output/'instruments'/f'{name}.toml').write_text(_dump_toml(patch))
    return load(output)


def compiled_spatial_reference(root, project, base, scene_override=None):
    """Genuine serial ordinary-job/field/master reference on the existing fixture."""
    from balag import jobs, spatial_master, spatial_processed_sequence as sequence
    from balag import spatial_processed_session as session
    from balag.job_worker import _receipt_files

    job = root / "spatial-reference-job"
    jobs.create_job(project.root, job, bars="1-4", stems=True)
    scene = (json.loads((root / "experiments/spatial-processed-routing-v1/scene.json").read_text())
             if scene_override is None else json.loads(json.dumps(scene_override)))
    scene.update(schema_version=8, duration_seconds=8, control_quantum_frames=1024)
    for row in scene["sources"]:
        row["signal"]["source_id"] = project.identity
    intent = sequence.plan([job], scene, bars="1-3", checkpoint_frames=96000,
                           master_profile=spatial_master.immersive_profile())
    sequence.save(intent, root / "spatial-reference-intent")
    # Legacy session publication requires renameat2, which Modal Volume does not
    # implement. Build the reference in local scratch; share only closed bytes.
    legacy = root / "spatial-reference-session"
    created = session.create(root / "spatial-reference-intent", "/graph-input/receiver", legacy,
                             expected_intent_id=intent["id"])
    result = session.work(legacy, expected_id=created["session_id"], pool=root / "spatial-reference-pool",
                          source_jobs=[job])
    assert result["complete"]
    shutil.copytree(legacy, base / "legacy")
    legacy = base / "legacy"
    source_job = legacy / "sources" / intent["chunks"][0]["source_job_id"]
    files = _receipt_files(source_job, jobs._request(source_job), "render")
    reference = {"stems": {name.removeprefix("stem-").removesuffix(".wav"): str(path)
                            for name, path in files.items() if name.startswith("stem-")},
                 "bus_stems": {name.removeprefix("bus-").removesuffix(".wav"): str(path)
                               for name, path in files.items() if name.startswith("bus-")}}
    return reference, scene


def compare_compiled_spatial(legacy, compiled, values, storage, output):
    from balag import jobs, render_calls as calls, spatial_master_stage as master
    from balag.spatial_field_stream_export import read_export

    progress = json.loads((legacy / "progress.json").read_text())
    compared = {}
    for index in range(3):
        field, plan = read_export(legacy / "chunks" / str(index) / "field")
        record, _ = master.read_export(legacy / "chunks" / str(index) / "master")
        actual_field = calls._decode(values["field/" + str(index)], storage, compiled, {})
        block = calls._decode(values["master/" + str(index)], storage, compiled, {})
        assert jobs._hash_file(actual_field.path) == field["files"]["field.wav"]
        assert jobs._hash_file(block.audio.path) == record["files"]["speakers.wav"]
        directory = legacy / "chunks" / str(index) / "master"
        assert block.state_in == json.loads((directory / "state-in.json").read_text())
        assert block.state_out == json.loads((directory / "state-out.json").read_text())
        compared[str(index)] = {"frames": plan["profile"]["output_frames"],
            "field": field["files"]["field.wav"], "master": record["files"]["speakers.wav"],
            "state_in_id": block.state_in["id"], "state_out_id": block.state_out["id"],
            "legacy_capsules": {kind: progress["packets"][kind + "-" + str(index)]["capsule"]
                                for kind in ("field", "master")}}
    return {"contract": "compiled-spatial-legacy-comparison-v1", "chunks": compared,
            "all_checks_pass": True,
            "scope": "Actual original-clock FOA and final12-channel PCM plus exact checkpoints against genuine serial capsules; no native study, programme export or listening acceptance."}


def audit_compiled_spatial(root, result, details):
    from balag import jobs, render_calls as calls, spatial_field_transport, spatial_master_transport
    from balag.spatial_field_stream_export import read_export as field_read
    from balag import spatial_master_stage as master
    from balag.render_production_ops import inspect_master
    from balag.render_plan import lower

    storage = root / "store"
    base = storage / "compiled-executions" / result["execution"]
    compiled = calls.read_compiled(base / "compiled", expected_id=result["plan_id"])
    assert compiled.plan.provenance["production"]["history_original_frames"] == [0, 288000]
    # Nine calls under the original lowering; ordered-chain fusion (2026-12-09) merges masters.
    assert len(lower(compiled.plan, chains=frozenset())) == 9 and len(compiled.plan.nodes) == 36
    checked, previous = {}, None
    with tempfile.TemporaryDirectory(dir=root.parent) as folder:
        for index, expected in result["spatial"]["chunks"].items():
            index = int(index)
            exports = {}
            for kind in ("field", "master"):
                capsule = expected["legacy_capsules"][kind]
                packet = base / "legacy/packets" / (kind + "-" + str(index) + ".tar.gz")
                assert jobs._hash_file(packet) == {k: capsule[k] for k in ("bytes", "sha256")}
                output = Path(folder) / (kind + "-" + str(index))
                transport = spatial_field_transport if kind == "field" else spatial_master_transport
                transport.import_capsule(packet, output, expected_export_id=capsule["artifact_id"],
                    expected_sha256=capsule["sha256"], **({"profile_version": 3} if kind == "field" else {}))
                exports[kind] = output
            field, field_plan = field_read(exports["field"])
            record, master_plan = master.read_export(exports["master"])
            assert field["files"]["field.wav"] == expected["field"]
            assert record["files"]["speakers.wav"] == expected["master"]
            assert record["state_in_id"] == expected["state_in_id"] and record["state_out_id"] == expected["state_out_id"]
            assert field_plan["profile"]["output_frames"] == master_plan["output_original_frames"] == expected["frames"]
            if previous is not None:
                assert master_plan["predecessor_id"] == previous["id"] and record["state_in_id"] == previous["state_out_id"]
            previous = record
            actual = details["spatial_outputs"]
            block = calls._decode(actual["master/" + str(index)], storage, compiled, {}, promoted=True)
            audio = calls._decode(actual["field/" + str(index)], storage, compiled, {}, promoted=True)
            assert jobs._hash_file(audio.path) == expected["field"]
            assert jobs._hash_file(block.audio.path) == expected["master"]
            node = next(n for n in compiled.plan.nodes if n.id == "master/" + str(index))
            inspect_master(block, node.parameters)
            assert block.state_in == json.loads((exports["master"] / "state-in.json").read_text())
            assert block.state_out == json.loads((exports["master"] / "state-out.json").read_text())
            checked[str(index)] = {k: expected[k] for k in ("frames", "field", "master", "state_in_id", "state_out_id")}
    assert set(checked) == {"0", "1", "2"}
    return checked


def compiled_provider_evidence(directory):
    """A closed archive is auditable independently of provider termination."""
    from balag.bounded_io import read_json
    from scripts.expanded_transport import validate_commit

    directory = Path(directory)
    provider = read_json(directory / 'provider.json', 4096)
    validate_commit(provider['commit'])
    stopped_path = directory / 'provider-stopped.json'
    stopped = read_json(stopped_path, 4096) if stopped_path.exists() or stopped_path.is_symlink() else None
    if stopped is not None:
        assert stopped['state'] == 'stopped' and stopped['app_id'] == provider['app_id']
    return provider, stopped


def check_spatial_matrix_cache_outcomes(case, outcomes):
    """Independent fixed-fixture expectations, not producer dependency traversal."""
    kick = {'raw/kick', 'insert/kick', 'send/kick/room', 'contribution/track/kick'}
    source = kick | {'raw/harmony', 'insert/harmony', 'send/harmony/room',
        'contribution/track/harmony', 'bus-input/room', 'return-fx/room', 'contribution/bus/room'}
    spatial = {f'{kind}/{index}' for kind in ('field', 'master') for index in range(3)}
    all_nodes = source | spatial
    expected = {'cold': all_nodes, 'warm': set(), 'fader': spatial | {'contribution/bus/room'},
                'scene': spatial, 'patch': all_nodes - kick}
    assert case in expected and set(outcomes) == all_nodes
    assert set(outcomes.values()) <= {'hit', 'miss'}
    assert {name for name, status in outcomes.items() if status == 'miss'} == expected[case]


def verify_compiled(directory, output):
    """Independent byte/header/finite-PCM/installed-source audit; never imports DSP."""
    from dataclasses import asdict
    from balag import jobs
    from balag.render_plan import from_document, lower
    from scripts.expanded_transport import MAX_ARCHIVE_BYTES
    from scripts.qualification_transport import unpack
    from scripts.verify_field_public import wheel_files

    directory = Path(directory)
    provider, stopped = compiled_provider_evidence(directory)
    commit = provider["commit"]
    receipt = json.loads((directory / "return-receipt.json").read_text())
    actual_archive = jobs._hash_file(directory / "return.tar.gz", maximum=MAX_ARCHIVE_BYTES)
    assert all(receipt[k] == actual_archive[k] for k in ("bytes", "sha256"))
    with tempfile.TemporaryDirectory(dir=Path(output).parent) as folder:
        root = Path(folder) / "returned"
        unpack(directory / "return.tar.gz", root, commit)
        result = json.loads((root / "attempt.json").read_text())
        assert result["all_checks_pass"] and result["source_commit"] == commit
        wheel = json.loads((root / "installed-wheel.json").read_text())
        members = wheel_files(root, wheel, commit)
        distributed = result["contract"] == "compiled-distributed-source-control-v1"
        if distributed:
            assert result['ownership']['app_id'] == provider['app_id']
        details = {}
        if distributed:
            plan, details = audit_compiled_calls(root, result)
            calls = lower(plan)
        else:
            document = json.loads((root / "logical-plan.json").read_text())
            document.update(contract="render-logical-plan-v1", id=result["logical_plan_id"])
            plan = from_document(document, expected_id=result["logical_plan_id"])
            assert set(result["completed_nodes"]) == {n.id for n in plan.nodes}
            assert len(result["completed_nodes"]) == len(plan.nodes) == result["logical_nodes"]
            calls = json.loads((root / "physical-plan.json").read_text())
            assert json.loads(json.dumps([asdict(c) for c in lower(plan)])) == calls
            assert len(calls) == result["fused_calls"]
        if result.get("spatial"):
            checked = audit_compiled_spatial(root, result, details)
        else:
            checked = verify_compiled_pairs(root, result, plan)
        if distributed and not result.get("spatial"):
            for name, row in checked.items():
                actual = details["final_outputs"][name]
                assert row["compiled"]["wave_sha256"] == actual["fact"]["sha256"]
    assert not {"numpy", "scipy", "soundfile", "supriya", "modal"} & sys.modules.keys()
    value = {"contract": "compiled-source-independent-audit-v1", "source_commit": commit,
             "provider_stopped": stopped, "provider_app_id": provider['app_id'],
             "installed_members": len(members), "logical_plan_id": plan.identity,
             "logical_nodes": len(plan.nodes), "fused_calls": len(calls), "pairs": checked,
             "distributed": details,
             "all_checks_pass": True,
             "scope": ("Actual compiled field/master PCM, exact checkpoints, cache outcomes and installed code on the small fixture; no native-study, programme export or complete-beta claim."
                       if result.get("spatial") else
                       "Actual distributed call closure, declared cache outcomes, source PCM and installed code; no spatial or complete-beta claim."
                       if distributed else "Actual source-contribution PCM/finite geometry and exact installed code; no distributed-call, cache, spatial or complete-beta claim.")}
    write(output, value)
    return value


def verify_compiled_pairs(root, result, plan):
    from hashlib import sha256
    import math
    import struct
    from balag.render_journal import _wav_receipt
    from scripts.verify_processed_source_probe import data_offset

    checked = {}
    for name, pair in result["pairs"].items():
        geometry = plan.outputs[name].type
        assert geometry.start_frame == 0 and geometry.channels == 2
        rows = {}
        for variant in ("reference", "compiled"):
            fact = pair[variant]
            path = root / fact["file"]
            assert path.parent == root / "pcm"
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                wave = _wav_receipt(fd, path.name, geometry.sample_rate, geometry.end_frame)
            finally:
                os.close(fd)
            hashed, count = sha256(), 0
            with path.open("rb") as stream:
                stream.seek(data_offset(path))
                while block := stream.read(65536*8):
                    assert all(math.isfinite(v[0]) for v in struct.iter_unpack("<f", block))
                    hashed.update(block)
                    count += len(block)
            assert count == geometry.end_frame*8 == fact["pcm_bytes"]
            assert hashed.hexdigest() == fact["pcm_sha256"]
            rows[variant] = {"wave_sha256": wave["sha256"], "pcm_sha256": hashed.hexdigest(),
                             "pcm_bytes": count, "finite": True}
        assert rows["reference"]["pcm_sha256"] == rows["compiled"]["pcm_sha256"]
        checked[name] = rows
    assert set(checked) == set(plan.outputs)
    return checked


def audit_compiled_calls(root, result):
    from balag import jobs, render_calls as calls
    from balag.render_plan import lower
    def content(value):
        if isinstance(value, list):
            return [content(v) for v in value]
        if isinstance(value, dict):
            receipt = {"policy", "content", "outcome", "binding"} <= value.keys()
            return {k: content(v) for k, v in value.items()
                    if not (receipt and k == "binding") and not (value.get("kind") == "audio" and k == "file")}
        return value

    storage = root / "store"
    base = storage / "compiled-executions" / result["execution"]
    request = calls._sealed(base / "request.json", result["request_id"])
    assert jobs._hash_file(base / "engine.tar.gz", maximum=32*1024**2) == request["engine"]
    assert request["source_commit"] == result["source_commit"]
    compiled = calls.read_compiled(base / "compiled", expected_id=result["plan_id"])
    if request.get("engine_id"):
        from balag.project import digest

        engine = storage / "compiled-engines" / request["engine_id"]
        descriptor = calls._sealed(engine / "request.json", request["engine_id"])
        assert descriptor["engine"] == request["engine"]
        assert jobs._hash_file(engine / "engine.tar.gz", maximum=32*1024**2) == descriptor["engine"]
        assert descriptor["runtime_id"] == digest(compiled.plan.provenance["runtime_binding"])
        assert all(n.runtime == descriptor["runtime_id"] for n in compiled.plan.nodes)
    values, intervals, provider_tasks, records, cache_outcomes = {}, {}, set(), {}, {}
    admitted = [e for e in result["events"] if e["event"] == "admitted"]
    physical = {c.id: c for c in lower(compiled.plan)}
    assert {e["call"] for e in admitted} == set(physical) == set(result["calls"])
    for row in admitted:
        path = base / "calls" / row["call"].replace(":", "-") / row["slot"]
        if row.get('worker_attempt') is not None:
            assert isinstance(row['worker_attempt'],str) and re.fullmatch('[a-f0-9]{32}',row['worker_attempt'])
            path = path/'attempts'/row['worker_attempt']
        task, call = calls.read_task(compiled, path / "input", expected_id=row["task_id"])
        assert set(call.dependencies) <= records.keys()
        assert content(task["inputs"]) == content({n: values[n] for n in calls.external_refs(compiled, call)})
        record = calls.read_result(compiled, path / "output", task_directory=path / "input",
            expected_task_id=row["task_id"], expected_result_id=row["result_id"], storage=storage)
        if record["contract"] == "compiled-call-result-v2":
            from balag.render_node_cache import Cache

            cache = Cache(storage)
            by_id = {n.id: n for n in compiled.plan.nodes}
            for name, outcome in record["cache_records"].items():
                found = cache.lookup(by_id[name], outcome["key"])
                assert found is not None and content(found[0]["output"]) == content(record["outputs"][name])
                assert found[0]["traces"] == outcome["traces"] and found[0]["identities"] == outcome["identities"]
                assert set(found[0]["sidecars"]) == set(outcome["sidecars"])
                assert all(record["sidecars"][n] == fact for n, fact in found[0]["sidecars"].items())
                cache_outcomes[name] = {"key": outcome["key"], "status": outcome["status"]}
        intervals[call.id] = (record["started_utc_ns"], record["finished_utc_ns"])
        provider_tasks.add(record["provider_task_id"])
        records[call.id] = record["id"]
        values.update(record["outputs"])
        for parent in call.dependencies:
            assert intervals[parent][1] <= intervals[call.id][0]
    assert len(values) == result["logical_nodes"] == len(compiled.plan.nodes)
    submissions = [e for e in result["events"] if e["event"] == "submitted"]
    if result["recovery"]:
        assert not submissions and len([e for e in result["events"] if e["event"] == "recovered"]) == len(physical)
    else:
        assert len(submissions) == len(physical)
    case = result.get("cache_case", "off")
    misses = {name for name, value in cache_outcomes.items() if value["status"] == "miss"}
    if result.get('matrix_nonce') is not None:
        assert result.get('spatial')
        actual = {name: value['status'] for name, value in cache_outcomes.items()}
        assert actual == result['cache_outcomes']
        check_spatial_matrix_cache_outcomes(case, actual)
    elif case == "cold":
        from balag.render_node_cache import OPS
        assert len(misses) == len(cache_outcomes) == sum(n.operation in OPS for n in compiled.plan.nodes)
    elif case == "warm":
        assert not misses and len(cache_outcomes) == 11
    elif case == "fader":
        assert misses == {"contribution/bus/room"} and len(cache_outcomes) == 11
    elif case == "patch":
        assert {n for n in misses if n.startswith("raw/")} == {"raw/harmony"}
        assert {"raw/kick", "insert/kick", "send/kick/room", "contribution/track/kick"}.isdisjoint(misses)
    elif case == "spatial":
        assert len(cache_outcomes) == 17
        assert misses <= {f"{kind}/{i}" for kind in ("field", "master") for i in range(3)}
    overlap = max((max(0, min(a[1], b[1])-max(a[0], b[0]))/1e9
                   for ka, a in intervals.items() for kb, b in intervals.items() if ka < kb), default=0)
    return compiled.plan, {"closed_calls": records, "new_submissions": len(submissions),
        "recovery": result["recovery"], "producer_containers": sorted(provider_tasks),
        "maximum_call_execution_overlap_seconds": overlap,
        "graph_seconds": result["graph_seconds"],
        "cache_case": case, "cache_outcomes": cache_outcomes, "engine_id": result.get("engine_id"),
        **({"spatial_outputs": {name: value for name, value in values.items()
                               if name.startswith(("field/", "master/"))}} if result.get("spatial") else {}),
        "final_outputs": {name: values[v.ref.node] for name, v in compiled.plan.outputs.items()}}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "child", "native", "qualify", "verify", "verify-compiled"))
    for name in ("output", "directory", "installed", "commit"):
        parser.add_argument("--"+name, required=name == "output")
    args = parser.parse_args()
    if args.command == "native":
        raise SystemExit(0 if native(args.output, args.installed) else 1)
    elif args.command == "child":
        from scripts.processed_field_probe import child
        child(args.output, native_script=__file__, gate_contract="window-pool-installed-wheel-v1",
              native_timeout=targets()["resources"]["native_timeout_seconds"])
    elif args.command == "qualify":
        from scripts.processed_field_probe import qualify
        qualify(args.output, args.directory, input_check=bindings, modal_script="scripts/modal_window_pool_probe.py",
                controller_timeout=targets()["resources"]["controller_timeout_seconds"])
    elif args.command == "verify":
        verify(args.directory, args.commit, args.output)
    elif args.command == "verify-compiled":
        verify_compiled(args.directory, args.output)
    else:
        prepare(args.output)
