"""Authenticate independent processed-session inputs and adopt incremental files."""
from pathlib import Path
import stat

from . import jobs, spatial_processed_session as session
from . import processed_session_wire as wire
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .processed_window_worker import lease
from .spatial_master_stage import seal

CONTRACT="processed-session-dispatch-v2"
LEGACY_CONTRACT="processed-session-dispatch-v1"
MAX_METADATA=1024**2
CONTEXT={"session.json","progress.json","intent/intent.json","intent/summary.json"}


def _files(root, config, state, inputs):
    names=CONTEXT|{"receiver/"+n for n in config["receiver_files"]}
    names|={"packets/"+key+".tar.gz" for key in state["packets"]}
    names|={row.get("attachment","source-inputs/"+job+".tar.gz") for job,row in inputs.items()}
    result={n:jobs._hash_file(root/n,maximum=512*1024**2 if n.endswith(".tar.gz") else 2*1024**2) for n in sorted(names)}
    if sum(r["bytes"] for r in result.values())>32*1024**3+4*1024**2:
        raise BalagError("Processed dispatch exceeds separate16GiBsource/packet input budgets.")
    return result


def prepare(directory, output, *, expected_session_id, handle_id, source_commit, source_jobs=(),
            max_steps=416, qualification=None):
    from .processed_source_transport import export_job
    from .job_transport import _publish_new
    import tempfile
    import re

    if (not session._hash(handle_id) or not isinstance(source_commit,str)
            or not re.fullmatch("[a-f0-9]{40}",source_commit)
            or type(max_steps) is not int or not 1<=max_steps<=416):
        raise BalagError("Processed dispatch requires exact handle/commit and1..416stage steps.")
    root=_directory(directory)
    output=Path(output).absolute()
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(root):
        raise BalagError("Processed dispatch requires a new directory outside its session.")
    with lease(root/"control.lock"):
        _,config,intent,state=session._read(root,expected_session_id)
        session.inspect(root,expected_id=expected_session_id,verify=True)
        session._inputs(root,intent,source_jobs)
        with tempfile.TemporaryDirectory(prefix=".processed-dispatch-",dir=output.parent) as folder:
            staged=Path(folder)/"input"
            staged.mkdir()
            names=CONTEXT|{"receiver/"+n for n in config["receiver_files"]}
            names|={"packets/"+key+".tar.gz" for key in state["packets"]}
            for name in names:
                target=staged/name
                target.parent.mkdir(parents=True,exist_ok=True)
                with target.open("xb") as sink:
                    jobs._hash_file(root/name,copy_to=sink,maximum=512*1024**2)
            inputs={}
            for row in intent["source_windows"]:
                job=row["job_id"]
                key="source-"+job
                if key in state["packets"]:
                    capsule=state["packets"][key]["capsule"]
                    inputs[job]={"job_id":job,"bytes":capsule["bytes"],"sha256":capsule["sha256"],
                                 "attachment":"packets/"+key+".tar.gz"}
                else:
                    (staged/"source-inputs").mkdir(exist_ok=True)
                    row=export_job(root/"sources"/job,staged/"source-inputs"/(job+".tar.gz"))
                    inputs[job]={"job_id":job,"bytes":row["bytes"],"sha256":row["sha256"],
                                 "attachment":"source-inputs/"+job+".tar.gz"}
            if sum(r["bytes"] for r in inputs.values())>16*1024**3:
                raise BalagError("Processed source attachments exceed16GiB.")
            value=seal({"contract":CONTRACT,"handle_id":handle_id,"session_id":expected_session_id,
                "intent_id":intent["id"],"source_commit":source_commit,"seed_progress_id":state["id"],
                "source_inputs":inputs,"max_steps":max_steps,"qualification":qualification,
                "files":_files(staged,config,state,inputs)})
            wire.save(staged,"dispatch.json",value)
            inspect(staged,expected_dispatch_id=value["id"])
            _publish_new(staged,output)
            print("PROCESSED_TRANSFER_PROFILE="+__import__("json").dumps({
                "unique_attachment_bytes":sum(r["bytes"] for r in value["files"].values()),
                "seed_packet_bytes":sum(r["capsule"]["bytes"] for r in state["packets"].values()),
                "completed_source_reference_bytes":sum(r["bytes"] for r in inputs.values() if r["attachment"].startswith("packets/")),
                "completed_source_references":sum(r["attachment"].startswith("packets/") for r in inputs.values())}),flush=True)
    return value


