"""Qualification-only late process failure; field/core code and audio stay intact."""

import hashlib
import json
import os
from pathlib import Path
import shutil

TARGET = "experiments/spatial-field-public-v1/targets.json"


class FinishFault:
    def __init__(self, control, work):
        if os.environ.get("BALAG_AUDIO_WORKER") != "1":
            raise ValueError("Finish-fault control is remote-worker-only")
        self.control = control
        self.directory = Path(work)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.original_path = os.environ.get("PATH", "")
        self.binary = Path(shutil.which("ffmpeg") or "/missing-ffmpeg").resolve()
        with self.binary.open("rb") as stream:
            actual = {
                "bytes": self.binary.stat().st_size,
                "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
            }
        if actual != control["expected_ffmpeg"]:
            raise ValueError("Finish fault requires the exact frozen real encoder")
        self.fired = False
        self.shim = self.directory / "ffmpeg"
        # The original encoder runs and creates the real MP3, then this process
        # reports failure. Install only after the last chunk receipt is sealed,
        # so chunk runtime identities continue to name the original binary.
        program = """#!/usr/bin/env python3
import hashlib, json, pathlib, subprocess, sys
binary = BINARY
result = subprocess.call([binary, *sys.argv[1:]])
if result == 0 and "pipe:0" in sys.argv and "f32le" in sys.argv:
    output = pathlib.Path(sys.argv[-1])
    with output.open("rb") as stream:
        fact = {"bytes": output.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    pathlib.Path(OBSERVATION).write_text(json.dumps({"real_encoder_returncode": result, "reported_returncode": 17, "output": fact}) + "\\n")
    sys.stderr.write("Declared qualification finish-process failure after real encoding.\\n")
    raise SystemExit(17)
raise SystemExit(result)
"""
        program = program.replace("BINARY", repr(str(self.binary))).replace(
            "OBSERVATION", repr(str(self.directory / "observed.json"))
        )
        self.shim.write_text(program)
        self.shim.chmod(0o700)

    def observe(self, event):
        if (
            event.get("phase") == "field-sequence"
            and event.get("state") == "complete"
            and event.get("item") == "checkpoint:" + str(self.control["after_checkpoint_index"])
        ):
            if self.fired:
                raise ValueError("Finish fault observed the final checkpoint twice")
            self.fired = True
            os.environ["PATH"] = str(self.directory) + os.pathsep + self.original_path

    def close(self, output, state):
        os.environ["PATH"] = self.original_path
        row = json.loads((self.directory / "observed.json").read_text())
        if (
            not self.fired
            or row["reported_returncode"] != 17
            or row["real_encoder_returncode"] != 0
            or state["outcome"] != "failed"
        ):
            raise ValueError("Declared real late finish failure was not observed")
        value = {
            "contract": self.control["contract"],
            "control": self.control,
            "last_checkpoint_observed": True,
            "encoder": self.control["expected_ffmpeg"],
            "shim_sha256": hashlib.sha256(self.shim.read_bytes()).hexdigest(),
            "process": row,
            "scope": "Real encoder completes PCM consumption and MP3 creation, then its wrapper exits17; no core/field/codec substitution.",
        }
        (Path(output) / "fault-control.json").write_text(json.dumps(value, sort_keys=True) + "\n")

    def restore_path(self):
        os.environ["PATH"] = self.original_path
