"""Durable typed controller for independently returned processed-session stages."""
import os
from pathlib import Path
import re
import tempfile
import uuid

from . import jobs, production_remote as controller
from . import spatial_processed_session as session, processed_session_transfer as transfer
from . import processed_session_wire as wire
from .authoring import _directory
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .job_transport import _publish_new
from .spatial_master_stage import seal
from .spatial_review_policy import HONEY_IMMERSIVE_INTENTS, IMMERSIVE_REVIEW_INTENTS, TRILOGY_FULL_INTENTS, TRILOGY_FULL_TIMEOUT_SECONDS, TRILOGY_I_FULL_INTENT

CONTRACT="production-processed-session-remote-v1"
APP_DESCRIPTION="balag-processed-session"
MAX_METADATA=1024**2


def _package(root, commit, qualification):
    from scripts.expanded_transport import committed_source
    inputs=() if qualification is None else (qualification["target"],)
    archive,actual=committed_source(inputs=inputs,commit=commit,root=controller.REPOSITORY)
    if actual!=commit:
        raise BalagError("Processed engine source differs from its pinned commit.")
    (root/"engine.tar.gz").write_bytes(archive)
    return jobs._hash_file(root/"engine.tar.gz",maximum=32*1024**2)


def create(directory, output, *, expected_session_id, qualification=None):
    root,config,intent,_=session._read(directory,expected_session_id)
    output=Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(root) or root.is_relative_to(output):
        raise BalagError("Processed remote handle needs a new directory outside its session.")
    if qualification is not None:
        if (set(qualification)!={"target","sha256"}
                or qualification["target"]!="experiments/spatial-processed-remote-v1/targets.json"
                or not session._hash(qualification["sha256"])):
            raise BalagError("Unknown frozen processed qualification control.")
    commit=controller._committed()
    with tempfile.TemporaryDirectory(prefix=".processed-remote-",dir=output.parent) as folder:
        staged=Path(folder)/"handle"
        staged.mkdir()
        engine=_package(staged,commit,qualification)
        handle=seal({"contract":CONTRACT,"provider":"modal","session_id":config["id"],
            "intent_id":intent["id"],"session_path":os.path.relpath(root,output),
            "source_commit":commit,"engine":engine,"qualification":qualification})
        wire.save(staged,"remote.json",handle)
        (staged/"control.lock").touch(mode=0o600)
        _publish_new(staged,output)
    return inspect(output,expected_id=handle["id"])


def _read(directory, expected_id):
    try:
        return _read_checked(directory,expected_id)
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError) as error:
        raise BalagError("Invalid processed remote metadata/location binding.") from error


def _read_checked(directory, expected_id):
    root=_directory(directory)
    handle=read_json(root/"remote.json",MAX_METADATA)
    jobs._unseal(handle,"id")
    if (set(handle)!={"contract","provider","session_id","intent_id","session_path","source_commit","engine","qualification","id"}
            or handle["contract"]!=CONTRACT or handle["provider"]!="modal" or handle["id"]!=expected_id
            or not session._hash(expected_id) or not isinstance(handle["source_commit"],str)
            or not re.fullmatch("[a-f0-9]{40}",handle["source_commit"])):
        raise BalagError("Invalid processed remote handle or external identity.")
    location=root/"location.json"
    path=handle["session_path"]
    if location.exists() or location.is_symlink():
        value=read_json(location,MAX_METADATA)
        jobs._unseal(value,"id")
        if set(value)!={"contract","handle_id","session_path","id"} or value["contract"]!="processed-remote-location-v1" or value["handle_id"]!=handle["id"]:
            raise BalagError("Invalid processed remote location binding.")
        path=value["session_path"]
    studio=_directory(root/path)
    _,config,intent,_=session._read(studio,handle["session_id"])
    if config["intent_id"]!=handle["intent_id"] or intent["id"]!=handle["intent_id"]:
        raise BalagError("Processed remote handle points at another session/intent.")
    return root,handle,studio


