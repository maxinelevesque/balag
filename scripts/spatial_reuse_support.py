"""Shared source/capsule controls for the protected spatial-reuse gate."""

import hashlib
import json
from pathlib import Path
import shutil

CASES = ("head-turn", "lead-forward")


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def job_at(work, name):
    return work / "parent" if name == "original" else work / "session/variants" / name / "job"


def source_state(job):
    from balag import jobs
    from balag.bounded_io import read_json
    from balag.job_worker import _receipt_files
    request = jobs._request(job)
    source = _receipt_files(job, request, "render")
    analysis = _receipt_files(job, request, "analysis")
    assert read_json(source["render.json"])["source_id"] == request["source_id"]
    assert read_json(analysis["analysis.json"])["job_id"] == request["job_id"]
    return {"job_id": request["job_id"], "source_id": request["source_id"],
            "stage_receipts": {n: v["receipt_id"] for n, v in jobs.status(job)["verified_stages"].items() if n != "audition"},
            "wavs": {n: jobs._hash_file(p) for n, p in source.items() if n.endswith(".wav")}}


def snapshot_session(work, output):
    for name in ("session.json", *("variants/" + n + "/revision.json" for n in CASES)):
        source, target = work / "session" / name, output / "session" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def export_jobs(work, output):
    from balag import job_transport
    (output / "capsules").mkdir()
    return {name: job_transport.export_job(job_at(work, name), output / "capsules" / (name + ".tar.gz"))
            for name in ("original", *CASES)}


def restore_jobs(data, work, capsules):
    from balag import job_transport
    for name, receipt in capsules.items():
        target = job_at(work, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        packet = data / "capsules" / (name + ".tar.gz")
        assert sha(packet) == receipt["sha256"] and packet.stat().st_size == receipt["bytes"]
        job_transport.import_job(packet, target, expected_job_id=receipt["job_id"], expected_sha256=receipt["sha256"])
    for name in ("session.json", *("variants/" + n + "/revision.json" for n in CASES)):
        target = work / "session" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(data / "session" / name, target)


def audition(job):
    from balag import jobs
    from balag.bounded_io import read_json
    from balag.job_worker import _receipt_files
    files = _receipt_files(job, jobs._request(job), "audition")
    return files, read_json(files["spatial-manifest.json"], jobs.MAX_METADATA)
