"""Independent original-return/wheel/capsule and scalar PCM audit, without DSP libs."""

import argparse
import importlib.abc
import json
import math
from pathlib import Path
import struct
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
HEAVY = {"numpy", "scipy", "soundfile", "supriya", "modal", "matplotlib", "pyloudnorm"}


def data_offset(path):
    with Path(path).open("rb") as stream:
        stream.seek(12)
        for _ in range(128):
            name, size = struct.unpack("<4sI", stream.read(8))
            if name == b"data":
                return stream.tell()
            stream.seek(size + size % 2, 1)
    raise ValueError("No bounded PCM data chunk")


def verify(directory, commit, output):
    class NoDSP(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".", 1)[0] in HEAVY:
                raise AssertionError("Independent audit must not import " + fullname)

    sys.meta_path.insert(0, NoDSP())
    from balag import jobs, job_transport, processed_source
    from balag.spatial_media import wave_info
    from scripts.qualification_transport import unpack
    from scripts.verify_field_public import wheel_files

    directory, output = Path(directory), Path(output)
    control = json.loads((directory / "controller.json").read_text())
    assert control["returncode"] == 0 and len(control["provider_apps"]) == len(control["provider_stops"]) == 1
    assert control["provider_stops"][0]["app_id"] == control["provider_apps"][0]
    assert control["provider_stops"][0]["state"] == "stopped"
    target = json.loads((ROOT / "experiments/spatial-processed-source-v1/targets.json").read_text())
    with tempfile.TemporaryDirectory(prefix=".processed-source-audit-", dir=output.parent) as folder:
        work = Path(folder)
        returned = work / "returned"
        unpack(directory / "return.tar.gz", returned, commit)
        attempt = json.loads((returned / "attempt.json").read_text())
        native = json.loads((returned / "native-attempt.json").read_text())
        assert attempt["source_commit"] == native["source_commit"] == commit
        assert attempt["all_checks_pass"] and native["all_checks_pass"]
        wheel = wheel_files(returned, attempt["installed_wheel"], commit)
        for name, path in native["loaded_balag_files"].items():
            assert name.startswith("balag") and "/wheel-build/installed/balag/" in path
            member = "balag/" + path.split("/wheel-build/installed/balag/", 1)[1]
            assert member in wheel
        files, manifests = {}, {}
        for name in ("full", "selected"):
            row = native["cases"][name]
            assert row["executed"] == ([] if name == "full" else ["render"])
            if name == "full":
                assert "render" in row["reused"] and row["manifest"]["id"] == target["full_input_recovery"]["manifest_id"]
            packet = returned / (name + "-job.tar.gz")
            assert jobs._hash_file(packet) == {k: row["capsule"][k] for k in ("bytes", "sha256")}
            job = work / name
            job_transport.import_job(packet, job, expected_job_id=row["manifest"]["job_id"], expected_sha256=row["capsule"]["sha256"])
            actual = processed_source.inspect(job)
            assert actual == row["manifest"] and processed_source.plan(job) == row["plan"]
            assert [v["id"] for v in actual["outputs"]] == target["outputs"]
            with jobs._locked(job) as root:
                request = jobs._request(root)
                receipt = jobs._stage(root, "render", request, None)
                files[name] = {n: root / "objects" / receipt["object"] / n for n in receipt["files"] if n.endswith(".wav")}
                portable = json.loads((root / "objects" / receipt["object"] / "render.json").read_text())
                traces = {s["trace_artifact"]: s["trace_sha256"]
                          for s in portable["renderer"].get("dynamics", {}).get("stages", {}).values()
                          if "trace_artifact" in s}
                assert len(traces) == 1 and traces == row["auxiliary_traces"]
                assert set(receipt["files"]) == set(target["expected_stage_files"]) | traces.keys()
                assert all(receipt["files"][n]["sha256"] == sha for n, sha in traces.items())
            manifests[name] = actual
        start, end = target["selected_original_frames"]
        frames = end - start
        compared = {}
        for name in files["selected"]:
            with files["full"][name].open("rb") as original, files["selected"][name].open("rb") as cropped:
                original.seek(data_offset(files["full"][name]) + start * 8)
                cropped.seek(data_offset(files["selected"][name]))
                remaining = frames * 8
                while remaining:
                    n = min(65536, remaining)
                    a, b = original.read(n), cropped.read(n)
                    assert len(a) == len(b) == n and a == b
                    assert all(math.isfinite(v) for v, in struct.iter_unpack("<f", b))
                    remaining -= n
                compared[name] = frames
        dry = returned / "diagnostic-pre-master.wav"
        wave_info(dry, sample_rate=48000, frames=frames)
        from contextlib import ExitStack
        maximum, difference = 0.0, 0.0
        with ExitStack() as stack:
            paths = [files["selected"][n] for n in ("stem-harmony.wav", "stem-kick.wav", "bus-room.wav", "mix.wav")] + [dry]
            streams = [stack.enter_context(p.open("rb")) for p in paths]
            for stream, path in zip(streams, paths):
                stream.seek(data_offset(path))
            remaining = frames * 8
            while remaining:
                n = min(65536, remaining)
                raw = [s.read(n) for s in streams]
                assert all(len(b) == n for b in raw)
                rows = [struct.iter_unpack("<f", b) for b in raw]
                for a, b, c, m, d in zip(*rows):
                    values = [a[0], b[0], c[0], m[0], d[0]]
                    assert all(math.isfinite(v) for v in values)
                    maximum = max(maximum, abs(math.fsum(values[:3]) - values[4]))
                    difference = max(difference, abs(values[3] - values[4]))
                remaining -= n
        assert maximum <= target["maximum_premaster_sum_error"]
        assert difference > target["minimum_nonlinear_master_difference"]
        assert math.isclose(maximum, native["checks"]["premaster_sum_maximum_error"], abs_tol=1e-12)
        assert math.isclose(difference, native["checks"]["final_master_maximum_difference"], abs_tol=1e-12)
        assert compared == native["checks"]["all_selected_samples_equal_full_history"]
        assert native["checks"]["cache_audio_unchanged"] and native["checks"]["capsule_recovery_and_fresh_process_noop"]
    assert not HEAVY & sys.modules.keys()
    result = {"contract": "processed-source-independent-scalar-audit-v1", "source_commit": commit,
              "all_checks_pass": True, "installed_members": len(wheel), "exact_crop_frames": compared,
              "premaster_sum_maximum_error": maximum, "final_master_maximum_difference": difference,
              "manifest_ids": {k: v["id"] for k, v in manifests.items()},
              "scope": "Original source/wheel/transport and actual scalar PCM crop/sum audit without numerical/DSP libraries. Shared-output spatial routing/mastering and musical/device acceptance remain separate."}
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("directory", "commit", "output"):
        parser.add_argument("--" + name, required=True)
    verify(**vars(parser.parse_args()))
