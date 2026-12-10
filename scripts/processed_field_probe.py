"""Installed-wheel processed-output field routing, using only retained sources."""

import argparse
from copy import deepcopy
from contextlib import redirect_stdout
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
PACKAGE = "experiments/spatial-processed-routing-v1"


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def targets():
    return json.loads((ROOT / PACKAGE / "targets.json").read_text())


def bindings(directory):
    from balag import jobs
    target = targets()
    actual = {name: jobs._hash_file(Path(directory) / (name + "-job.tar.gz")) for name in ("full", "selected")}
    assert sum(v["bytes"] for v in actual.values()) <= target["maximum_input_capsule_bytes"]
    assert actual == {name: {k: row[k] for k in ("bytes", "sha256")} for name, row in target["source_capsules"].items()}
    return actual


def prepare(output):
    from balag import jobs
    from scripts.qualification_transport import unpack

    target = targets()
    retained = target["source_retention"]
    output = Path(output).absolute()
    output.mkdir(parents=True, exist_ok=False)
    headers = {"Authorization": "token " + os.environ["BALAG_FORGEJO_TOKEN"], "User-Agent": "balag-processed-field-recovery/0.1"}
    with tempfile.TemporaryDirectory(prefix=".processed-field-input-", dir=output.parent) as folder:
        work = Path(folder)
        packet = work / "original.zip"
        url = (os.environ["GITHUB_SERVER_URL"] + "/api/v1/repos/" + os.environ["GITHUB_REPOSITORY"] + "/actions/artifacts/") + str(retained["artifact"]["id"]) + "/zip"
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as source, packet.open("xb") as sink:
            count = 0
            while block := source.read(1024**2):
                count += len(block)
                assert count <= retained["zip_bytes"] <= 32 * 1024**2
                sink.write(block)
        assert jobs._hash_file(packet) == {"bytes": retained["zip_bytes"], "sha256": retained["zip_sha256"]}
        wire = work / "return.tar.gz"
        with zipfile.ZipFile(packet) as stored:
            assert len(stored.namelist()) == len(set(stored.namelist()))
            assert stored.getinfo("return.tar.gz").file_size <= 32 * 1024**2
            with stored.open("return.tar.gz") as source, wire.open("xb") as sink:
                shutil.copyfileobj(source, sink, 1024**2)
        unpack(wire, work / "returned", retained["source_commit"])
        old = json.loads((work / "returned/native-attempt.json").read_text())
        assert old["all_checks_pass"]
        for name in ("full", "selected"):
            assert old["cases"][name]["capsule"] == target["source_capsules"][name]
            shutil.copyfile(work / "returned" / (name + "-job.tar.gz"), output / (name + "-job.tar.gz"))
    bindings(output)


