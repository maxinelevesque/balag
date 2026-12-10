"""Worker-only fixed-target measurements for the fresh integration study."""

import math
from pathlib import Path

from balag import jobs
from balag.analysis import _masking, analyze_file, score_targets
from balag.bounded_io import read_json
from balag.project import digest

ROOT = Path(__file__).resolve().parents[1]


def target_intervals(engineering):
    checks = {row["id"]: row for row in engineering["checks"]}
    intervals = {
        "clipped_samples": [checks["finite-unclipped"]["target"]] * 2,
        "nonfinite_samples": [0, 0],
        "tail_dbfs": [-240, checks["tail"]["maximum_dbfs"]],
        "build_drop_db": checks["build-drop"]["interval_db"],
        "return_intro_db": checks["return-intro"]["interval_db"],
        "bass_kick_overlap": checks["bass-kick-overlap"]["interval"],
        "halo_thread_overlap": checks["halo-thread-overlap"]["interval"],
    }
    for track in ("floor", "halo"):
        for key in ("mean_reduction_db", "maximum_reduction_db"):
            intervals[track + "_" + key] = checks["ducking"][key + "_interval"]
    return intervals


def inspect_job(job, report):
    import numpy as np
    import soundfile as sf

    artifacts = {r["name"]: r for r in jobs.artifacts(job)["artifacts"]}
    request = jobs._request(job)
    target_root = ROOT / "experiments/synthesis-phase7-v1"
    targets = read_json(target_root / "targets-v1.json", jobs.MAX_METADATA)
    engineering = read_json(target_root / "engineering-targets-v1.json", jobs.MAX_METADATA)
    audio, rate = sf.read(job / artifacts["mix.wav"]["path"], always_2d=True)
    if audio.shape != (768000, 2) or rate != 24000:
        raise ValueError("Fresh study differs from predeclared fixed geometry")

    def db(block):
        return 20 * math.log10(max(1e-12, float(np.sqrt(np.mean(block * block)))))

    def span(first, last):
        return audio[(first - 1) * rate * 2 : last * rate * 2]

    values = {
        "clipped_samples": int(np.count_nonzero(np.abs(audio) >= 1)),
        "nonfinite_samples": int(np.count_nonzero(~np.isfinite(audio))),
        "tail_dbfs": db(audio[-rate // 2 :]),
        "build_drop_db": db(span(5, 8)) - db(span(9, 10)),
        "return_intro_db": db(span(11, 12)) - db(span(1, 2)),
    }
    intervals = target_intervals(engineering)
    stems = {}
    for name, row in artifacts.items():
        if name.startswith("stem-") and name.endswith(".wav"):
            measured = analyze_file(job / row["path"])
            measured.pop("path", None)
            stems[name[5:-4]] = {"sha256": row["sha256"], "metrics": measured}
    masking = _masking({name: row["metrics"] for name, row in stems.items()})
    for key, left, right, high in (
        ("bass_kick_overlap", "floor", "kick", 0.92),
        ("halo_thread_overlap", "halo", "thread", 0.95),
    ):
        values[key] = masking["matrix"][masking["track_ids"].index(left)][
            masking["track_ids"].index(right)
        ]
        if intervals[key] != [0, high]:
            raise ValueError("Unexpected fixed overlap target")
    render = read_json(job / artifacts["render.json"]["path"], jobs.MAX_METADATA)
    reductions = {}
    for track in ("floor", "halo"):
        record = render["renderer"]["dynamics"]["stages"]["track:" + track + "/breathing"]
        trace_name = record["trace_artifact"]
        trace = read_json(job / artifacts[trace_name]["path"], jobs.MAX_METADATA)
        reductions[track] = {
            "sha256": artifacts[trace_name]["sha256"],
            "mean_reduction_db": -trace["mean_db"],
            "maximum_reduction_db": -trace["minimum_db"],
        }
        for field, interval in (("mean_reduction_db", [0.2, 4]), ("maximum_reduction_db", [3, 14])):
            key = track + "_" + field
            values[key] = reductions[track][field]
            if intervals[key] != interval:
                raise ValueError("Unexpected fixed gain-reduction target")
    return {
        "contract": "fresh-study-feedback-v1",
        "job_id": request["job_id"],
        "source_id": request["source_id"],
        "canonical_sha256": report["canonical_sha256"],
        "target_files_sha256": {
            name: jobs._hash_file(target_root / name)["sha256"]
            for name in ("targets-v1.json", "engineering-targets-v1.json")
        },
        "engineering_target_id": digest(engineering),
        "analysis_targets": targets,
        "analysis_score": score_targets(report["metrics"], targets),
        "values": values,
        "intervals": intervals,
        "engineering_score": score_targets(values, intervals),
        "stems": stems,
        "masking": masking,
        "reductions": reductions,
        "rms_floor_dbfs": -240,
        "scope": "Actual canonical processed stereo/stem/trace measurements against fixed pre-audio objectives; channel-power RMS floored at -240dBFS for exact silence. Spectral overlap ignores time/level, not audible masking; no hearing/preference claim.",
    }


def verify_feedback(feedback, restored, artifacts, report, source_root):
    """Bind worker measures to exact target files, complete job and stem/trace bytes."""
    target_root = source_root / "experiments/synthesis-phase7-v1"
    request = jobs._request(restored)
    targets = read_json(target_root / "targets-v1.json", jobs.MAX_METADATA)
    engineering = read_json(target_root / "engineering-targets-v1.json", jobs.MAX_METADATA)
    if (
        feedback["contract"] != "fresh-study-feedback-v1"
        or feedback["job_id"] != request["job_id"]
        or feedback["source_id"] != request["source_id"]
        or feedback["canonical_sha256"] != artifacts["mix.wav"]["sha256"]
        or feedback["target_files_sha256"]
        != {
            name: jobs._hash_file(target_root / name)["sha256"]
            for name in ("targets-v1.json", "engineering-targets-v1.json")
        }
        or feedback["intervals"] != target_intervals(engineering)
        or feedback["engineering_target_id"] != digest(engineering)
        or feedback["analysis_targets"] != targets
        or feedback["analysis_score"] != score_targets(report["metrics"], targets)
        or feedback["engineering_score"] != score_targets(feedback["values"], feedback["intervals"])
        or feedback["rms_floor_dbfs"] != -240
    ):
        raise ValueError("Fresh feedback differs from its canonical job or fixed targets")
    expected_stems = {
        name[5:-4] for name in artifacts if name.startswith("stem-") and name.endswith(".wav")
    }
    if set(feedback["stems"]) != expected_stems:
        raise ValueError("Fresh feedback lacks exact canonical stem set")
    for track, row in feedback["stems"].items():
        if row["sha256"] != artifacts["stem-" + track + ".wav"]["sha256"] or (
            row["metrics"]["frames"],
            row["metrics"]["sample_rate"],
            row["metrics"]["channels"],
        ) != (768000, 24000, 2):
            raise ValueError("Fresh stem feedback differs from artifact geometry/hash")
    masking = _masking({name: row["metrics"] for name, row in feedback["stems"].items()})
    if feedback["masking"] != masking:
        raise ValueError("Fresh overlap report differs from declared stem measures")
    for track, row in feedback["reductions"].items():
        matches = [
            a
            for name, a in artifacts.items()
            if name.startswith("gain-") and a["sha256"] == row["sha256"]
        ]
        if not matches:
            raise ValueError("Fresh reduction feedback has no authenticated gain trace")
        trace = read_json(restored / matches[0]["path"], jobs.MAX_METADATA)
        if (
            row["mean_reduction_db"] != -trace["mean_db"]
            or row["maximum_reduction_db"] != -trace["minimum_db"]
        ):
            raise ValueError("Fresh reduction values differ from actual bins")
    return {
        "analysis_score": feedback["analysis_score"],
        "engineering_score": feedback["engineering_score"],
        "target_files_sha256": feedback["target_files_sha256"],
        "scope": "Input/target/hash/math authentication of bound remote measurements; no local DSP",
    }
