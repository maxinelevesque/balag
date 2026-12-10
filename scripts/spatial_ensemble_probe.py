"""Actual Honey ensemble gate, protected scene7PCM and bounded source recovery."""

import argparse
import importlib.abc
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import traceback
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PACKAGE = "experiments/spatial-ensemble-v1"


def targets():
    return json.loads((ROOT / PACKAGE / "targets.json").read_text())


def progress(event):
    from balag.progress import validate_event

    print("BALAG_PROGRESS=" + json.dumps(validate_event(event)), flush=True)


def step(phase, state):
    progress({"schema_version": 1, "phase": phase, "state": state})


def bindings(directory):
    from balag import jobs

    t = targets()
    values = {}
    for name, row in (
        ("source-input.tar.gz", t["preflight"]["input_capsule"]),
        ("legacy7-job.tar.gz", t["legacy7"]["capsule"]),
    ):
        values[name] = jobs._hash_file(Path(directory) / name)
        assert values[name] == {k: row[k] for k in ("bytes", "sha256")}
    assert sum(v["bytes"] for v in values.values()) <= t["maximum_input_bytes"]
    return values


def prepare(output):
    from balag import (
        jobs,
        job_native,
        circuit_native2 as native,
        processed_source_transport as transport,
    )
    from balag.project import load
    from scripts.processed_field_probe import prepare as old_prepare

    t = targets()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        root = Path(folder)
        row = t["native_retention"]
        header = {
            "Authorization": "token " + os.environ["BALAG_FORGEJO_TOKEN"],
            "User-Agent": "balag-ensemble-input/0.1",
        }
        packet = root / "native.zip"
        # CI task tokens work on the Actions API, not private web attachments.
        # These four frozen files equal the permanent native release exactly.
        with urllib.request.urlopen(
            urllib.request.Request(row["archive_download_url"], headers=header), timeout=60
        ) as source:
            raw = source.read(row["zip_bytes"] + 1)
        packet.write_bytes(raw)
        assert jobs._hash_file(packet) == {
            "bytes": row["zip_bytes"], "sha256": row["zip_sha256"]
        }
        bundle = root / "bundle"
        bundle.mkdir()
        seen = set()
        with zipfile.ZipFile(packet) as stored:
            assert stored.namelist() == [row["tar_member"]]
            assert stored.getinfo(row["tar_member"]).file_size == row["tar_bytes"]
            with stored.open(row["tar_member"]) as source, tarfile.open(
                fileobj=source, mode="r|gz"
            ) as archive:
                for member in archive:
                    if member.name not in row["files"]:
                        continue
                    assert member.name not in seen and member.isfile()
                    expected = row["files"][member.name]
                    assert member.size == expected["bytes"] <= 1024**2
                    path = bundle / Path(member.name).name
                    with archive.extractfile(member) as source, path.open("xb") as sink:
                        shutil.copyfileobj(source, sink, 1024**2)
                    assert jobs._hash_file(path) == expected
                    seen.add(member.name)
        assert seen == set(row["files"])
        project = load(ROOT / "examples/honey-in-the-wiring-lead-v3")
        selected = root / "native-selected"
        native.select(bundle, job_native.models(project), selected)
        job = root / "source"
        jobs.create_job(project.root, job, bars="49-54", stems=True, native_bundle=selected)
        capsule = transport.export_job(job, output / "source-input.tar.gz")
        assert all(
            capsule[k] == t["preflight"]["input_capsule"][k] for k in ("job_id", "bytes", "sha256")
        )
        old_prepare(root / "old")
        shutil.copyfile(root / "old/selected-job.tar.gz", output / "legacy7-job.tar.gz")
    bindings(output)


def save_checkpoint(job, output, work):
    """Keep the exact public capsule as bounded binary parts, including failure."""
    from balag import jobs
    from balag.cli import parser, dispatch

    packet = work / "source-checkpoint.tar.gz"
    row = dispatch(
        parser().parse_args(
            [
                "production",
                "processed-source-pack",
                str(job),
                "--output",
                str(packet),
                "--max-bytes",
                str(targets()["source_checkpoint_bound"]),
                "--json",
            ]
        )
    )
    folder = output / "source-checkpoint"
    folder.mkdir()
    parts = []
    with packet.open("rb") as source:
        while True:
            first = source.read(1024**2)
            if not first:
                break
            path = folder / ("part-" + str(len(parts)).zfill(3) + ".bin")
            with path.open("xb") as sink:
                sink.write(first)
                remaining = targets()["checkpoint_part_bytes"] - len(first)
                while remaining:
                    block = source.read(min(remaining, 1024**2))
                    if not block:
                        break
                    sink.write(block)
                    remaining -= len(block)
            parts.append({"file": path.relative_to(output).as_posix(), **jobs._hash_file(path)})
    assert sum(r["bytes"] for r in parts) == row["bytes"]
    return {
        "capsule": row,
        "parts": parts,
        "scope": "Exact public source capsule; complete stages plus bounded verified raw recovery on failure.",
    }