def native(output, installed):
    from balag.spatial_binaural import _guard
    _guard()
    import balag
    from balag import jobs, job_transport, processed_source, spatial_processed_field as field
    from balag.spatial_field_stream_render import render_processed
    from balag.spatial_field_stream_export import read_export
    from balag.spatial_field_transport import export_capsule, import_capsule
    from balag.spatial_field_export import WAVS
    from unittest.mock import patch

    output, installed = Path(output).resolve(), Path(installed).resolve()
    assert Path(balag.__file__).parent == installed / "balag"
    target = targets()
    scene = json.loads((ROOT / PACKAGE / "scene.json").read_text())
    profile = json.loads((ROOT / PACKAGE / "profile.json").read_text())
    work = output.parent / "native-work"
    work.mkdir()
    mounted = Path(os.environ["BALAG_PROCESSED_FIELD_INPUT"])
    state = {"contract": "processed-field-native-v1", "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
             "cases": {}, "checks": {}, "outcome": "started", "all_checks_pass": False,
             "scope": target["scope"]}

    def save():
        write(output / "native-attempt.json", state)

    def wav_state(root):
        return {p.relative_to(root).as_posix(): [p.stat().st_ino, p.stat().st_mtime_ns, jobs._hash_file(p)]
                for p in root.rglob("*.wav")}

    save()
    try:
        assert shutil.disk_usage(work).free >= target["minimum_scratch_free_bytes"]
        assert jobs.implementation_identity()["identity"] == target["source_renderer_identity"]
        bindings(mounted)
        receiver = work / "receiver"
        state["receiver"] = field.snapshot_receiver(receiver)
        with patch("balag.job_worker.execute", side_effect=AssertionError("Source execution forbidden")), \
                patch("balag.render.render", side_effect=AssertionError("Source rendering forbidden")):
            for name in ("full", "selected"):
                row = target["source_capsules"][name]
                job = work / name
                job_transport.import_job(mounted / (name + "-job.tar.gz"), job,
                                         expected_job_id=row["job_id"], expected_sha256=row["sha256"])
                before = wav_state(job)
                manifest = processed_source.inspect(job)
                assert manifest["id"] == target["source_manifest_ids"][name]
                plan = field.plan(job, scene, profile, receiver)
                field.validate_plan(plan)
                if name == "selected":
                    refused = []
                    for mutation in ("clock", "missing_return", "post_master"):
                        changed = deepcopy(plan)
                        if mutation == "clock":
                            changed["clock"]["source_clock"]["original_frame_at_file_zero"] = 0
                        elif mutation == "missing_return":
                            changed["source_files"].pop("bus-room.wav")
                        else:
                            changed["mastering"]["source_master_gain"] = "apply_again"
                        changed["id"] = jobs.digest({k: v for k, v in changed.items() if k != "id"})
                        from balag.errors import BalagError
                        try:
                            field.validate_plan(changed)
                        except BalagError:
                            refused.append(mutation)
                        else:
                            raise AssertionError("Re-sealed false native plan accepted: " + mutation)
                    state["checks"]["actual_native_resealed_substitutions_refused"] = refused
                assert plan["scene_id"] == target["scene_id"] and plan["profile_id"] == target["profile_id"]
                assert plan["audition_gain_db"] == target["audition_gain_db"]
                directory = output / (name + "-field")
                rendered = render_processed(job, scene, profile, receiver, directory)
                assert rendered["execution"] == "complete"
                record, actual = read_export(directory)
                assert actual == plan
                assert max(v for r in record["observed"].values() for v in r["channel_sample_peak"]) < target["maximum_unmastered_sample_peak"]
                for role in ("stereo", "binaural"):
                    analysis = json.loads((directory / (role + "-analysis.json")).read_text())
                    assert analysis["metrics"]["true_peak_dbtp"] <= target["maximum_audition_true_peak_dbtp"]
                assert wav_state(job) == before
                original_field = wav_state(directory)
                again = render_processed(job, scene, profile, receiver, directory)
                assert again["execution"] == "not_started_complete_export" and wav_state(directory) == original_field
                capsule = export_capsule(directory, output / (name + "-field.tar.gz"), profile_version=3)
                state["cases"][name] = {"manifest": manifest, "plan": plan, "receipt": record,
                                        "capsule": capsule, "source_wavs_unchanged": True, "completed_noop": True}
                save()
        a, b = state["cases"]["full"], state["cases"]["selected"]
        assert a["plan"]["work"] == b["plan"]["work"]
        for role in WAVS:
            assert a["receipt"]["artifacts"][role]["geometry"]["pcm_sha256"] == b["receipt"]["artifacts"][role]["geometry"]["pcm_sha256"]
        for name in ("speaker-context.bin", "kernels.f32"):
            assert a["receipt"]["files"][name] == b["receipt"]["files"][name]
        state["checks"]["all_full_selected_pcm_and_context_equal"] = True
        restored = work / "restored-field"
        import_capsule(output / "selected-field.tar.gz", restored, expected_export_id=b["receipt"]["id"],
                       expected_sha256=b["capsule"]["sha256"], profile_version=3)
        assert read_export(restored) == (b["receipt"], b["plan"])
        # Fresh process: exact artifact recovery/no-op with all DSP imports denied.
        script = """import importlib.abc,json,sys
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','pyloudnorm','modal'}: raise AssertionError('DSP import forbidden: '+fullname)
sys.meta_path.insert(0,Deny())
from balag.spatial_field_stream_render import render_processed
r=render_processed(sys.argv[1],sys.argv[2],sys.argv[3],sys.argv[4],sys.argv[5])
assert r['execution']=='not_started_complete_export'
print(json.dumps(r))
"""
        before = wav_state(restored)
        command = [sys.executable, "-c", script, str(work / "selected"), str(ROOT / PACKAGE / "scene.json"),
                   str(ROOT / PACKAGE / "profile.json"), str(receiver), str(restored)]
        subprocess.check_output(command, env={**os.environ, "PYTHONPATH": str(installed)}, timeout=90)
        assert wav_state(restored) == before
        state["checks"]["artifact_recovery_fresh_process_noop_without_dsp"] = True
        state["loaded_balag_files"] = {name: str(Path(module.__file__).resolve()) for name, module in sys.modules.items()
                                       if name.startswith("balag") and getattr(module, "__file__", None)}
        assert all(Path(p).is_relative_to(installed / "balag") for p in state["loaded_balag_files"].values())
        assert sum(p.stat().st_size for p in output.rglob("*") if p.is_file()) <= target["maximum_return_expanded_bytes"]
        state.update(outcome="complete", all_checks_pass=True)
    except BaseException:
        state.update(outcome="failed", traceback=traceback.format_exc())
    finally:
        save()  # Output holds original completed/partial fields even on failure.
    return state["all_checks_pass"]


