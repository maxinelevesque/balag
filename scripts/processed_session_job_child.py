"""Isolated installed-wheel entrypoint for a serial processed-session worker."""
import argparse
import json
import os
from pathlib import Path
import sys
import traceback


def main():
    p=argparse.ArgumentParser()
    for name in ("installed","root","inputs","dispatch-id","output","work"):
        p.add_argument("--"+name,required=True)
    a=p.parse_args()
    installed,root,inputs,output,work=map(Path,(a.installed,a.root,a.inputs,a.output,a.work))
    sys.path[:0]=[str(installed),str(root)]
    import balag
    assert Path(balag.__file__).parent==installed/"balag"
    from balag import processed_session_transfer as transfer,spatial_processed_session as session
    from balag import processed_session_wire as wire
    from balag.spatial_review_policy import IMMERSIVE_REVIEW_INTENTS
    from balag.progress import observe
    from contextlib import nullcontext
    value=transfer.inspect(inputs,expected_dispatch_id=a.dispatch_id)
    state={"contract":"processed-installed-worker-v1","dispatch_id":value["id"],
           "session_id":value["session_id"],"source_commit":value["source_commit"],"outcome":"started"}
    output.mkdir(exist_ok=True)
    try:
        authored_intent = json.loads((inputs/'intent/intent.json').read_text())
        if authored_intent['master_profile']['schema_version'] == 2:
            from scripts.immersive_master_checks import run
            state["immersive_master_checks"] = run()
        transfer.restore(inputs,work,expected_dispatch_id=value["id"])
        qualification=value["qualification"]
        guard=nullcontext()
        if qualification is not None:
            from balag import jobs
            target=qualification["target"]
            if (target!="experiments/spatial-processed-remote-v1/targets.json"
                    or jobs._hash_file(root/target,maximum=1024**2)["sha256"]!=qualification["sha256"]):
                raise ValueError("Qualification target differs from the committed frozen control")
            t=json.loads((root/target).read_text())
            if value["session_id"]!=t["session_id"]:
                raise ValueError("Qualification may only deny processing for its owned fixture")
            from scripts.window_pool_probe import deny_processing
            guard=deny_processing()
        def progress(event,cache_path):
            print("BALAG_PROGRESS="+json.dumps(event,allow_nan=False),flush=True)
        with guard,observe(progress):
            result=session.work(work,expected_id=value["session_id"],pool=work.parent/"private-pool",max_steps=value["max_steps"])
        state.update(outcome="complete" if result["complete"] else "bounded_partial",status=result)
        if result["complete"] and value["intent_id"] in ("4ca4fccaa84776adb369367b1707324f8f6e300a759627904dbe2f7197e8bd01", "6207a3d42086fa53b23f151d48abf93a5773575060f4280e81c9faac341369cb", "31f4f3fb3d68441e775fce9c2ca9587e3013591aef221023a92c3c9ae65c4350"):
            from scripts.honey_review_consumer import encode
            state["honey_review"] = encode(work, output / "honey-review.zip")
        if result["complete"] and value["intent_id"] in IMMERSIVE_REVIEW_INTENTS:
            from scripts.honey_immersive_consumer import encode
            state["honey_immersive_review"] = encode(work, output / "honey-immersive-review.zip", state["immersive_master_checks"])
        state["loaded_balag_files"]={n:str(Path(m.__file__).resolve()) for n,m in sys.modules.items()
            if n.startswith("balag") and getattr(m,"__file__",None)}
        assert all(Path(n).is_relative_to(installed/"balag") for n in state["loaded_balag_files"].values())
    except BaseException:
        state.update(outcome="failed",traceback=traceback.format_exc()[-12000:])
    finally:
        state["provider_task_id"]=os.environ.get("MODAL_TASK_ID","missing")
        wire.save(output,"worker.json",state)
    return 0 if state["outcome"]!="failed" else 1


if __name__=="__main__":
    raise SystemExit(main())