def restore_checkpoint(root, destination):
    from balag import jobs

    state = json.loads((root / "native-attempt.json").read_text())["source_checkpoint"]
    with destination.open("xb") as sink:
        for index, row in enumerate(state["parts"]):
            assert row["file"] == "source-checkpoint/part-" + str(index).zfill(3) + ".bin"
            assert jobs._hash_file(root / row["file"]) == {k: row[k] for k in ("bytes", "sha256")}
            with (root / row["file"]).open("rb") as source:
                shutil.copyfileobj(source, sink, 1024**2)
    assert jobs._hash_file(destination) == {k: state["capsule"][k] for k in ("bytes", "sha256")}
    return state["capsule"]


def raw(path):
    from scripts.verify_processed_source_probe import data_offset

    return Path(path).read_bytes()[data_offset(path) :]


def oracle(root, job):
    """Independent original-clock positions,40linear legs and actual source sum."""
    from balag.job_worker import _receipt_files
    from balag import jobs

    root, job = Path(root), Path(job)
    p = json.loads((root / "ensemble/plan.json").read_text())
    request = jobs._request(job)
    files = _receipt_files(job, request, "render")
    source = {n: raw(path) for n, path in files.items() if n.startswith(("stem-", "bus-"))}
    first, last = p["profile"]["output_frames"]
    origin = p["clock"]["source_clock"]["original_frame_at_file_zero"]
    field = raw(root / "ensemble/field.wav")
    dry = raw(root / "pre-master.wav")
    q = p["work"]["control_quantum_frames"]
    samples = set(range(first, last, targets()["oracle_stride_frames"]))
    samples.update(
        f
        for r in p["scene"]["sources"]
        for k in r.get("trajectory", [])
        for f in range(k["frame"] - 3, k["frame"] + 4)
        if first <= f < last
    )
    samples.update(range(first, min(first + 4, last)))
    samples.update(range(max(first, last - 4), last))

    def state(source, frame):
        keys = source.get("trajectory")
        if not keys:
            return source["position_m"], source["orientation_degrees"]["yaw"]
        index = min(max(i for i, k in enumerate(keys) if k["frame"] <= frame), len(keys) - 2)
        a, b = keys[index : index + 2]
        x = (frame - a["frame"]) / (b["frame"] - a["frame"])
        assert all(
            k["orientation_degrees"]["pitch"] == k["orientation_degrees"]["roll"] == 0 for k in keys
        )
        return [v + x * (w - v) for v, w in zip(a["position_m"], b["position_m"])], a[
            "orientation_degrees"
        ]["yaw"] + x * (b["orientation_degrees"]["yaw"] - a["orientation_degrees"]["yaw"])

    def coefficients(source, frame, offset):
        position, yaw = state(source, frame)
        angle = math.radians(yaw)
        x, y, z = (
            position[0] - math.sin(angle) * offset,
            position[1] + math.cos(angle) * offset,
            position[2],
        )
        distance = math.sqrt(x * x + y * y + z * z)
        return [
            1 / distance,
            y / (distance * distance),
            z / (distance * distance),
            x / (distance * distance),
        ]

    assert p["scene"]["poses"] == [
        {
            "id": "forward",
            "position_m": [0, 0, 0],
            "orientation_degrees": {"yaw": 0, "pitch": 0, "roll": 0},
        }
    ]
    error = 0.0
    for frame in sorted(samples):
        a = frame // q * q
        b = min(a + q, p["work"]["source_frames"] - 1)
        alpha = (frame - a) / (b - a)
        expected = [0.0] * 4
        for s in p["scene"]["sources"]:
            assert (
                len(s["signal"]["members"]) == 1
                and s["projection"]["kind"] == "stereo_pair_half_gain_v1"
            )
            member = s["signal"]["members"][0]
            name = (
                ("stem-" if member.startswith("track:") else "bus-") + member.split(":")[1] + ".wav"
            )
            data = struct.unpack_from("<2f", source[name], (frame - origin) * 8)
            width = s["projection"]["width_m"]
            for channel, offset in ((0, width / 2), (1, -width / 2)):
                left, right = coefficients(s, a, offset), coefficients(s, b, offset)
                for k in range(4):
                    expected[k] += 0.5 * data[channel] * (left[k] + alpha * (right[k] - left[k]))
        actual = struct.unpack_from("<4f", field, (frame - first) * 16)
        expected = struct.unpack("<4f", struct.pack("<4f", *expected))
        error = max(error, max(abs(a - b) for a, b in zip(actual, expected)))
    sum_error = 0.0
    count = len(dry) // 8
    for frame in range(0, count, targets()["oracle_stride_frames"]):
        expected = [
            math.fsum(struct.unpack_from("<2f", v, frame * 8)[c] for v in source.values())
            for c in (0, 1)
        ]
        actual = struct.unpack_from("<2f", dry, frame * 8)
        sum_error = max(sum_error, max(abs(a - b) for a, b in zip(actual, expected)))
    assert (
        error <= targets()["maximum_scalar_error"]
        and sum_error <= targets()["maximum_source_sum_error"]
    )
    return {
        "field_frames_checked": len(samples),
        "maximum_field_error": error,
        "source_sum_frames_checked": len(range(0, count, targets()["oracle_stride_frames"])),
        "maximum_source_sum_error": sum_error,
    }


