"""Existing serial3GiBworker, independent incremental packets and exact provider."""
import os
from pathlib import Path
import sys
import tempfile

import modal

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT)]
from scripts.expanded_transport import extract_source  # noqa:E402
from scripts.modal_circuit_probe import worker  # noqa:E402
from scripts.modal_music_pack import _run_stage  # noqa:E402

if os.environ.get("BALAG_TRILOGY_FULL_TRANSPORT")=="1" and modal.is_local():
    from scripts.honey_modal_upload import configure
    configure()  # Before App initialization/mount upload; local transport only.

app=modal.App("balag-processed-session")
image=worker.add_local_python_source("scripts.expanded_transport","scripts.modal_circuit_probe",
    "scripts.modal_music_pack","scripts.synthesis_limits")
if os.environ.get("BALAG_PROCESSED_SESSION_INPUT"):
    image=image.add_local_dir(os.environ["BALAG_PROCESSED_SESSION_INPUT"],remote_path="/processed-input",copy=False)


def worker_options():
    """Premium allocation is opt-in and restricted to the frozen full-I request."""
    options={"memory":3072,"cpu":2,"timeout":2700,"max_containers":1}
    if os.environ.get("BALAG_TRILOGY_NONPREEMPTIBLE")=="1":
        from balag.bounded_io import read_json
        from balag.spatial_review_policy import TRILOGY_I_FULL_INTENT,TRILOGY_FULL_TIMEOUT_SECONDS
        inputs=os.environ.get("BALAG_PROCESSED_SESSION_INPUT")
        if not inputs or read_json(Path(inputs)/"dispatch.json",1024**2).get("intent_id")!=TRILOGY_I_FULL_INTENT:
            raise ValueError("Non-preemptible allocation requires the exact frozen full-I dispatch.")
        options.update(memory=(3072,3072),cpu=(2,2),timeout=TRILOGY_FULL_TIMEOUT_SECONDS,nonpreemptible=True)
    return options


@app.function(image=image,**worker_options())
def execute(archive,commit,dispatch_id,honey_progress=False):
    with tempfile.TemporaryDirectory(prefix="processed-production-") as folder:
        root=Path(folder)
        extract_source(archive,root,expected_commit=commit)
        env={k:os.environ[k] for k in ("PATH","HOME","LANG","LC_ALL","TMPDIR") if k in os.environ}
        env.update(BALAG_AUDIO_WORKER="1",BALAG_SOURCE_COMMIT=commit,MODAL_TASK_ID=os.environ.get("MODAL_TASK_ID","missing"),
            OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",MKL_NUM_THREADS="1",NUMEXPR_NUM_THREADS="1",
            UV_CONCURRENT_DOWNLOADS="1",UV_CONCURRENT_BUILDS="1")
        _run_stage(["uv","sync","--locked"],root,env,"processed-dependency-sync",240)
        sys.path.insert(0,str(root))
        from scripts.processed_session_job_stream import execute as produce
        yield from produce(root,Path("/processed-input"),dispatch_id,env,honey_progress=honey_progress)


@app.local_entrypoint()
def main(handle:str,handle_id:str,inputs:str,received:str,interrupt_after:str=""):
    from balag import production_processed_remote as remote,processed_session_transfer as transfer
    from balag.bounded_io import read_json
    from balag import jobs
    root,bound,_=remote._read(handle,handle_id)
    dispatch=transfer.inspect(inputs,expected_dispatch_id=read_json(Path(inputs)/"dispatch.json",1024**2)["id"])
    if dispatch["source_commit"]!=bound["source_commit"]:
        raise ValueError("Worker source commit differs from the durable handle")
    archive=root/"engine.tar.gz"
    if jobs._hash_file(archive,maximum=32*1024**2)!=bound["engine"]:
        raise ValueError("Pinned worker source archive changed")
    # Modal1.6.4 exposes App.app_id while this local entrypoint is running.
    # Persist it in consume before the generator is advanced or awaited.
    from balag.spatial_review_policy import TRILOGY_IMMERSIVE_INTENTS
    frames = invocation(dispatch['intent_id']).remote_gen(archive.read_bytes(),bound["source_commit"],dispatch["id"],
        honey_progress=dispatch['intent_id'] in TRILOGY_IMMERSIVE_INTENTS)
    if dispatch['intent_id'] in TRILOGY_IMMERSIVE_INTENTS:
        from scripts.honey_stream_progress import files
        from balag.spatial_processed_session import _specs
        intent = read_json(Path(inputs)/'intent/intent.json',1024**2)
        frames = files(frames,received,dispatch,[key for key,_,_ in _specs(intent)])
    remote.consume(root,inputs,received,frames,
        expected_id=handle_id,app_id=app.app_id,interrupt_after=interrupt_after or None)


def invocation(intent_id):
    """Same single3GiB/2CPUworker; longer finite invocation only for frozen full music."""
    from balag.spatial_review_policy import TRILOGY_FULL_INTENTS, TRILOGY_FULL_TIMEOUT_SECONDS
    return execute.with_options(timeout=TRILOGY_FULL_TIMEOUT_SECONDS) if intent_id in TRILOGY_FULL_INTENTS else execute
