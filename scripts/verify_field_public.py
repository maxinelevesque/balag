"""Independent retained-return/wheel/golden-byte audit; no DSP or provider creation."""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
TARGET = "experiments/spatial-field-public-v1/targets.json"


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def sealed(value, key="id"):
    assert value[key] == digest({k: v for k, v in value.items() if k != key})
    return value


def git(commit, name):
    assert re.fullmatch("[a-f0-9]{40}", commit)
    assert not PurePosixPath(name).is_absolute() and ".." not in PurePosixPath(name).parts
    return subprocess.check_output(["git", "show", commit + ":" + name], cwd=ROOT)


def wheel_files(directory, value, commit):
    from balag import jobs

    path = directory / value["file"]
    assert jobs._hash_file(path) == {k: value[k] for k in ("bytes", "sha256")}
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names)) < 2048
        members = {
            n: hashlib.sha256(archive.read(n)).hexdigest()
            for n in names
            if n.startswith("balag/") and not n.endswith("/")
        }
        assert members == value["members"]
        for name, hashed in members.items():
            suffix = name.removeprefix("balag/")
            source = suffix if suffix.startswith("native/") else "src/balag/" + suffix
            assert hashlib.sha256(git(commit, source)).hexdigest() == hashed
        required = subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", commit, "src/balag"], cwd=ROOT, text=True
        ).splitlines()
        assert {
            "balag/" + n.removeprefix("src/balag/")
            for n in required
            if n.endswith((".py", ".json"))
        } <= members.keys()
    return members


def chunk_bytes(path, expected):
    """Read raw tar member bytes against the predeclared213-file golden map."""
    seen = set()
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            assert member.isfile() and member.name in expected and member.name not in seen
            fact = expected[member.name]
            assert member.size == fact["bytes"] <= 128 * 1024**2
            source = archive.extractfile(member)
            hashed, count = hashlib.sha256(), 0
            while block := source.read(1024**2):
                count += len(block)
                assert count <= fact["bytes"]
                hashed.update(block)
            assert {"bytes": count, "sha256": hashed.hexdigest()} == fact
            seen.add(member.name)
    assert seen == set(expected)