def locate(directory, target, *, expected_id):
    root=_directory(directory)
    handle=read_json(root/"remote.json",MAX_METADATA)
    jobs._unseal(handle,"id")
    if handle["id"]!=expected_id or handle["contract"]!=CONTRACT:
        raise BalagError("Foreign processed remote handle location request.")
    target,config,_,_=session._read(target,handle["session_id"])
    if config["intent_id"]!=handle["intent_id"]:
        raise BalagError("Location does not have the original processed intent.")
    with controller._control(root):
        wire.save(root,"location.json",seal({"contract":"processed-remote-location-v1",
            "handle_id":expected_id,"session_path":os.path.relpath(target,root)}))
    return inspect(root,expected_id=expected_id)


def _attempts(root, handle):
    rows=[]
    for path in sorted(root.glob("attempt-[0-9][0-9][0-9].json")):
        value=read_json(path,MAX_METADATA)
        jobs._unseal(value,"id")
        if (value.get("contract")!="processed-remote-attempt-v1" or value.get("handle_id")!=handle["id"]
                or value.get("index")!=len(rows)+1 or path.name!=f"attempt-{len(rows)+1:03d}.json" or len(rows)>=64):
            raise BalagError("Corrupt, reordered or excessive processed remote attempts.")
        rows.append(value)
    return rows


def _input_path(root, attempt):
    index=attempt.get("input_index",attempt["index"])
    if type(index) is not int or not 1<=index<=attempt["index"]<=64:
        raise BalagError("Invalid retained processed input index.")
    return root/f"attempt-{index:03d}-input"


def _dispatch(root, attempt):
    path=_input_path(root,attempt)
    value=transfer.inspect(path,expected_dispatch_id=attempt["dispatch_id"])
    if value["source_commit"]!=attempt["source_commit"] or value["handle_id"]!=attempt["handle_id"]:
        raise BalagError("Retained processed dispatch differs from its attempt.")
    return value


def _reusable_input(root, handle, studio, prior, *, source_jobs, max_steps):
    """Reuse only the same fully sourced, unchanged sealed dispatch snapshot."""
    if not prior or source_jobs or not prior[-1].get("dispatch_id"):
        return None
    previous=prior[-1]
    value=_dispatch(root,previous)
    progress=read_json(studio/"progress.json",MAX_METADATA)
    jobs._unseal(progress,"id")
    if any(value[k]!=handle[v] for k,v in (("session_id","session_id"),("intent_id","intent_id"),
                                          ("source_commit","source_commit"),("handle_id","id"))):
        raise BalagError("Retained processed input belongs to another session/intent.")
    if (value["seed_progress_id"]!=progress["id"] or value["max_steps"]!=max_steps
            or value["qualification"]!=handle["qualification"]
            or not all(row.get("attachment","").startswith("packets/") for row in value["source_inputs"].values())):
        return None
    return _input_path(root,previous),value,previous.get("input_index",previous["index"])


def _provider(root, attempt):
    path=root/f"attempt-{attempt['index']:03d}-received/provider.json"
    saved=None
    if path.exists() or path.is_symlink():
        value=read_json(path,4096)
        if (set(value)!={"contract","dispatch_id","app_id"} or value["contract"]!="processed-remote-provider-v1"
                or value["dispatch_id"]!=attempt.get("dispatch_id") or not isinstance(value["app_id"],str)
                or not controller.APP.fullmatch(value["app_id"])):
            raise BalagError("Invalid exact-provider binding.")
        saved=value["app_id"]
    logged=controller._app_from_log(root,attempt)
    if saved and logged and saved!=logged:
        raise BalagError("Processed provider receipt and log disagree.")
    return saved or logged


