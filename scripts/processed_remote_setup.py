"""Pinned remote source/wheel setup shared by graph adapters; no provider calls."""

import json
import os
from pathlib import Path
import sys

from scripts.expanded_transport import extract_source
from scripts.ci_stream import run_checked


def setup(root, archive, commit):
    root = Path(root)
    extract_source(archive, root, expected_commit=commit)
    env = {
        k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR") if k in os.environ
    }
    env.update(
        BALAG_AUDIO_WORKER="1",
        BALAG_SOURCE_COMMIT=commit,
        MODAL_TASK_ID=os.environ.get("MODAL_TASK_ID", "missing"),
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        NUMEXPR_NUM_THREADS="1",
        UV_CONCURRENT_DOWNLOADS="1",
        UV_CONCURRENT_BUILDS="1",
        PYTHONPATH=str(root),
    )
    run_checked(
        ["uv", "sync", "--locked"], cwd=root, env=env, phase="graph-dependencies", timeout=240
    )
    code = """from pathlib import Path
from scripts.spatial_public_wheel import build_install
import json
root=Path.cwd();output=root/'wheel-evidence';output.mkdir()
installed,wheel=build_install(root,root/'wheel-build',output,'graph')
(output/'wheel.json').write_text(json.dumps(wheel))
"""
    run_checked(
        ["uv", "run", "python", "-c", code], cwd=root, env=env, phase="graph-wheel", timeout=300
    )
    return env, json.loads((root / "wheel-evidence/wheel.json").read_text())


def bind_coordinator(root, env):
    """Single-use coordinator: package logic is installed, DSP remains in children."""
    root = Path(root)
    sites = list((root / ".venv/lib").glob("python*/site-packages"))
    if len(sites) != 1:
        raise ValueError("Expected one pinned coordinator dependency environment")
    installed = root / "wheel-build/installed"
    sys.path[:0] = [str(installed), str(sites[0]), str(root)]
    os.environ.update(env)
    import balag

    if Path(balag.__file__).parent != installed / "balag":
        raise ValueError("Coordinator package did not load from its installed wheel")
    return installed