def native(output, installed):
    from balag.spatial_binaural import _guard

    _guard()
    import balag
    import numpy as np
    from balag import jobs, job_transport, processed_source
    from balag.cli import parser, dispatch
    from balag.spatial_processed_field import snapshot_receiver
    from balag.spatial_field_stream import chunk_profile
    from balag.spatial_field_stream_export import read_export
    from balag.spatial_field_stream_render import render_processed
    from balag.job_worker import execute, _receipt_files
    from balag.project import digest
    from scripts.processed_field_probe import write
    from unittest.mock import patch

    output, installed = Path(output).resolve(), Path(installed).resolve()
    assert Path(balag.__file__).parent == installed / "balag"
    work = output.parent / "ensemble-work"
    work.mkdir()
    job = work / "source"
    t = targets()
    state = {
        "contract": "ensemble-native-v1",
        "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
        "outcome": "started",
        "checks": {},
        "all_checks_pass": False,
        "scope": t["scope"],
    }
    write(output / "native-attempt.json", state)
    try:
        assert jobs.implementation_identity()["identity"] == t["source_renderer_identity"]
        assert shutil.disk_usage(work).free >= t["minimum_scratch_free_bytes"]
        mounted = Path(os.environ["BALAG_PROCESSED_FIELD_INPUT"])
        bindings(mounted)
        input_row = t["preflight"]["input_capsule"]
        dispatch(
            parser().parse_args(
                [
                    "production",
                    "processed-source-unpack",
                    str(mounted / "source-input.tar.gz"),
                    "--output",
                    str(job),
                    "--job-id",
                    input_row["job_id"],
                    "--sha256",
                    input_row["sha256"],
                    "--json",
                ]
            )
        )
        receiver = work / "receiver"
        snapshot_receiver(receiver)
        legacy = work / "legacy7"
        r = t["legacy7"]["capsule"]
        step('legacy7', 'started')
        job_transport.import_job(
            mounted / "legacy7-job.tar.gz",
            legacy,
            expected_job_id=r["job_id"],
            expected_sha256=r["sha256"],
        )
        with (
            patch(
                "balag.job_worker.execute", side_effect=AssertionError("No legacy source execution")
            ),
            patch("balag.render.render", side_effect=AssertionError("No legacy source synthesis")),
        ):
            render_processed(
                legacy,
                ROOT / "experiments/spatial-processed-routing-v1/scene.json",
                ROOT / "experiments/spatial-processed-routing-v1/profile.json",
                receiver,
                output / "legacy7",
            )
        record, value = read_export(output / "legacy7")
        assert (
            value["scene_id"] == t["legacy7"]["scene_id"]
            and value["profile_id"] == t["legacy7"]["profile_id"]
        )
        assert {
            n: record["artifacts"][n]["geometry"]["pcm_sha256"] for n in t["legacy7"]["pcm"]
        } == t["legacy7"]["pcm"]
        assert all(record["files"][n] == v for n, v in t["legacy7"]["files"].items())
        state["checks"]["legacy7_all_six_PCM_context_and_kernels_exact_708"] = True
        step('legacy7', 'complete')
        write(output / "native-attempt.json", state)
        from balag.render_journal import RenderJournal

        record_progress = RenderJournal.record

        def report_progress(journal, event, cache_path=None):
            progress(event)
            return record_progress(journal, event, cache_path)

        with patch.object(RenderJournal, "record", report_progress):
            step('original-source-history', 'started')
            result = execute(job, stop_after="render")
        state["source_execution"] = {k: result[k] for k in ("executed", "reused", "runtime")}
        manifest = processed_source.inspect(job, max_bytes=jobs.MAX_METADATA)
        state["source_manifest"] = manifest
        step('original-source-history', 'complete')
        assert (
            manifest["source_id"] == t["preflight"]["source_id"] and len(manifest["outputs"]) == 20
        )
        request = jobs._request(job)
        files = _receipt_files(job, request, "render")
        renderer = json.loads(files["render.json"].read_text())["renderer"]
        key = renderer["automation_cache"]["master_mix"]
        a, b = manifest["clock"]["selected_original_frames"]
        dry = job / "render-cache" / ("crop8-" + digest([key, a, b]) + ".wav")
        assert dry.is_file()
        shutil.copyfile(dry, output / "pre-master.wav")
        aggregate = np.zeros((b - a, 2), dtype=np.float64)
        for row in manifest["outputs"]:
            aggregate += np.frombuffer(raw(files[row["file"]]), dtype="<f4").reshape(-1, 2)
        control = np.frombuffer(raw(output / "pre-master.wav"), dtype="<f4").reshape(-1, 2)
        sum_error = float(np.max(np.abs(aggregate - control)))
        nonlinear = float(
            np.max(
                np.abs(control - np.frombuffer(raw(files["mix.wav"]), dtype="<f4").reshape(-1, 2))
            )
        )
        assert (
            sum_error <= t["maximum_source_sum_error"]
            and nonlinear >= t["minimum_nonlinear_master_difference"]
        )
        state["checks"].update(
            actual_all_frame_pre_master_sum_error=sum_error,
            actual_nonlinear_master_difference=nonlinear,
        )
        before = jobs.artifacts(job)["artifacts"]
        profile = output / "profile.json"
        write(profile, chunk_profile(*t["preflight"]["field_output_frames"]))
        step('ensemble-field', 'started')
        with (
            patch(
                "balag.job_worker.execute",
                side_effect=AssertionError("Source execution denied during routing"),
            ),
            patch(
                "balag.render.render",
                side_effect=AssertionError("Source synthesis denied during routing"),
            ),
        ):
            dispatch(
                parser().parse_args(
                    [
                        "spatial",
                        "processed-field-render",
                        str(job),
                        "--scene",
                        str(ROOT / PACKAGE / "scene.json"),
                        "--profile",
                        str(profile),
                        "--receiver",
                        str(receiver),
                        "--output",
                        str(output / "ensemble"),
                        "--json",
                    ]
                )
            )
        record, value = read_export(output / "ensemble")
        step('ensemble-field', 'complete')
        assert value["work"]["ensemble_geometry"]["declared_physical_emitters"] == 40
        assert value["scene_id"] == t["preflight"]["scene_id"]
        assert jobs.artifacts(job)["artifacts"] == before
        state["field_receipt"], state["field_plan"] = record, value
        state["oracle"] = oracle(output, job)
        from balag.spatial_field_transport import export_capsule, import_capsule

        packet = export_capsule(output / "ensemble", output / "ensemble.tar.gz", profile_version=3)
        state["field_capsule"] = packet
        restored = work / "restored-field"
        import_capsule(
            output / "ensemble.tar.gz",
            restored,
            expected_export_id=record["id"],
            expected_sha256=packet["sha256"],
            profile_version=3,
        )
        assert read_export(restored) == (record, value)
        script = """import importlib.abc,sys
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','pyloudnorm','modal'}:raise AssertionError(fullname)
sys.meta_path.insert(0,Deny())
from balag.spatial_field_stream_render import render_processed
from balag import jobs
from pathlib import Path
root=Path(sys.argv[5]);before={p.name:(p.stat().st_ino,p.stat().st_mtime_ns,jobs._hash_file(p)) for p in root.iterdir()}
r=render_processed(*sys.argv[1:])
assert r['execution']=='not_started_complete_export'
assert before=={p.name:(p.stat().st_ino,p.stat().st_mtime_ns,jobs._hash_file(p)) for p in root.iterdir()}
"""
        subprocess.check_output(
            [
                sys.executable,
                "-c",
                script,
                str(job),
                str(ROOT / PACKAGE / "scene.json"),
                str(profile),
                str(receiver),
                str(restored),
            ],
            env={**os.environ, "PYTHONPATH": str(installed)},
            timeout=120,
        )
        state["checks"]["fresh_capsule_recovery_noop_without_DSP"] = True
        state["loaded_balag_files"] = {
            n: str(Path(m.__file__).resolve())
            for n, m in sys.modules.items()
            if n.startswith("balag") and getattr(m, "__file__", None)
        }
        assert all(
            Path(p).is_relative_to(installed / "balag")
            for p in state["loaded_balag_files"].values()
        )
        state.update(outcome="complete", all_checks_pass=True)
    except BaseException:
        state.update(outcome="failed", traceback=traceback.format_exc())
    finally:
        if job.exists():
            try:
                step('source-checkpoint', 'started')
                state["source_checkpoint"] = save_checkpoint(job, output, work)
                step('source-checkpoint', 'complete')
            except BaseException:
                state.update(
                    outcome="failed",
                    all_checks_pass=False,
                    checkpoint_traceback=traceback.format_exc(),
                )
        write(output / "native-attempt.json", state)
    assert (
        sum(p.stat().st_size for p in output.rglob("*") if p.is_file()) <= t["maximum_return_bytes"]
    )
    return state["all_checks_pass"]