def _submission_rejection(root, attempt):
    """Recognize the pinned large-launcher's explicit pre-worker budget denial."""
    if (type(attempt.get("returncode")) is not int or attempt["returncode"]!=1
            or type(attempt.get("index")) is not int or not 1<=attempt["index"]<=64
            or attempt.get("log")!=f"attempt-{attempt['index']:03d}.log"):
        return None
    received=root/f"attempt-{attempt['index']:03d}-received"
    if received.is_symlink() or (received.exists() and any(received.iterdir())):
        return None
    try:
        log=root/attempt["log"]
        text=read_regular(log,64*1024).decode("utf-8")
        guards=[__import__("json").loads(line.split("HONEY_UPLOAD_BOUNDS=",1)[1])
                for line in text.splitlines() if line.startswith("HONEY_UPLOAD_BOUNDS=")]
        if (len(guards)!=1 or guards[0].get("modal_version")!="1.6.4"
                or any(marker in text for marker in ("Initialized.","HONEY_WORKER_RESOURCES=","BALAG_PROGRESS=","Created Function"))
                or re.search(r"ap-[A-Za-z0-9]+",text)
                or not re.search(r"(?m)^Error: Workspace ac-[A-Za-z0-9]+ has exceeded its spend limit\s*$",text)):
            return None
        return {"reason":"workspace_spend_limit","worker_not_started":True,
                "log":jobs._hash_file(log,maximum=64*1024)}
    except (BalagError,OSError,ValueError,TypeError,AttributeError):
        return None


def _record_rejection(attempt, rejection):
    attempt["dispatch_attempted_at"]=attempt.pop("dispatch_started_at")
    attempt.update(provider_rejection=rejection,state="not_dispatched")


def inspect(directory, *, expected_id, live=False, max_bytes=12000):
    root,handle,studio=_read(directory,expected_id)
    status=session.inspect(studio,expected_id=handle["session_id"])
    attempts=_attempts(root,handle)
    last=attempts[-1] if attempts else None
    provider=_provider(root,last) if last else None
    observed=controller._observe(provider,description=APP_DESCRIPTION) if live and provider else None
    value={"contract":"processed-remote-status-v1","handle_id":handle["id"],"source_commit":handle["source_commit"],
        "session":status,"attempts":len(attempts),"last_attempt":None if last is None else {
            k:last.get(k) for k in ("index","state","dispatch_id","returncode","finished_at")},
        "controller_alive":bool(last and not last.get("finished_at") and controller._alive(last.get("controller"))),
        "child_alive":bool(last and controller._alive(last.get("child"))),"app_id":provider,
        "provider_observation":observed,"scope":"Cached typed handle/session progress and explicit optional exact-provider observation. No submission or hearing inference."}
    rejected=_submission_rejection(root,last) if last else None
    if rejected:
        value["submission_rejection"]=rejected
    if type(max_bytes) is not int or not 1024<=max_bytes<=MAX_METADATA or len(jobs._json(value))>max_bytes:
        raise BalagError("Processed remote status exceeds its JSON budget.")
    return value


def consume(directory, inputs, received, frames, *, expected_id, app_id, interrupt_after=None):
    root,handle,studio=_read(directory,expected_id)
    dispatch=transfer.inspect(inputs,expected_dispatch_id=read_json(Path(inputs)/"dispatch.json",MAX_METADATA)["id"])
    if (any(dispatch[k]!=handle[v] for k,v in (("handle_id","id"),("session_id","session_id"),
                                               ("intent_id","intent_id"),("source_commit","source_commit")))
            or not isinstance(app_id,str) or not controller.APP.fullmatch(app_id)):
        raise BalagError("Incoming stream/provider belongs to another handle.")
    received=Path(received)
    _directory(received)
    provider={"contract":"processed-remote-provider-v1","dispatch_id":dispatch["id"],"app_id":app_id}
    receipt=received/"provider.json"
    if receipt.exists() or receipt.is_symlink():
        if read_json(receipt,4096)!=provider:
            raise BalagError("Existing provider receipt differs; preserve its original binding.")
    else:
        wire.save(received,"provider.json",provider,4096)
    metrics={}
    with session.adoption_batch(studio,expected_id=handle["session_id"],metrics=metrics) as adopt:
        result=wire.receive(frames,received,dispatch,transfer.adopter(studio,dispatch,interrupt_after=interrupt_after,adopt_packet=adopt),
            retained_packet=_retained_packets(studio,handle),admit_packet=_packet_admission(studio,handle))
    print("PROCESSED_VALIDATION_PROFILE="+__import__("json").dumps({"phase":"incremental-adoption",**metrics}),flush=True)
    return result


