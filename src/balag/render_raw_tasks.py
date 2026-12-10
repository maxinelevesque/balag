"""Independent full-history synthesis tasks; coordinator alone admits cache data."""

import os
from pathlib import Path
import time

from . import jobs, processed_cached_worker as worker
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest, load
from .render_journal import _wav_receipt

CONTRACT = "raw-track-task-v1"
RESULT = "raw-track-result-v1"


def implementation():
    return digest(Path(__file__).read_text())


def prepare(directory):
    """Resolve actual backend/native identity before any parallel dispatch."""
    from .processed_window_worker import _guard
    from .circuit_runtime import job_binding
    from .render import raw_track_keys
    from .gain_streaming import StreamingGainProcessor

    _guard()
    root = _directory(directory)
    request = jobs._request(root)
    project = load(root / "source")
    with job_binding(root, request):
        runtime = worker.runtime_identity()
        keys = raw_track_keys(project, [t["id"] for t in project.tracks], runtime["backend"])
    gain_identity = None
    if "master_gain_automation" in project.config:
        from .gain_automation import FfmpegGainProcessor

        processor = (
            StreamingGainProcessor()
            if request["selection"]["gain_backend"] == "streaming"
            else FfmpegGainProcessor()
        )
        gain_identity = processor.identity()
    binding = {
        "runtime": runtime,
        "renderer": jobs.implementation_identity(),
        "sample_rate": project.config["sample_rate"],
        "frames": round(project.duration_seconds * project.config["sample_rate"]),
        "gain_processor": gain_identity,
    }
    plans = [
        jobs._seal(
            {
                "contract": CONTRACT,
                "source_id": request["source_id"],
                "job_id": request["job_id"],
                "track_id": track,
                "raw_key": key,
                "sample_rate": binding["sample_rate"],
                "frames": binding["frames"],
                "runtime": runtime,
                "producer_id": implementation(),
            },
            "id",
        )
        for track, key in keys.items()
    ]
    return binding, plans


def validate(plan):
    jobs._unseal(plan, "id")
    if (
        set(plan)
        != {
            "contract",
            "source_id",
            "job_id",
            "track_id",
            "raw_key",
            "sample_rate",
            "frames",
            "runtime",
            "producer_id",
            "id",
        }
        or plan["contract"] != CONTRACT
        or plan["producer_id"] != implementation()
        or not isinstance(plan["track_id"], str)
        or any(
            not isinstance(plan[k], str)
            or len(plan[k]) != 64
            or any(c not in "0123456789abcdef" for c in plan[k])
            for k in ("source_id", "job_id", "raw_key", "id")
        )
        or type(plan["sample_rate"]) is not int
        or plan["sample_rate"] != 48000
        or type(plan["frames"]) is not int
        or not 0 < plan["frames"] <= 28800000
    ):
        raise BalagError("Invalid original-zero raw task plan.")
    return plan


def execute(directory, plan, output):
    """One actual backend, one whole track, no effects/mix or shared publication."""
    from .processed_window_worker import _guard
    from .runtime import audio_job
    from .circuit_runtime import job_binding
    from .render import raw_track_keys
    from .backends.supercollider import SuperCollider

    _guard()
    validate(plan)
    root = _directory(directory)
    request = jobs._request(root)
    if request["job_id"] != plan["job_id"] or request["source_id"] != plan["source_id"]:
        raise BalagError("Raw task source request differs from its plan.")
    project = load(root / "source")
    output = Path(output).absolute()
    _directory(output.parent)
    if output.is_relative_to(root) or root.is_relative_to(output):
        raise BalagError("Raw task output must be outside its source job.")
    with audio_job(), job_binding(root, request):
        runtime = worker.runtime_identity()
        backend = SuperCollider()
        if runtime != plan["runtime"] or backend.identity() != runtime["backend"]:
            raise BalagError("Raw worker runtime/backend/native identity differs from its plan.")
        keys = raw_track_keys(project, [plan["track_id"]], runtime["backend"])
        frames = round(project.duration_seconds * project.config["sample_rate"])
        if (
            keys[plan["track_id"]] != plan["raw_key"]
            or frames != plan["frames"]
            or project.config["sample_rate"] != plan["sample_rate"]
        ):
            raise BalagError("Raw task key or full-history geometry differs.")
        output.mkdir()  # Unique attempt directory; a partial task is never a cache hit.
        name = plan["raw_key"] + ".wav"
        start = time.time_ns()
        if project.config["schema_version"] >= 15:
            backend.render_performed_track(
                project, plan["track_id"], project.performed()[plan["track_id"]], output / name
            )
        else:
            backend.render_track(project, plan["track_id"], output / name)
        end = time.time_ns()
        fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fact = _wav_receipt(fd, name, plan["sample_rate"], plan["frames"])
        finally:
            os.close(fd)
        result = jobs._seal(
            {
                "contract": RESULT,
                "plan_id": plan["id"],
                "runtime": runtime,
                "file": name,
                "audio": fact,
                "started_utc_ns": start,
                "finished_utc_ns": end,
                "provider_task_id": os.environ.get("MODAL_TASK_ID", "missing"),
            },
            "id",
        )
        (output / "result.json").write_bytes(jobs._json(result))
        return result


def admit(store, plan, directory, expected_result_id):
    """Authenticate the actual task bytes before coordinator-only publication."""
    validate(plan)
    root = _directory(directory)
    jobs._hash_file(root / "result.json", maximum=jobs.MAX_METADATA)
    value = jobs._unseal(read_json(root / "result.json", jobs.MAX_METADATA), "id")
    name = plan["raw_key"] + ".wav"
    if (
        set(value)
        != {
            "contract",
            "plan_id",
            "runtime",
            "file",
            "audio",
            "started_utc_ns",
            "finished_utc_ns",
            "provider_task_id",
            "id",
        }
        or value["contract"] != RESULT
        or value["id"] != expected_result_id
        or value["plan_id"] != plan["id"]
        or value["runtime"] != plan["runtime"]
        or value["file"] != name
        or set(p.name for p in root.iterdir()) != {"result.json", name}
        or store.binding["runtime"] != plan["runtime"]
        or store.binding["frames"] != plan["frames"]
        or store.binding["sample_rate"] != plan["sample_rate"]
    ):
        raise BalagError("Foreign raw task result or cache binding.")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        actual = _wav_receipt(fd, name, plan["sample_rate"], plan["frames"])
    finally:
        os.close(fd)
    if actual != value["audio"]:
        raise BalagError("Raw task audio changed before admission.")
    store.publish(name, {name: root / name})
    return value
