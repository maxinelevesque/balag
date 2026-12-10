"""Shared worker-only source-bound synthesis auditions; canonical audio stays intact."""

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

from balag import jobs
from balag.analysis import analyze_file
from balag.job_transport import export_job
from balag.job_worker import execute
from balag.project import digest
from balag.runtime import executable, limit_threads, require_memory, run_audio

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(output, *, sources, matched_names, contract, source_schema_version, scope, marker, supplemental_files=None, extra_metadata=None, inspect_job=None):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Synthesis audition must run on the authorized remote audio worker")
    require_memory()
    limit_threads()
    output = Path(output).absolute()
    output.mkdir(parents=True)
    for name, source in (supplemental_files or {}).items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name:
            raise ValueError("Invalid supplemental audition file")
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            jobs._hash_file(Path(source), copy_to=stream, maximum=64*1024*1024)
    commit = os.environ["BALAG_SOURCE_COMMIT"]
    reports = {}
    with tempfile.TemporaryDirectory(prefix="expression-jobs-", dir=output.parent) as directory:
        work = Path(directory)
        mixes = {}
        for name, source in sources.items():
            job = work / name
            request = jobs.create_job(source, job, stems=True)
            (output / name).mkdir()
            try:
                result = execute(job)
            finally:
                # Preserve complete stages/raw nodes even when a later analysis
                # or encoding step fails. The provider returns this pack as failed.
                checkpoint = export_job(job, output / name / "checkpoint.tar.gz")
            state = jobs.status(job)
            if result["outcome"] != "complete" or state["state"] != "complete":
                raise ValueError("Expression audition job did not complete")
            files = jobs.artifacts(job)["artifacts"]
            mix = next(job / f["path"] for f in files if f["name"] == "mix.wav")
            mixes[name] = mix
            # Portable job includes frozen source, numbers, images and canonical
            # audio. Private provenance and raw scratch are excluded by transport.
            for item in files:
                if item["name"] in (
                    "listening.mp3",
                    "spectrogram.png",
                    "piano-roll.png",
                    "analysis.json",
                    "vectorscope.png",
                ):
                    shutil.copyfile(job / item["path"], output / name / item["name"])
            reports[name] = {
                "source_id": state["source_id"],
                "job_id": request["job_id"],
                "checkpoint": checkpoint,
                "worker": result,
                "canonical_sha256": sha(mix),
                "metrics": analyze_file(mix),
            }
            reports[name]["metrics"].pop("path", None)
            if inspect_job is not None:
                reports[name]["engineering_feedback"] = inspect_job(job, reports[name])
        # One common target, lowered if needed to retain at least1.5dB of true-
        # peak headroom. Linear stereo gains only; canonical dynamics stay intact.
        for name in matched_names:
            levels = reports[name]["metrics"]
            if any(not isinstance(levels.get(key), (int,float)) or not math.isfinite(levels[key])
                   for key in ("integrated_lufs","true_peak_dbtp")):
                raise ValueError("Fixed-note canonical " + name + " has no finite loudness/peak; adjust explicit source/audition gain before matching")
        target = min(
            [-20.0]
            + [
                reports[name]["metrics"]["integrated_lufs"]
                - reports[name]["metrics"]["true_peak_dbtp"]
                - 1.5
                for name in matched_names
            ]
        )
        # Absolute LUFS gates can admit different blocks after a gain change.
        # Measure each derivative, then refine only its linear gain. If any peak
        # needs more headroom, lower the common target and refine all members.
        gains = {
            name: target - reports[name]["metrics"]["integrated_lufs"] for name in matched_names
        }
        history, measured_by_name = [], {}
        for iteration in range(8):
            row = {"target_lufs": target, "items": {}}
            for name in matched_names:
                wav = output / name / "matched.wav"
                run_audio(
                    [
                        executable("ffmpeg"),
                        "-v",
                        "error",
                        "-nostdin",
                        "-y",
                        "-threads",
                        "1",
                        "-i",
                        str(mixes[name]),
                        "-af",
                        f"volume={10 ** (gains[name] / 20):.17g}:precision=double",
                        "-map_metadata",
                        "-1",
                        "-c:a",
                        "pcm_f32le",
                        str(wav),
                    ]
                )
                measured = analyze_file(wav)
                if not all(
                    math.isfinite(measured[k]) for k in ("integrated_lufs", "true_peak_dbtp")
                ):
                    raise ValueError("Nonfinite matched phrase measurements")
                measured_by_name[name] = measured
                row["items"][name] = {
                    "gain_db": gains[name],
                    "actual_lufs": measured["integrated_lufs"],
                    "true_peak_dbtp": measured["true_peak_dbtp"],
                }
            history.append(row)
            worst_peak = max(m["true_peak_dbtp"] for m in measured_by_name.values())
            if worst_peak <= -1.3 and all(
                abs(m["integrated_lufs"] - target) <= 0.05 for m in measured_by_name.values()
            ):
                break
            target -= max(0, worst_peak + 1.5)
            for name in matched_names:
                gains[name] += target - measured_by_name[name]["integrated_lufs"]
        else:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "type": "BalagError",
                        "error": "Linear matching did not converge",
                        "measurements": history,
                    }
                ),
                flush=True,
            )
            raise ValueError("Linear phrase matching failed its bounded measured refinement")
        matched = {}
        for name in matched_names:
            gain, measured = gains[name], measured_by_name[name]
            wav = output / name / "matched.wav"
            import numpy as np
            import soundfile as sf

            canonical, source_rate = sf.read(mixes[name], always_2d=True)
            derivative, derived_rate = sf.read(wav, always_2d=True)
            if canonical.shape != derivative.shape or source_rate != derived_rate:
                raise ValueError("Matched phrase changed its canonical audio geometry")
            linear_error = float(np.max(np.abs(derivative - canonical * 10 ** (gain / 20))))
            canonical_unchanged = sha(mixes[name]) == reports[name]["canonical_sha256"]
            if linear_error > 2e-7 or not canonical_unchanged:
                raise ValueError(
                    "Matched phrase is not a linear derivative of the preserved canonical audio"
                )
            if (
                not math.isfinite(measured["integrated_lufs"])
                or abs(measured["integrated_lufs"] - target) > 0.05
                or measured["true_peak_dbtp"] > -1.3
            ):
                raise ValueError("Matched phrase does not meet its declared gain/headroom targets")
            run_audio(
                [
                    executable("ffmpeg"),
                    "-v",
                    "error",
                    "-nostdin",
                    "-y",
                    "-threads",
                    "1",
                    "-i",
                    str(wav),
                    "-map_metadata",
                    "-1",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    str(output / name / "matched.mp3"),
                ]
            )
            matched[name] = {
                "source_job_id": reports[name]["job_id"],
                "canonical_sha256": reports[name]["canonical_sha256"],
                "matched_sha256": sha(wav),
                "mp3_sha256": sha(output / name / "matched.mp3"),
                "linear_gain_max_error": linear_error,
                "canonical_unchanged": canonical_unchanged,
                "gain_db": gain,
                "gating_correction_db": gain
                - (target - reports[name]["metrics"]["integrated_lufs"]),
                "matching_iterations": len(history),
                "target_lufs": target,
                "actual_lufs": measured["integrated_lufs"],
                "true_peak_dbtp": measured["true_peak_dbtp"],
                "channels": measured["channels"],
                "scope": "Linear stereo level match, no limiter/normalizer on canonical source",
            }
    metadata = {
        "contract": contract,
        "source_commit": commit,
        "source_schema_version": source_schema_version,
        "jobs": reports,
        "matched_phrases": matched,
        "matching_history": history,
        "scope": scope,
        "listener_requests": 0,
        "new_persistent_storage_resources": 0,
    }
    if set(extra_metadata or {}) & set(metadata):
        raise ValueError("Supplemental metadata cannot replace audition bindings")
    metadata.update(extra_metadata or {})
    metadata["receipt_id"] = digest(metadata)
    (output / "receipt.json").write_text(json.dumps(metadata, indent=2, allow_nan=False) + "\n")
    print(
        marker
        + "="
        + json.dumps(
            {
                "contract": metadata["contract"],
                "source_commit": commit,
                "receipt_id": metadata["receipt_id"],
                "job_ids": {name: r["job_id"] for name, r in reports.items()},
                "target_lufs": target,
                "listener_requests": 0,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return metadata