def verify(directory, commit, output):
    class NoDSP(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in {
                "numpy",
                "scipy",
                "soundfile",
                "supriya",
                "modal",
                "pyloudnorm",
                "matplotlib",
            }:
                raise AssertionError(fullname)

    sys.meta_path.insert(0, NoDSP())
    from scripts.qualification_transport import unpack
    from scripts.verify_field_public import wheel_files
    from scripts.processed_field_probe import write
    from balag import processed_source_transport as transport, processed_source
    from balag.spatial_field_stream_export import read_export

    directory, output = Path(directory), Path(output)
    controller = json.loads((directory / "controller.json").read_text())
    assert (
        controller["returncode"] == 0
        and len(controller["provider_stops"]) == 1
        and controller["provider_stops"][0]["state"] == "stopped"
    )
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        root = Path(folder) / "returned"
        unpack(directory / "return.tar.gz", root, commit)
        attempt = json.loads((root / "attempt.json").read_text())
        state = json.loads((root / "native-attempt.json").read_text())
        assert (
            attempt["all_checks_pass"]
            and state["all_checks_pass"]
            and state["source_commit"] == commit
        )
        members = wheel_files(root, attempt["installed_wheel"], commit)
        packet = Path(folder) / "source.tar.gz"
        row = restore_checkpoint(root, packet)
        assert row["job_id"] == targets()["preflight"]["input_capsule"]["job_id"]
        job = Path(folder) / "source"
        transport.import_job(
            packet, job, expected_job_id=row["job_id"], expected_sha256=row["sha256"]
        )
        assert processed_source.inspect(job, max_bytes=262144) == state["source_manifest"]
        record, value = read_export(root / "ensemble")
        assert (record, value) == (state["field_receipt"], state["field_plan"])
        assert value["scene_id"] == targets()["preflight"]["scene_id"]
        assert value["profile"]["output_frames"] == targets()["preflight"]["field_output_frames"]
        legacy, _ = read_export(root / "legacy7")
        assert all(
            legacy["artifacts"][n]["geometry"]["pcm_sha256"] == v
            for n, v in targets()["legacy7"]["pcm"].items()
        )
        actual = oracle(root, job)
        assert actual == state["oracle"]
        assert state["checks"]["fresh_capsule_recovery_noop_without_DSP"]
    assert not {"numpy", "scipy", "soundfile", "supriya", "modal"} & sys.modules.keys()
    write(
        output,
        {
            "contract": "ensemble-independent-scalar-audit-v1",
            "source_commit": commit,
            "all_checks_pass": True,
            "installed_members": len(members),
            "oracle": actual,
            "native_checks": state["checks"],
            "source_checkpoint": row,
            "scope": targets()["scope"],
        },
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("prepare", "child", "native", "qualify", "verify"))
    p.add_argument("--output", required=True)
    p.add_argument("--directory")
    p.add_argument("--installed")
    p.add_argument("--commit")
    a = p.parse_args()
    if a.command == "native":
        raise SystemExit(0 if native(a.output, a.installed) else 1)
    elif a.command == "child":
        from scripts.processed_field_probe import child

        child(
            a.output,
            native_script=__file__,
            gate_contract="ensemble-installed-wheel-gate-v1",
            native_timeout=targets()["resource"]["native_timeout_seconds"],
        )
    elif a.command == "qualify":
        from scripts.processed_field_probe import qualify

        qualify(
            a.output,
            a.directory,
            input_check=bindings,
            modal_script="scripts/modal_spatial_ensemble_probe.py",
            controller_timeout=targets()["resource"]["controller_timeout_seconds"],
        )
    elif a.command == "verify":
        verify(a.directory, a.commit, a.output)
    else:
        prepare(a.output)