def child(output, *, native_script=None, gate_contract="processed-field-wheel-gate-v1", native_timeout=1200):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Wheel/native processed field qualification is remote-only")
    from scripts.spatial_public_wheel import build_install
    from scripts.ci_stream import run_checked
    from scripts.build_studio_public_probe import LogTee

    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    state = {"contract": gate_contract, "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
             "outcome": "started", "all_checks_pass": False}
    try:
        installed, wheel = build_install(ROOT, output.parent / "wheel-build", output, "current")
        state["installed_wheel"] = wheel
        write(output / "attempt.json", state)
        with (output / "native.log").open("w") as log, redirect_stdout(LogTee(log, sys.stdout)):
            run_checked(["nice", "-n", "10", sys.executable, "-u", str(Path(native_script or __file__).resolve()), "native",
                         "--output", str(output), "--installed", str(installed)], cwd=ROOT,
                        env={**os.environ, "PYTHONPATH": str(installed)}, timeout=native_timeout, phase="processed-field-native")
        assert json.loads((output / "native-attempt.json").read_text())["all_checks_pass"]
        state.update(outcome="complete", all_checks_pass=True)
    except BaseException:
        state.update(outcome="failed", traceback=traceback.format_exc())
    finally:
        write(output / "attempt.json", state)


def qualify(output, directory, *, input_check=None, modal_script="scripts/modal_processed_field_probe.py", controller_timeout=1800):
    from balag.production_remote import _modal
    from scripts.ci_stream import run_checked
    from scripts.qualify_spatial_field import observe
    from scripts.build_studio_public_probe import LogTee

    output, directory = Path(output).absolute(), Path(directory).resolve()
    (input_check or bindings)(directory)
    output.mkdir(parents=True, exist_ok=False)
    log = output / "controller.log"
    state = {"contract": "processed-field-controller-v1", "provider_stops": []}
    try:
        with log.open("w") as stream, redirect_stdout(LogTee(stream, sys.stdout)):
            run_checked([*_modal(), "run", modal_script, "--output", str(output / "return.tar.gz")],
                        cwd=ROOT, env={**os.environ, "BALAG_PROCESSED_FIELD_INPUT": str(directory)},
                        timeout=controller_timeout, phase="processed-field-controller")
        state["returncode"] = 0
    finally:
        apps = sorted(set(re.findall(r"\bap-[A-Za-z0-9]{22}\b", log.read_text())))
        state["provider_apps"] = apps
        for app in apps:
            state["provider_stops"].append(observe(app, "balag-spatial-field", wait=60))
        write(output / "controller.json", state)
    assert len(apps) == 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "child", "native", "qualify"))
    parser.add_argument("--output", required=True)
    parser.add_argument("--installed")
    parser.add_argument("--directory")
    args = parser.parse_args()
    if args.command == "native":
        raise SystemExit(0 if native(args.output, args.installed) else 1)
    if args.command == "qualify":
        qualify(args.output, args.directory)
    else:
        globals()[args.command](args.output)
