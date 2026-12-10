"""Remote wheel, isolated child and exact frozen source23/audio qualification."""

import argparse
from contextlib import redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class LogTee:
    def __init__(self, log, stream):
        self.log, self.stream = log, stream

    def write(self, value):
        self.stream.write(value)
        return self.log.write(value)

    def flush(self):
        self.log.flush()
        self.stream.flush()


def build(output):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Explicit remote audio worker required")
    sys.path.insert(0, str(ROOT))
    from balag.runtime import require_memory, limit_threads
    from balag.project import digest
    from scripts.ci_stream import run_checked

    require_memory()
    limit_threads()
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not (k.startswith("BALAG_SOURCE") and k.endswith("_PREVIEW"))
    }
    env["PYTHONNOUSERSITE"] = "1"
    with tempfile.TemporaryDirectory(prefix="studio-install-", dir=output.parent) as temporary:
        work = Path(temporary)
        logs = {}

        def run(command, label, *, cwd=ROOT, child_env=None):
            path = work / (label + ".log")
            try:
                with path.open("w") as log, redirect_stdout(LogTee(log, sys.stdout)):
                    run_checked(command, cwd=cwd, env=child_env or env, timeout=1800, phase=label)
            finally:
                logs[label] = path.read_text()

        wheel = None
        try:
            run(["uv", "build", "--wheel", "--out-dir", str(work / "wheel")], "wheel-build")
            wheels = list((work / "wheel").glob("*.whl"))
            assert len(wheels) == 1
            wheel = wheels[0]
            members = {}
            with zipfile.ZipFile(wheel) as archive:
                names = archive.namelist()
                assert len(names) < 2048 and len(names) == len(set(names))
                assert not any(
                    n.endswith((".so", ".o", ".wav", ".mp3", ".pyc", ".env", ".key"))
                    or "__pycache__" in n
                    or ".balag-cache" in n
                    for n in names
                )
                for name in names:
                    if not name.startswith("balag/") or name.endswith("/"):
                        continue
                    suffix = name.removeprefix("balag/")
                    path = ROOT / (
                        suffix if suffix.startswith("native/") else "src/balag/" + suffix
                    )
                    assert path.is_file() and not path.is_symlink(), name
                    hashed = hashlib.sha256(archive.read(name)).hexdigest()
                    assert hashed == hashlib.sha256(path.read_bytes()).hexdigest(), name
                    members[name] = hashed
                required = {
                    "balag/" + p.relative_to(ROOT / "src/balag").as_posix()
                    for p in (ROOT / "src/balag").rglob("*")
                    if p.suffix in (".py", ".json")
                }
                required |= {
                    "balag/" + p.relative_to(ROOT).as_posix()
                    for p in (ROOT / "native").rglob("*")
                    if p.suffix in (".cpp", ".hpp")
                }
                assert required <= members.keys()
            installed = work / "installed"
            run(
                [
                    "uv",
                    "pip",
                    "install",
                    "--python",
                    sys.executable,
                    "--no-deps",
                    "--target",
                    str(installed),
                    str(wheel),
                ],
                "wheel-install",
            )
            isolated = work / "isolated"
            isolated.mkdir()
            run(
                [
                    sys.executable,
                    str(ROOT / "scripts/studio_public_child.py"),
                    "--installed",
                    str(installed),
                    "--root",
                    str(ROOT),
                    "--output",
                    str(output),
                    "--work",
                    str(isolated),
                ],
                "installed-child",
                cwd=isolated,
                child_env=env | {"PYTHONPATH": str(installed)},
            )
            child = json.loads((output / "installed-qualification.json").read_text())
            assert child["outcome"] == "complete" and child["all_checks_pass"]
            assert len(child["checks"]) == 8 and all(child["checks"].values())
            child["wheel"] = {
                "file": "wheel/" + wheel.name,
                "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                "members": members,
            }
            (output / "installed-qualification.json").write_text(json.dumps(child, indent=2) + "\n")
            attempt = json.loads((output / "attempt.json").read_text())
            attempt["installed_qualification"] = {
                "sha256": hashlib.sha256(
                    (output / "installed-qualification.json").read_bytes()
                ).hexdigest(),
                "all_checks_pass": True,
                "checks": 8,
            }
            attempt["id"] = digest({k: v for k, v in attempt.items() if k != "id"})
            (output / "attempt.json").write_text(json.dumps(attempt, indent=2) + "\n")
        except Exception as exc:
            output.mkdir(parents=True, exist_ok=True)
            path = output / "attempt.json"
            attempt = (
                json.loads(path.read_text())
                if path.exists()
                else {
                    "contract": "owned-ir-probe-v1",
                    "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
                    "checks": {},
                    "cases": {},
                    "outcome": "failed",
                    "all_checks_pass": False,
                }
            )
            attempt["installed_failure"] = {"type": type(exc).__name__, "message": str(exc)[-2000:]}
            attempt["id"] = digest({k: v for k, v in attempt.items() if k != "id"})
            path.write_text(json.dumps(attempt, indent=2) + "\n")
            raise
        finally:
            if output.exists():
                for label, text in logs.items():
                    (output / (label + ".log")).write_text(text)
                if wheel is not None:
                    (output / "wheel").mkdir(exist_ok=True)
                    shutil.copyfile(wheel, output / "wheel" / wheel.name)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True)
    build(**vars(p.parse_args()))
