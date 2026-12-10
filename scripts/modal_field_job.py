"""Serial production field worker with separately mounted source/checkpoints."""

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
from scripts.expanded_transport import committed_source, extract_source  # noqa:E402
from scripts.field_job_mount import dispatch, bindings  # noqa:E402
from scripts.indexed_qualification_transport import pack, receive, stream  # noqa:E402
from scripts.modal_music_pack import _run_stage  # noqa:E402
from scripts.modal_circuit_probe import worker as circuit_image  # noqa:E402

app = modal.App("balag-field-job")
image = circuit_image.add_local_python_source(
    "scripts.expanded_transport",
    "scripts.qualification_transport",
    "scripts.indexed_qualification_transport",
    "scripts.field_job_mount",
    "scripts.field_finish_fault",
    "scripts.modal_music_pack",
    "scripts.modal_circuit_probe",
    "scripts.synthesis_limits",
)
if os.environ.get("BALAG_FIELD_INPUT_DIRECTORY"):
    image = image.add_local_dir(
        os.environ["BALAG_FIELD_INPUT_DIRECTORY"], remote_path="/balag-field-input", copy=False
    )
if os.environ.get("BALAG_FIELD_SOURCE_DIRECTORY"):
    image = image.add_local_dir(
        os.environ["BALAG_FIELD_SOURCE_DIRECTORY"], remote_path="/balag-field-source", copy=False
    )


@app.function(image=image, memory=3072, cpu=2, timeout=2700, max_containers=1)
def field_stage(
    archive, commit, attachment_bindings, qualification_control=None, qualification_target=None
):
    mounted, source = Path("/balag-field-input"), Path("/balag-field-source/source.tar.gz")
    if (
        bindings(mounted, source) != attachment_bindings
        or dispatch(mounted, source)["source_commit"] != commit
    ):
        raise ValueError("Mounted field inputs differ from dispatch")
    with tempfile.TemporaryDirectory(prefix="balag-field-production-") as folder:
        root = Path(folder)
        extract_source(archive, root, expected_commit=commit)
        if qualification_control is not None:
            import hashlib
            from scripts.field_finish_fault import TARGET

            selected_target = qualification_target or TARGET
            if selected_target not in (TARGET, "experiments/spatial-field-public-v2/targets.json"):
                raise ValueError("Unknown frozen qualification target")
            raw = (root / selected_target).read_bytes()
            target = json.loads(raw)
            expected = {**target["fault_control"], "target_sha256": hashlib.sha256(raw).hexdigest()}
            if (
                qualification_control != expected
                or expected["plan_id"] != dispatch(mounted, source)["plan_id"]
            ):
                raise ValueError(
                    "Qualification failure control differs from its committed frozen target"
                )
        incoming = root / "incoming"
        shutil.copytree(mounted, incoming)
        incoming_source = root / "source.tar.gz"
        shutil.copyfile(source, incoming_source)
        if bindings(incoming, incoming_source) != attachment_bindings:
            raise ValueError("Field inputs changed while freezing worker attachments")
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
            env["BALAG_FIELD_QUALIFICATION_CONTROL"] = json.dumps(qualification_control)
        _run_stage(["uv", "sync", "--locked"], root, env, "field-dependency-sync", 240)
        # Build/install happens only on this existing bounded remote worker.
        bootstrap = """
import json, os, sys, shutil
from pathlib import Path
from scripts.spatial_public_wheel import build_install
from scripts.ci_stream import run_checked
from balag import jobs
from balag.bounded_io import read_json
from balag.render_journal import _atomic_json
root = Path.cwd()
build_output = root / "wheel-evidence"
build_output.mkdir()
installed, wheel = build_install(root, root / "wheel-build", build_output, "field")
boundary_error = None
try:
    run_checked(["nice", "-n", "10", sys.executable, "-I", str(root / "scripts/field_job_child.py"),
        "--installed", str(installed), "--root", str(root), "--inputs", str(root / "incoming"),
        "--source", str(root / "source.tar.gz"), "--output", str(root / "output"), "--work", str(root / "work")],
        cwd=root / "wheel-build", env=dict(os.environ), timeout=2200, phase="installed-field-work")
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
            "field-installed-execution",
            2450,
        )
        receipt = pack(root / "output", root / "return", commit)
        yield from stream(root / "return", receipt)


def receive_worker(
    input_directory,
    source_capsule,
    output,
    *,
    qualification_control=None,
    qualification_target=None,
):
    inputs, source = Path(input_directory).resolve(), Path(source_capsule).resolve()
    if (
        inputs != Path(os.environ["BALAG_FIELD_INPUT_DIRECTORY"]).resolve()
        or source.parent != Path(os.environ["BALAG_FIELD_SOURCE_DIRECTORY"]).resolve()
        or source.name != "source.tar.gz"
    ):
        raise ValueError("Field mounts require their exact separately bound paths")
    request = dispatch(inputs, source)
    from scripts.field_finish_fault import TARGET

    selected_target = qualification_target or TARGET
    if selected_target not in (TARGET, "experiments/spatial-field-public-v2/targets.json") or (
        qualification_target and qualification_control is None
    ):
        raise ValueError("Explicit qualification target requires its bound control")
    archive, commit = committed_source(
        inputs=(selected_target,) if qualification_control is not None else ()
    )
    if commit != request["source_commit"]:
        raise ValueError("Field controller commit changed after dispatch preparation")
    receipt = receive(
        field_stage.remote_gen(
            archive, commit, bindings(inputs, source), qualification_control, qualification_target
        ),
        output,
        commit,
    )
    print("BALAG_FIELD_RETURN=" + json.dumps(receipt), flush=True)


@app.local_entrypoint()
def main(input_directory: str, source_capsule: str, output: str):
    receive_worker(input_directory, source_capsule, output)
