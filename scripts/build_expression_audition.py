"""Worker-only source-bound expression bank and level-matched fixed-note audition."""

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

from balag import jobs
from balag.analysis import analyze_file
from balag.authoring import _dump_toml
from balag.job_transport import export_job
from balag.job_worker import execute
from balag.project import digest, load
from balag.runtime import executable, limit_threads, require_memory, run_audio

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(output):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Expression audition must run on the authorized remote audio worker")
    require_memory()
    limit_threads()
    output = Path(output).absolute()
    output.mkdir(parents=True)
    commit = os.environ["BALAG_SOURCE_COMMIT"]
    reports = {}
    with tempfile.TemporaryDirectory(prefix="expression-jobs-", dir=output.parent) as directory:
        work = Path(directory)
        baseline = work / "phrase-baseline"
        shutil.copytree(ROOT / "examples/expression-phrase-study", baseline)
        original = load(ROOT / "examples/gold-the-distance")
        original_track = next(t for t in original.tracks if t["id"] == "gold-thread")
        patch = copy.deepcopy(original.instruments[original_track["instrument"]])
        patch["id"] = "held"
        (baseline / "instruments/held.toml").write_text(_dump_toml(patch))
        mixes = {}
        for name, source in (
            ("bank", ROOT / "examples/expression-controls-study"),
            ("phrase-new", ROOT / "examples/expression-phrase-study"),
            ("phrase-base", baseline),
        ):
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
        # One common target, lowered if needed to retain at least1.5dB of true-
        # peak headroom. Linear stereo gains only; canonical dynamics stay intact.
        target = min(
            [-20.0]
            + [
                reports[name]["metrics"]["integrated_lufs"]
                - reports[name]["metrics"]["true_peak_dbtp"]
                - 1.5
                for name in ("phrase-base", "phrase-new")
            ]
        )
        matched = {}
        for name in ("phrase-base", "phrase-new"):
            gain = target - reports[name]["metrics"]["integrated_lufs"]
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
                    f"volume={10 ** (gain / 20):.17g}:precision=double",
                    "-map_metadata",
                    "-1",
                    "-c:a",
                    "pcm_f32le",
                    str(wav),
                ]
            )
            measured = analyze_file(wav)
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
                "target_lufs": target,
                "actual_lufs": measured["integrated_lufs"],
                "true_peak_dbtp": measured["true_peak_dbtp"],
                "channels": measured["channels"],
                "scope": "Linear stereo level match, no limiter/normalizer on canonical source",
            }
    metadata = {
        "contract": "expression-audition-v1",
        "source_commit": commit,
        "source_schema_version": 9,
        "jobs": reports,
        "matched_phrases": matched,
        "scope": "Owned isolated register/touch notes, delayed-vibrato held voice, evolving seeded pad, exact MovementII note patterns with baseline/alternate patches; no hearing or preference claim.",
        "listener_requests": 0,
        "new_persistent_storage_resources": 0,
    }
    metadata["receipt_id"] = digest(metadata)
    (output / "receipt.json").write_text(json.dumps(metadata, indent=2, allow_nan=False) + "\n")
    print(
        "EXPRESSION_AUDITION_VERIFICATION="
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    try:
        prepare(parser.parse_args().output)
    except Exception as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "type": "BalagError",
                    "error": type(error).__name__ + ": " + str(error)[:1000],
                }
            ),
            flush=True,
        )
        raise
