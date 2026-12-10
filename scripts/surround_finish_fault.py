"""Explicit qualification-only real encoder success followed by reported exit17."""

import hashlib
import json
import os
from pathlib import Path
import shlex
from unittest.mock import patch

TARGET = "experiments/spatial-surround-public-v1/targets.json"


def control(root):
    raw = (Path(root) / TARGET).read_bytes()
    target = json.loads(raw)
    return {**target["fault_control"], "target_sha256": hashlib.sha256(raw).hexdigest()}


class FinishFault:
    def __init__(self, root, selected, work):
        if os.environ.get("BALAG_AUDIO_WORKER") != "1":
            raise ValueError("Surround finish control is remote-worker-only")
        if selected != control(root):
            raise ValueError("Surround finish control differs from its frozen target")
        from balag import jobs
        from balag.runtime import executable

        self.control = selected
        self.executable = executable
        self.binary = Path(executable("ffmpeg")).resolve(strict=True)
        if jobs._hash_file(self.binary, maximum=128 * 1024**2) != selected["real_encoder"]:
            raise ValueError("Surround finish control requires the exact real encoder")
        self.work = Path(work)
        self.work.mkdir(parents=True, exist_ok=False)
        self.wrapper = self.work / "ffmpeg-finish-fault"
        self.wrapper.write_text(
            "#!/bin/sh\n"
            + shlex.quote(str(self.binary))
            + ' "$@"\nresult=$?\nprintf "BALAG_REAL_ENCODER_EXIT=%s\\n" "$result" >&2\n'
            + 'if [ "$result" -ne 0 ]; then exit "$result"; fi\n'
            + 'printf "BALAG_CONTROL_ENCODER_EXIT=17\\n" >&2\nexit 17\n'
        )
        self.wrapper.chmod(0o700)

    def __enter__(self):
        self.patched = patch(
            "balag.runtime.executable",
            side_effect=lambda name: (
                str(self.wrapper) if name == "ffmpeg" else self.executable(name)
            ),
        )
        self.patched.start()
        return self

    def __exit__(self, *args):
        self.patched.stop()

    def close(self, output, state):
        from balag import jobs
        from balag.spatial_surround_media import inspect

        output = Path(output)
        log = output / "incomplete/music-5.1-eac3.encode.log"
        if (
            state["outcome"] != "failed"
            or state["source_unchanged"] is not True
            or state.get("consumer") is not None
            or "BALAG_REAL_ENCODER_EXIT=0\n" not in log.read_text()
            or "BALAG_CONTROL_ENCODER_EXIT=17\n" not in log.read_text()
        ):
            raise ValueError(
                "Real successful surround encoding followed by exit17 was not observed"
            )
        movie = output / "incomplete/music-5.1-eac3.mp4"
        geometry = inspect(movie, "eac3", self.control["frames"], maximum=128 * 1024**2)
        value = {
            "contract": self.control["contract"],
            "control": self.control,
            "encoder": self.control["real_encoder"],
            "wrapper": jobs._hash_file(self.wrapper),
            "real_encoder_returncode": 0,
            "reported_returncode": 17,
            "movie": jobs._hash_file(movie),
            "container": geometry,
            "scope": "Pinned real encoder consumes the actual stream and creates EAC3 media, then its wrapper exits17. No renderer or codec substitution.",
        }
        (output / "fault-control.json").write_bytes(jobs._json(jobs._seal(value, "id")))