def inspect(directory, *, expected_dispatch_id):
    try:
        return _inspect(directory,expected_dispatch_id=expected_dispatch_id)
    except (OSError,KeyError,TypeError,ValueError,AttributeError,OverflowError) as error:
        raise BalagError("Invalid processed dispatch metadata or bounded file inventory.") from error


def _inspect(directory, *, expected_dispatch_id):
    root=_directory(directory)
    value=read_json(root/"dispatch.json",MAX_METADATA)
    jobs._unseal(value,"id")
    expected={"contract","handle_id","session_id","intent_id","source_commit","seed_progress_id",
              "source_inputs","max_steps","qualification","files","id"}
    if set(value)!=expected or value["contract"] not in (CONTRACT,LEGACY_CONTRACT) or value["id"]!=expected_dispatch_id:
        raise BalagError("Foreign processed dispatch metadata.")
    if type(value["max_steps"]) is not int or not 1<=value["max_steps"]<=416:
        raise BalagError("Invalid processed dispatch step bound.")
    config=read_json(root/"session.json",MAX_METADATA)
    state=read_json(root/"progress.json",MAX_METADATA)
    jobs._unseal(config,"id")
    jobs._unseal(state,"id")
    intent=read_json(root/"intent/intent.json",MAX_METADATA)
    for job,row in value["source_inputs"].items():
        if not session._hash(job) or not isinstance(row,dict):
            raise BalagError("Invalid processed source reference.")
        if value["contract"]==CONTRACT:
            expected=("packets/source-"+job+".tar.gz" if "source-"+job in state["packets"] else "source-inputs/"+job+".tar.gz")
            if set(row)!={"job_id","bytes","sha256","attachment"} or row["attachment"]!=expected:
                raise BalagError("Foreign processed source attachment reference.")
        elif "attachment" in row:
            raise BalagError("Legacy dispatch cannot introduce attachment references.")
    from .spatial_processed_field import receiver_inputs
    if (config["contract"]!=session.CONTRACT or config["id"]!=value["session_id"]
            or config["intent_id"]!=intent["id"] or intent["id"]!=value["intent_id"]
            or state["contract"]!=session.PROGRESS or state["session_id"]!=config["id"]
            or state["id"]!=value["seed_progress_id"]
            or receiver_inputs(root/"receiver")!=config["receiver_files"]
            or set(value["source_inputs"])!={r["job_id"] for r in intent["source_windows"]}
            or value["files"]!=_files(root,config,state,value["source_inputs"])):
        raise BalagError("Processed dispatch source/receiver/seed inventory differs.")
    from . import spatial_processed_sequence as sequence
    sequence.inspect(root/"intent",expected_id=intent["id"])
    for job,row in value["source_inputs"].items():
        if row["job_id"]!=job or {k:row[k] for k in ("bytes","sha256")}!=value["files"][row.get("attachment","source-inputs/"+job+".tar.gz")]:
            raise BalagError("Processed source attachment differs from its bound archive.")
    for key,row in state["packets"].items():
        if {k:row["capsule"][k] for k in ("bytes","sha256")}!=value["files"]["packets/"+key+".tar.gz"]:
            raise BalagError("Processed seed packet differs from its archive binding.")
    if (sum(r["bytes"] for r in value["source_inputs"].values())>16*1024**3
            or sum(r["capsule"]["bytes"] for r in state["packets"].values())>16*1024**3):
        raise BalagError("Processed dispatch exceeds its separate attachment bounds.")
    names=set(value["files"])|{"dispatch.json"}
    parents={p.as_posix() for n in names for p in Path(n).parents if p.as_posix()!="."}
    seen=set()
    for count,path in enumerate(root.rglob("*"),1):
        if count>1024:
            raise BalagError("Processed input inventory exceeds1024entries.")
        name=path.relative_to(root).as_posix()
        info=path.lstat()
        if stat.S_ISDIR(info.st_mode) and name in parents:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or name not in names:
            raise BalagError("Processed input contains unknown or linked files; upload refused.")
        seen.add(name)
    if seen!=names:
        raise BalagError("Processed input is missing declared files.")
    return value