def _retained_packets(studio, handle):
    """Full-trilogy returns keep one authenticated canonical packet body."""
    if handle["intent_id"] not in TRILOGY_FULL_INTENTS:
        return None
    def resolve(header):
        state=jobs._unseal(read_json(studio/"progress.json",MAX_METADATA),"id")
        capsule={k:header[k] for k in ("kind","artifact_id","bytes","sha256")}
        if (header["session_id"]!=handle["session_id"] or state["session_id"]!=handle["session_id"]
                or state["packets"].get(header["stage"],{}).get("capsule")!=capsule):
            raise BalagError("Canonical packet is not registered to this exact session and header.")
        return studio/"packets"/(header["stage"]+".tar.gz")
    return resolve


def _packet_admission(studio, handle):
    """Reserve actual received/copy bytes plus bounded expansion and1GiBheadroom."""
    if handle["intent_id"] not in TRILOGY_FULL_INTENTS:
        return None
    import shutil
    intent=read_json(studio/"intent/intent.json",MAX_METADATA)
    bounds={"source-"+w["job_id"]:w["budget"]["maximum_selected_return_bytes"] for w in intent["source_windows"]}
    for chunk in intent["chunks"]:
        bounds["field-"+str(chunk["index"])]=chunk["work"]["budget"]["maximum_derivative_bytes"]
        bounds["master-"+str(chunk["index"])]=32*1024**2
    def admit(header):
        expanded=0
        if header["type"]=="packet":
            if header["stage"] not in bounds:
                raise BalagError("Packet is outside the admitted full intent.")
            state=jobs._unseal(read_json(studio/"progress.json",MAX_METADATA),"id")
            if state["session_id"]!=handle["session_id"]:
                raise BalagError("Full-render storage admission belongs to another session.")
            capsule={k:header[k] for k in ("kind","artifact_id","bytes","sha256")}
            if state["packets"].get(header["stage"],{}).get("capsule")==capsule:
                return  # Closed canonical replay allocates no new audio artifact.
            expanded=bounds[header["stage"]]
        needed=2*header["bytes"]+expanded+1024**3
        if shutil.disk_usage(studio).free < needed:
            raise BalagError("Full-render packet exceeds current disk headroom; closed prefix retained. Free space before resume.")
    return admit


def recover(directory, *, expected_id):
    root,handle,studio=_read(directory,expected_id)
    attempts=_attempts(root,handle)
    retained=[(attempt,root/f"attempt-{attempt['index']:03d}-received") for attempt in attempts]
    retained=[(attempt,path) for attempt,path in retained if path.is_dir() and (path/"binding.json").exists()]
    if not retained:
        # No returned packet can be adopted. Authenticate the prefix once;
        # opening a batch would warm and freshly rescan it for no new work.
        return session.inspect(studio,expected_id=handle["session_id"],verify=True)
    metrics={}
    verified={}
    with session.adoption_batch(studio,expected_id=handle["session_id"],metrics=metrics,verified_status=verified) as adopt:
        for attempt,received in retained:
            value=_dispatch(root,attempt)
            wire.recover(received,value,transfer.adopter(studio,value,adopt_packet=adopt),
                retained_packet=_retained_packets(studio,handle),admit_packet=_packet_admission(studio,handle))
    print("PROCESSED_VALIDATION_PROFILE="+__import__("json").dumps({"phase":"remote-recovery",**metrics}),flush=True)
    return verified


def _engine(root, handle):
    from scripts.expanded_transport import extract_source
    packet=root/"engine.tar.gz"
    if jobs._hash_file(packet,maximum=32*1024**2)!=handle["engine"]:
        raise BalagError("Pinned processed engine archive changed.")
    output=root/"engine"
    if output.exists() or output.is_symlink():
        _directory(output)
        # Always verify the exact archived package, not mutable engine files.
        # Extraction is a disposable launch view; retain a separate view per run.
        output=root/("engine-"+uuid.uuid4().hex[:12])
    extract_source(packet.read_bytes(),output,expected_commit=handle["source_commit"])
    return output


