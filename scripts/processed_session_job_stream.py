"""Single child process; send each immutable packet before waiting for the next."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys


def execute(root, inputs, dispatch_id, env, *, honey_progress=False):
    root,inputs=Path(root),Path(inputs)
    # Parent framing needs only source-tree stdlib helpers. DSP runs solely in
    # the isolated child below, with its installed package first on sys.path.
    sys.path.insert(0,str(root/"src"))
    from balag import processed_session_wire as wire
    from balag.project import digest
    from balag.bounded_io import read_json
    from balag.progress import validate_event
    from balag.spatial_processed_session import _specs
    dispatch=read_json(inputs/"dispatch.json",1024**2)
    assert dispatch["id"]==dispatch_id
    config=read_json(inputs/"session.json",1024**2)
    seed=read_json(inputs/"progress.json",1024**2)
    intent=read_json(inputs/"intent/intent.json",1024**2)
    keys=[key for key, _, _ in _specs(intent)]
    seen=set(seed["packets"])
    work=root/"processed-session"
    reporter=None
    if honey_progress:
        from scripts.honey_stream_progress import Reporter
        reporter=Reporter(dispatch,work,keys)
    def packets():
        if not (work/"progress.json").exists():
            return
        current=read_json(work/"progress.json",1024**2)
        if current["session_id"]!=config["id"] or current["id"]!=digest({k:v for k,v in current.items() if k!="id"}):
            raise ValueError("Worker packet ledger changed identity")
        for key in keys:
            if key in seen or key not in current["packets"]:
                continue
            row=current["packets"][key]["capsule"]
            yield from wire.stream(work/"packets"/(key+".tar.gz"),wire.header(dispatch,key,row),dispatch)
            seen.add(key)
    # Wheel compilation/installation is remote and serial; no provider process
    # imports numerical libraries alongside this one child.
    bootstrap='''import json,sys,os
from pathlib import Path
from scripts.spatial_public_wheel import build_install
from balag.processed_session_wire import save
root=Path.cwd();output=root/'wheel-evidence';output.mkdir()
installed,wheel=build_install(root,root/'wheel-build',output,'current')
save(output,'wheel.json',wheel)
'''
    result=subprocess.run(["nice","-n","10","uv","run","python","-c",bootstrap],cwd=root,env=env,timeout=300)
    if result.returncode:
        raise RuntimeError("Processed worker wheel setup failed before execution")
    wheel=read_json(root/"wheel-evidence/wheel.json",1024**2)
    output=root/"worker-output"
    command=["nice","-n","10","uv","run","python","-I",str(root/"scripts/processed_session_job_child.py"),
        "--installed",str(root/"wheel-build/installed"),"--root",str(root),"--inputs",str(inputs),
        "--dispatch-id",dispatch_id,"--output",str(output),"--work",str(work)]
    process=subprocess.Popen(command,cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
    try:
        if reporter:
            from scripts.honey_stream_progress import lines
            output_lines=lines(process)
            yield reporter.frame()
        else:
            output_lines=iter(lambda:process.stdout.readline(1024**2+1),b"")
        for raw in output_lines:
            if raw is None:
                yield reporter.frame()
                continue
            if len(raw)>1024**2:
                raise ValueError("Processed child log line exceeds1MiB")
            line=raw.decode(errors="replace")
            print(line,end="",flush=True)
            if "BALAG_PROGRESS=" in line:
                try:
                    event=validate_event(json.loads(line.split("BALAG_PROGRESS=",1)[1]))
                except (ValueError,KeyError):
                    continue
                if event["phase"]=="processed-session":
                    if reporter and event.get('item') in keys and event['state'] in ('started','complete'):
                        reporter.event={'stage':event['item'],'state':event['state']}
                    yield from packets()
                    if reporter:
                        yield reporter.frame()
        code=process.wait(timeout=10)
        yield from packets()
        worker=read_json(output/"worker.json",1024**2)
        if code and worker["outcome"]!="failed":
            raise RuntimeError("Child exit status contradicts its saved worker receipt")
        if worker.get("honey_review"):
            review=worker["honey_review"]
            yield from wire.stream(output/"honey-review.zip", wire.header(dispatch,"honey-review",
                {"kind":"evidence","artifact_id":review["sha256"], **review}, evidence=True),dispatch)
        if worker.get("honey_immersive_review"):
            review=worker["honey_immersive_review"]
            yield from wire.stream(output/"honey-immersive-review.zip", wire.header(dispatch,"honey-immersive-review",
                {"kind":"evidence","artifact_id":review["sha256"], **review}, evidence=True),dispatch)
        worker["installed_wheel"]=wheel
        capsule={"kind":"evidence","artifact_id":digest(wheel["members"]),
                 **{k:wheel[k] for k in ("bytes","sha256")}}
        yield from wire.stream(root/"wheel-evidence"/wheel["file"],wire.header(dispatch,"installed-wheel",capsule,evidence=True),dispatch)
        yield {"type":"result","dispatch_id":dispatch_id,"session_id":dispatch["session_id"],
            "source_commit":dispatch["source_commit"],"outcome":worker["outcome"],"worker":worker}
    finally:
        if process.poll() is None:
            os.killpg(process.pid,signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGKILL)
                process.wait()
        process.stdout.close()