def restore(directory, output, *, expected_dispatch_id, progress=None):
    from .processed_source_transport import import_job
    from .processed_source import plan
    from .progress import validate_event

    if progress is not None and not callable(progress):
        raise BalagError("Restore progress requires a callable observer.")

    def notify(phase, state, **counts):
        if progress is not None:
            progress(validate_event({"schema_version": 1, "phase": phase, "state": state, **counts}))

    notify("dispatch-verification", "started")
    value=inspect(directory,expected_dispatch_id=expected_dispatch_id)
    notify("dispatch-verification", "complete")
    inputs=_directory(directory)
    config=read_json(inputs/"session.json",MAX_METADATA)
    intent=read_json(inputs/"intent/intent.json",MAX_METADATA)
    seed=read_json(inputs/"progress.json",MAX_METADATA)
    session.create(inputs/"intent",inputs/"receiver",output,expected_intent_id=value["intent_id"],
                   receiver_profile=config["receiver_profile"])
    output=_directory(output)
    metrics={}
    specs=[spec for spec in session._specs(intent) if spec[0] in seed["packets"]]
    with session.adoption_batch(output,expected_id=value["session_id"],metrics=metrics) as adopt:
        for index,(key,_,_) in enumerate(specs,1):
            notify("seed-packet-adoption", "started", item=key, current=index-1, total=len(specs))
            row=seed["packets"][key]["capsule"]
            adopt(inputs/"packets"/(key+".tar.gz"),stage=key,
                          expected_artifact_id=row["artifact_id"],expected_sha256=row["sha256"])
            notify("seed-packet-adoption", "complete", item=key, current=index, total=len(specs))
        notify("seed-final-verification", "started")
    notify("seed-final-verification", "complete")
    print("PROCESSED_VALIDATION_PROFILE="+__import__("json").dumps({"phase":"seed-restore",**metrics}),flush=True)
    if read_json(output/"progress.json",MAX_METADATA)!=seed:
        raise BalagError("Restored processed prefix differs from its frozen dispatch.")
    for index,window in enumerate(intent["source_windows"],1):
        job=window["job_id"]
        notify("source-input-check", "started", current=index-1, total=len(intent["source_windows"]))
        target=output/"sources"/job
        if not target.exists():
            import_job(inputs/value["source_inputs"][job].get("attachment","source-inputs/"+job+".tar.gz"),target,
                expected_job_id=job,expected_sha256=value["source_inputs"][job]["sha256"])
        if plan(target,max_bytes=jobs.MAX_METADATA)!=window:
            raise BalagError("Restored worker source differs from the intended original window.")
        notify("source-input-check", "complete", current=index, total=len(intent["source_windows"]))
    return value


def adopter(directory, dispatch, *, interrupt_after=None, adopt_packet=None):
    """A returned packet never substitutes for the request-bound closed reader."""
    root,_,intent,_=session._read(directory,dispatch["session_id"])
    allowed={s[0] for s in session._specs(intent)}
    def adopt(header,packet):
        wire.validate(header,dispatch)
        if header["type"]=="evidence":
            return
        if header["stage"] not in allowed:
            raise BalagError("Returned packet is outside the intended stage list.")
        if interrupt_after==header["stage"]:
            raise RuntimeError("Controlled interruption after durable packet receipt before adoption")
        _,_,_,state=session._read(root,dispatch["session_id"])
        row=state["packets"].get(header["stage"])
        capsule={k:header[k] for k in ("kind","artifact_id","bytes","sha256")}
        if row is not None and row["capsule"]==capsule:
            spec=next(s for s in session._specs(intent) if s[0]==header["stage"])
            session._finish(root,read_json(root/"session.json",MAX_METADATA),intent,state["packets"],spec)
            return
        if adopt_packet is None:
            session.adopt(root,packet,expected_id=dispatch["session_id"],stage=header["stage"],
                expected_artifact_id=header["artifact_id"],expected_sha256=header["sha256"])
        else:
            adopt_packet(packet,stage=header["stage"],expected_artifact_id=header["artifact_id"],expected_sha256=header["sha256"])
    return adopt