def verify(directory, commit, output):
    from balag import jobs
    from balag.bounded_io import read_json
    from balag.job_transport import import_job
    from balag.spatial_field_sequence_transport import inspect_snapshot
    from scripts import indexed_qualification_transport as indexed
    from scripts.spatial_sequence_support import filemap

    directory, output = Path(directory).resolve(), Path(output).absolute()
    state = sealed(read_json(directory / "attempt.json", 4 * 1024**2))
    raw = git(commit, TARGET)
    target = json.loads(raw)
    assert state["contract"] == "public-field-production-qualification-v1"
    assert (
        state["source_commit"] == commit
        and state["target_sha256"] == hashlib.sha256(raw).hexdigest()
    )
    assert read_json(directory / "targets.json") == target
    assert state["all_checks_pass"] is True and state["outcome"] == "complete"
    assert set(state["checks"]) == set(target["checks"]) and all(
        v is True for v in state["checks"].values()
    )
    assert set(state["stages"]) == {"first", "fault", "resume"}
    assert len({s["app_id"] for s in state["stages"].values()}) == 3
    assert len({s["provider_task_id"] for s in state["stages"].values()}) == 3
    checks, workers = {"frozen-targets-and-all12-declared-checks": True}, {}
    with tempfile.TemporaryDirectory(prefix=".field-public-audit-", dir=output.parent) as folder:
        root = Path(folder)
        source = directory / "source/source.tar.gz"
        source_fact = jobs._hash_file(source, maximum=512 * 1024**2)
        assert source_fact == state["retained_source_capsule"]
        binding = sealed(read_json(directory / "source/binding.json"))
        assert binding["archive"] == source_fact and binding["job_id"] == target["source_job_id"]
        import_job(
            source,
            root / "source",
            expected_job_id=target["source_job_id"],
            expected_sha256=source_fact["sha256"],
        )
        assert filemap(root / "source") == target["source_files"]
        checks["actual-retained-source-import-and-all70-files"] = True
        for name, count, new, reused in (
            ("first", 3, [2], [0, 1]),
            ("fault", 13, list(range(3, 13)), [0, 1, 2]),
            ("resume", 13, [], list(range(13))),
        ):
            stage = state["stages"][name]
            assert stage["retained_collection"] == "returns/" + name
            collection = directory / stage["retained_collection"]
            packet = read_json(collection / "collection.json", 4 * 1024**2)
            assert packet == stage["collection"]
            indexed.inspect(
                collection, expected_commit=commit, expected_collection_id=packet["collection_id"]
            )
            expanded = root / name
            indexed.unpack(
                collection,
                expanded,
                expected_commit=commit,
                expected_collection_id=packet["collection_id"],
            )
            worker = sealed(read_json(expanded / "attempt.json", 4 * 1024**2))
            assert worker["id"] == stage["worker_result_id"] and worker["source_commit"] == commit
            assert (
                worker["source_unchanged"] is True
                and worker["source_files_before"]
                == worker["source_files_after"]
                == target["source_files"]
            )
            assert worker["source_capsule"] == source_fact
            assert worker["provider_task_id"] == stage["provider_task_id"] and re.fullmatch(
                "ta-[A-Za-z0-9]{26}", worker["provider_task_id"]
            )
            assert re.fullmatch("ap-[A-Za-z0-9]{22}", stage["app_id"])
            observation = stage["provider_observation"]
            assert observation["app_id"] == stage["app_id"] and observation["state"] == "stopped"
            dispatch = sealed(read_json(expanded / "dispatch.json"))
            assert dispatch["id"] == worker["dispatch_id"] and dispatch["source_commit"] == commit
            assert dispatch["plan_id"] == worker["plan_id"] == target["plan_id"]
            assert dispatch["handle_id"] == worker["handle_id"] == binding["handle_id"]
            assert dispatch["source_capsule"] == source_fact
            members = wheel_files(expanded, worker["installed_wheel"], commit)
            assert worker["loaded_balag_files"]
            for path in worker["loaded_balag_files"].values():
                assert "/wheel-build/installed/" in path
                assert path.split("/wheel-build/installed/", 1)[1] in members
            assert worker["newly_rendered_indices"] == stage["newly_rendered_indices"] == new
            assert worker["reused_indices"] == stage["reused_indices"] == reused
            assert (
                worker["outcome"]
                == stage["outcome"]
                == ("failed" if name == "fault" else "complete")
            )
            info = worker["snapshot"]
            assert info == stage["snapshot"] and info["chunks"] == count
            snapshot = expanded / "snapshot"
            assert (
                inspect_snapshot(
                    snapshot,
                    expected_snapshot_id=info["snapshot_id"],
                    expected_sha256=info["manifest"]["sha256"],
                )
                == info
            )
            manifest = read_json(snapshot / "manifest.json", 4 * 1024**2)
            plan = sealed(read_json(snapshot / "content/plan.json", 4 * 1024**2))
            assert plan["id"] == target["plan_id"]
            assert [r["index"] for r in manifest["chunks"]] == list(range(count))
            for row in manifest["chunks"]:
                prefix = "chunks/" + row["key"] + "/"
                expected = {
                    n.removeprefix(prefix): f
                    for n, f in target["expected_export_files"].items()
                    if n.startswith(prefix)
                }
                assert expected
                chunk_bytes(snapshot / row["file"], expected)
            if name == "fault":
                fault = read_json(expanded / "fault-control.json")
                assert fault["control"] == {
                    **target["fault_control"],
                    "target_sha256": state["target_sha256"],
                }
                assert fault["encoder"] == target["fault_control"]["expected_ffmpeg"]
                assert (
                    fault["process"]["real_encoder_returncode"] == 0
                    and fault["process"]["reported_returncode"] == 17
                )
                assert fault["last_checkpoint_observed"] is True
                assert fault["process"]["output"] == target["expected_export_files"]["stereo.mp3"]
                incomplete = list((expanded / "incomplete").rglob("stereo.mp3"))
                assert (
                    len(incomplete) == 1
                    and jobs._hash_file(incomplete[0]) == fault["process"]["output"]
                )
                assert info["omitted_incomplete_files"] >= 2 and manifest["kind"] == "cache"
            if name == "resume":
                assert (
                    manifest["kind"] == "export"
                    and info["export_id"] == target["expected_export_id"]
                )
                for filename in (
                    "receipt.json",
                    "plan.json",
                    "stereo.mp3",
                    "binaural.mp3",
                    "ATTRIBUTION.txt",
                ):
                    assert (
                        jobs._hash_file(snapshot / "content" / filename, maximum=32 * 1024**2)
                        == target["expected_export_files"][filename]
                    )
            checks["independent-wheel-source-snapshot-and-raw-golden-bytes-" + name] = True
            workers[name] = {
                "app_id": stage["app_id"],
                "task_id": worker["provider_task_id"],
                "snapshot_id": info["snapshot_id"],
                "new": new,
                "reused": reused,
            }
        assert (
            len(
                {
                    s["handle_id"]
                    for s in (
                        sealed(read_json(root / n / "attempt.json", 4 * 1024**2)) for n in workers
                    )
                }
            )
            == 1
        )
        for role in ("stereo", "binaural"):
            assert (
                jobs._hash_file(directory / (role + ".mp3"))
                == target["expected_export_files"][role + ".mp3"]
            )
        checks["published-mp3s-match-previously-decoded-583-bytes"] = True
        noop = read_json(directory / "complete-noop.json")
        assert noop["attempts"] == 3 and noop["materialization"]["state"] == "complete"
        assert noop["materialization"]["export_id"] == target["expected_export_id"]
        checks["complete-public-route-preserves-result-and-attempt-count"] = True
        attempts = {}
        for path in directory.parent.rglob("attempt-[0-9][0-9][0-9].json"):
            row = sealed(read_json(path), "record_id")
            assert row["handle_id"] == binding["handle_id"]
            index = row["index"]
            assert index in (1, 2, 3)
            if index in attempts:
                assert attempts[index] == row
            attempts[index] = row
        assert set(attempts) == {1, 2, 3}
        for index, name in enumerate(("first", "fault", "resume"), start=1):
            row = attempts[index]
            assert (
                row["source_commit"] == commit and row["app_id"] == state["stages"][name]["app_id"]
            )
            assert row["finished_at"] and datetime.fromisoformat(
                row["started_at"]
            ) <= datetime.fromisoformat(row["finished_at"])
            if index > 1:
                prior = row["prior_provider_observation"]
                previous = "first" if index == 2 else "fault"
                assert (
                    prior["app_id"] == state["stages"][previous]["app_id"]
                    and prior["state"] == "stopped"
                )
                assert datetime.fromisoformat(prior["observed_at"]) <= datetime.fromisoformat(
                    row["started_at"]
                )
        checks["sealed-attempt-history-and-stop-before-next-submission"] = True
    assert not {"numpy", "scipy", "soundfile", "supriya", "modal"} & sys.modules.keys()
    result = {
        "contract": "public-field-independent-verification-v1",
        "source_commit": commit,
        "qualification_id": state["id"],
        "checks": checks,
        "workers": workers,
        "source_files": len(target["source_files"]),
        "golden_export_files": len(target["expected_export_files"]),
        "scope": "Retained source/closed field bytes, committed wheel source, declared selective execution and exact captured stopped observations. No new DSP, listening or Atmos/device acceptance.",
    }
    result["id"] = digest(result)
    with output.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("directory", "commit", "output"):
        parser.add_argument("--" + name, required=True)
    verify(**vars(parser.parse_args()))
