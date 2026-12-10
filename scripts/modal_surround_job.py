"""Serial consumer surround worker with separate metadata and completed-field mounts."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

import modal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from scripts.modal_media_image import base_image  # noqa:E402
from scripts.expanded_transport import committed_source, extract_source  # noqa:E402
from scripts.indexed_qualification_transport import pack, receive, stream  # noqa:E402
from scripts.modal_music_pack import _run_stage  # noqa:E402
from scripts.surround_job_mount import bindings, dispatch  # noqa:E402
from scripts.surround_finish_fault import TARGET, control  # noqa:E402

app = modal.App("balag-surround-job")
image = base_image.add_local_python_source(
    "scripts.modal_media_image",
    "scripts.expanded_transport",
    "scripts.qualification_transport",
    "scripts.indexed_qualification_transport",
    "scripts.modal_music_pack",
    "scripts.modal_circuit_probe",
    "scripts.synthesis_limits",
    "scripts.surround_export_mount",
    "scripts.field_job_mount",
    "scripts.surround_job_mount",
    "scripts.surround_finish_fault",
)
if os.environ.get("BALAG_SURROUND_INPUT_DIRECTORY"):
    image = image.add_local_dir(
        os.environ["BALAG_SURROUND_INPUT_DIRECTORY"],
        remote_path="/balag-surround-metadata",
        copy=False,
    )
if os.environ.get("BALAG_SURROUND_FIELD_DIRECTORY"):
    image = image.add_local_dir(
        os.environ["BALAG_SURROUND_FIELD_DIRECTORY"],
        remote_path="/balag-surround-field",
        copy=False,
    )


@app.function(image=image, memory=3072, cpu=2, timeout=2700, max_containers=1)
def surround_stage(archive, commit, attachment_bindings, qualification_control=None):
    mounted, field = Path("/balag-surround-metadata"), Path("/balag-surround-field")
    if (
        bindings(mounted, field) != attachment_bindings
        or dispatch(mounted, field)["source_commit"] != commit
    ):
        raise ValueError("Mounted surround inputs differ from their dispatch")
    with tempfile.TemporaryDirectory(prefix="balag-surround-production-") as folder:
        root = Path(folder)
        extract_source(archive, root, expected_commit=commit)
        if qualification_control is not None and (
            control(root) != qualification_control
            or qualification_control["plan_id"] != dispatch(mounted, field)["plan_id"]
        ):
            raise ValueError("Surround qualification control differs from the committed target")
        incoming, incoming_field = root / "incoming", root / "incoming-field"
        shutil.copytree(mounted, incoming)
        shutil.copytree(field, incoming_field)
        if bindings(incoming, incoming_field) != attachment_bindings:
            raise ValueError("Surround attachments changed while freezing worker inputs")
        env = {
            k: os.environ[k]
            for k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
            if k in os.environ
        }
        env.update(
            BALAG_AUDIO_WORKER="1",
            BALAG_SOURCE_COMMIT=commit,
            MODAL_TASK_ID=os.environ.get("MODAL_TASK_ID", "missing"),
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            NUMEXPR_NUM_THREADS="1",
            MPLBACKEND="Agg",
            UV_CONCURRENT_BUILDS="1",
            UV_CONCURRENT_DOWNLOADS="1",
        )
        if qualification_control is not None:
            env["BALAG_SURROUND_QUALIFICATION_CONTROL"] = json.dumps(qualification_control)
        _run_stage(["uv", "sync", "--locked"], root, env, "surround-dependency-sync", 240)
        bootstrap = """
import os, shutil, sys
from pathlib import Path
from scripts.spatial_public_wheel import build_install
from scripts.ci_stream import run_checked
from balag import jobs
from balag.bounded_io import read_json
from balag.render_journal import _atomic_json
root = Path.cwd()
build_output = root / "wheel-evidence"
build_output.mkdir()
installed, wheel = build_install(root, root / "wheel-build", build_output, "surround")
boundary_error = None
try:
    run_checked(["nice", "-n", "10", sys.executable, "-I", str(root / "scripts/surround_job_child.py"),
        "--installed", str(installed), "--root", str(root), "--inputs", str(root / "incoming"),
        "--field", str(root / "incoming-field"), "--output", str(root / "output"), "--work", str(root / "work")],
        cwd=root / "wheel-build", env=dict(os.environ), timeout=2200, phase="installed-surround-work")
except Exception as error:
    if not (root / "output/attempt.json").is_file():
        raise
    boundary_error = type(error).__name__ + ": " + str(error)[-1500:]
state = read_json(root / "output/attempt.json", 4 * 1024**2)
jobs._unseal(state, "id")
if boundary_error:
    state.update(outcome="failed", installed_boundary_error=boundary_error)
shutil.copytree(build_output / "wheels", root / "output/wheels")
state.update(installed_wheel=wheel, provider_task_id=os.environ["MODAL_TASK_ID"])
state.pop("id")
fd = os.open(root / "output", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
try: _atomic_json(fd, "attempt.json", jobs._seal(state, "id"), 4 * 1024**2)
finally: os.close(fd)
"""
        _run_stage(
            ["nice", "-n", "10", "uv", "run", "python", "-u", "-c", bootstrap],
            root,
            env,
            "surround-installed-execution",
            2450,
        )
        receipt = pack(root / "output", root / "return", commit)
        yield from stream(root / "return", receipt)


def receive_worker(input_directory, field_snapshot, output, *, qualification_control=None):
    inputs, field = Path(input_directory).resolve(), Path(field_snapshot).resolve()
    if (
        inputs != Path(os.environ["BALAG_SURROUND_INPUT_DIRECTORY"]).resolve()
        or field != Path(os.environ["BALAG_SURROUND_FIELD_DIRECTORY"]).resolve()
    ):
        raise ValueError("Surround mounts require their exact separately bound paths")
    request = dispatch(inputs, field)
    archive, commit = committed_source(
        inputs=(TARGET,) if qualification_control is not None else ()
    )
    if commit != request["source_commit"]:
        raise ValueError("Surround controller commit changed after dispatch preparation")
    receipt = receive(
        surround_stage.remote_gen(archive, commit, bindings(inputs, field), qualification_control),
        output,
        commit,
    )
    print("BALAG_SURROUND_RETURN=" + json.dumps(receipt), flush=True)


@app.local_entrypoint()
def main(input_directory: str, field_snapshot: str, output: str):
    receive_worker(input_directory, field_snapshot, output)
