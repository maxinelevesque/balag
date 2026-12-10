"""Bounded controller upload and invocation resources for the captured Honey App."""
import importlib
import json
import os
from pathlib import Path
import sys

ENGINE=Path(os.environ["BALAG_HONEY_PINNED_ENGINE"]).resolve(strict=True)
sys.path[:0]=[str(ENGINE/"src"),str(ENGINE)]
from scripts.honey_modal_upload import configure  # noqa:E402
from balag.spatial_review_policy import HONEY_IMMERSIVE_INTENTS  # noqa:E402
configure()
pinned=importlib.import_module("scripts.modal_processed_session_job")
assert Path(pinned.__file__).resolve()==ENGINE/"scripts/modal_processed_session_job.py"
app=pinned.app
OPTIONS={"memory":16384,"cpu":8,"timeout":7200,"max_containers":1}


def configured_worker():
    return pinned.execute.with_options(**OPTIONS)


@app.local_entrypoint()
def large(handle:str,handle_id:str,inputs:str,received:str):
    from balag import jobs, production_processed_remote as remote, processed_session_transfer as transfer
    from balag.bounded_io import read_json
    root,bound,_=remote._read(handle,handle_id)
    dispatch=transfer.inspect(inputs,expected_dispatch_id=read_json(Path(inputs)/"dispatch.json",1024**2)["id"])
    assert bound["intent_id"] in ("4ca4fccaa84776adb369367b1707324f8f6e300a759627904dbe2f7197e8bd01", "6207a3d42086fa53b23f151d48abf93a5773575060f4280e81c9faac341369cb", "31f4f3fb3d68441e775fce9c2ca9587e3013591aef221023a92c3c9ae65c4350",*HONEY_IMMERSIVE_INTENTS)
    assert dispatch["source_commit"]==bound["source_commit"]
    archive=root/"engine.tar.gz"
    assert jobs._hash_file(archive,maximum=32*1024**2)==bound["engine"]
    print("HONEY_WORKER_RESOURCES="+json.dumps({**OPTIONS,"audio_engine_commit":bound["source_commit"],
        "native_numerical_threads":1,"same_app":True}),flush=True)
    from scripts.honey_stream_progress import files
    from balag.spatial_processed_session import _specs
    intent=read_json(Path(inputs)/'intent/intent.json',1024**2)
    keys=[key for key,_,_ in _specs(intent)]
    frames=files(configured_worker().remote_gen(archive.read_bytes(),bound["source_commit"],dispatch["id"],honey_progress=True),received,dispatch,keys)
    remote.consume(root,inputs,received,frames,
        expected_id=handle_id,app_id=app.app_id)