def _delivery_complete(root, handle):
    if handle["intent_id"] not in IMMERSIVE_REVIEW_INTENTS:
        return True
    for path in root.glob("attempt-*-received/result.json"):
        result = read_json(path, MAX_METADATA)
        review = result.get("worker", {}).get("honey_immersive_review")
        if result.get("outcome") != "complete" or not review:
            continue
        for header in path.parent.glob("file-*/header.json"):
            value = read_json(header,4096)
            if (value.get("stage") == "honey-immersive-review"
                    and {k:value[k] for k in ("bytes","sha256")} == review
                    and (header.parent/"payload.bin").is_file()
                    and (header.parent/"adopted.json").is_file()):
                # run() has just replayed the wire's full-hash recovery.
                return True
    return False


def run(directory, *, expected_id, source_jobs=(), max_steps=416, wait_seconds=0, interrupt_after=None):
    if type(wait_seconds) is not int or not 0<=wait_seconds<=60:
        raise BalagError("Processed provider stop observation wait must be0..60seconds.")
    if type(max_steps) is not int or not 1<=max_steps<=416:
        raise BalagError("Processed dispatch requires1..416integer steps.")
    root=_directory(directory)
    with controller._control(root):
        root,handle,studio=_read(root,expected_id)
        nonpreemptible=os.environ.get("BALAG_TRILOGY_NONPREEMPTIBLE")=="1"
        if nonpreemptible and (handle["intent_id"]!=TRILOGY_I_FULL_INTENT or os.environ.get("BALAG_HONEY_LARGE_WORKER")=="1"):
            raise BalagError("Non-preemptible allocation is restricted to frozen full movement I, without the Honey large worker.")
        status=recover(root,expected_id=expected_id)
        if status["complete"] and _delivery_complete(root,handle):
            return inspect(root,expected_id=expected_id)
        if interrupt_after is not None and (handle["qualification"] is None or interrupt_after!="receiver-0"):
            raise BalagError("Packet interruption is restricted to the frozen qualification handle.")
        prior=_attempts(root,handle)
        observed=None
        if prior:
            last=prior[-1]
            if not last.get("finished_at") and any(controller._alive(last.get(k)) for k in ("controller","child")):
                raise BalagError("Previous processed controller is live; inspect the same handle.")
            rejected=_submission_rejection(root,last)
            if last.get("provider_rejection") and rejected!=last["provider_rejection"]:
                raise BalagError("Retained provider rejection proof changed; preserve and inspect the exact attempt.")
            if last.get("dispatch_started_at") and rejected:
                _record_rejection(last,rejected)
                wire.save(root,f"attempt-{last['index']:03d}.json",seal({k:v for k,v in last.items() if k!="id"}))
            if last.get("dispatch_started_at"):
                import time
                deadline=time.monotonic()+wait_seconds
                while True:
                    app=_provider(root,last)
                    observed=controller._observe(app,description=APP_DESCRIPTION) if app else None
                    if observed and observed["state"]=="stopped":
                        break
                    if not observed or observed["state"] not in ("stopping...","ephemeral","ephemeral (detached)") or time.monotonic()>=deadline:
                        raise BalagError("Previous processed provider is live or unknown; do not redispatch.")
                    time.sleep(min(2,max(0,deadline-time.monotonic())))
        if len(prior)>=64:
            raise BalagError("Processed remote handle retains at most64attempts.")
        index=len(prior)+1
        prefix=f"attempt-{index:03d}"
        attempt={"contract":"processed-remote-attempt-v1","handle_id":handle["id"],"index":index,
            "source_commit":handle["source_commit"],"state":"preparing","started_at":controller._now(),
            "controller":controller._pid(),"child":None,"log":prefix+".log","prior_provider_observation":observed}
        def save(child=None):
            if child is not None:
                attempt["child"]=child
            wire.save(root,prefix+".json",seal(attempt))
        save()
        try:
            reused=_reusable_input(root,handle,studio,prior,source_jobs=source_jobs,max_steps=max_steps)
            if reused is None:
                inputs=root/(prefix+"-input")
                dispatch=transfer.prepare(studio,inputs,expected_session_id=handle["session_id"],handle_id=handle["id"],
                    source_commit=handle["source_commit"],source_jobs=source_jobs,max_steps=max_steps,qualification=handle["qualification"])
            else:
                inputs,dispatch,attempt["input_index"]=reused
                print("PROCESSED_SNAPSHOT_REUSED="+__import__("json").dumps({"input_index":attempt["input_index"],
                    "dispatch_id":dispatch["id"],"bytes":sum(row["bytes"] for row in dispatch["files"].values())}),flush=True)
            attempt.update(dispatch_id=dispatch["id"],state="prepared")
            save()
            engine=_engine(root,handle)
            received=root/(prefix+"-received")
            received.mkdir()
            command=[*controller._modal(),"run",str(engine/"scripts/modal_processed_session_job.py"),
                "--handle",str(root),"--handle-id",handle["id"],"--inputs",str(inputs),"--received",str(received)]
            if interrupt_after is not None:
                command += ["--interrupt-after",interrupt_after]
            env={**os.environ,"BALAG_PROCESSED_SESSION_INPUT":str(inputs),"MODAL_IMAGE_BUILDER_VERSION":"2024.10"}
            env.pop("BALAG_TRILOGY_FULL_TRANSPORT",None)
            env.pop("BALAG_TRILOGY_NONPREEMPTIBLE",None)
            if handle["intent_id"] in TRILOGY_FULL_INTENTS:
                env["BALAG_TRILOGY_FULL_TRANSPORT"]="1"
                attempt["execution_resources"]={"memory_mib":3072,"cpu":2,"timeout_seconds":TRILOGY_FULL_TIMEOUT_SECONDS,
                                                "max_containers":1,"native_threads":1}
                if nonpreemptible:
                    env["BALAG_TRILOGY_NONPREEMPTIBLE"]="1"
                    attempt["execution_resources"].update(nonpreemptible=True,maximum_cpu=2,
                        maximum_memory_mib=3072,list_price_multiplier=3)
            if os.environ.get("BALAG_HONEY_LARGE_WORKER")=="1":
                if handle["intent_id"] not in ("4ca4fccaa84776adb369367b1707324f8f6e300a759627904dbe2f7197e8bd01", "6207a3d42086fa53b23f151d48abf93a5773575060f4280e81c9faac341369cb", "31f4f3fb3d68441e775fce9c2ca9587e3013591aef221023a92c3c9ae65c4350",*HONEY_IMMERSIVE_INTENTS):
                    raise BalagError("The authorized large worker is scoped to the frozen Honey review.")
                command[len(controller._modal())+1]=str(engine/"scripts/modal_honey_large.py")+"::large"
                env["BALAG_HONEY_PINNED_ENGINE"]=str(engine)
                attempt["execution_resources"]={"memory_mib":16384,"cpu":8,"timeout_seconds":7200,"max_containers":1,"native_threads":1}
            attempt.update(state="running",dispatch_started_at=controller._now())
            save()
            # Namespace package discovery includes cwd and PYTHONPATH, even
            # when the entrypoint itself came from the captured engine. Keep
            # mutable checkout scripts out of Modal's automatic source mounts.
            env["PYTHONPATH"]=os.pathsep.join((str(engine),str(engine/"src")))
            env["UV_PROJECT_ENVIRONMENT"]=str(engine/".venv")
            code=controller._launch(command,root/(prefix+".log"),save,env=env,cwd=engine)
            attempt["returncode"]=code
            rejected=_submission_rejection(root,attempt)
            if rejected:
                _record_rejection(attempt,rejected)
                save()
            status=recover(root,expected_id=expected_id)
            if code:
                raise BalagError("Processed transport failed; durable packets/logs retained, inspect its exact provider.")
            result=read_json(received/"result.json",MAX_METADATA)
            attempt["worker_outcome"]=result["outcome"]
            if result["outcome"]=="failed" or (result["outcome"]=="complete" and not status["complete"]):
                raise BalagError("Processed worker failed or returned incomplete stages; retained prefix is recoverable.")
            attempt["state"]="complete" if status["complete"] else "bounded_partial"
        except BaseException:
            attempt["state"]="uncertain" if attempt.get("dispatch_started_at") else "not_dispatched"
            raise
        finally:
            attempt["finished_at"]=controller._now()
            save()
    return inspect(root,expected_id=expected_id)
