"""Bounded incremental files; received bytes persist before local adoption.

Only framing/hashes live here. The caller must authenticate the dispatch and
adopt music packets through their existing closed-family readers.
"""
import hashlib
import json
import os
import re
import stat

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .render_journal import _atomic_json
from .spatial_review_policy import IMMERSIVE_REVIEW_INTENTS, HONEY_IMMERSIVE_EVIDENCE_BYTES

BLOCK = 1024**2
MAX_FILES = 417
MAX_HEADER = 4096
MAX_RESULT = 1024**2
CONTRACT = "processed-session-wire-file-v1"


def save(root, name, value, maximum=MAX_RESULT):
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        _atomic_json(fd,name,value,maximum)
    finally:
        os.close(fd)


def header(dispatch, stage, capsule, *, evidence=False):
    value={"contract":CONTRACT,"type":"evidence" if evidence else "packet",
        "dispatch_id":dispatch["id"],"session_id":dispatch["session_id"],
        "source_commit":dispatch["source_commit"],"stage":stage,**capsule}
    return {**value,"id":digest(value)}


def validate(value, dispatch):
    try:
        if len(json.dumps(value,allow_nan=False).encode())>MAX_HEADER:
            raise ValueError("header bound")
    except (TypeError,ValueError,OverflowError,RecursionError) as error:
        raise BalagError("Incremental headers require bounded finite JSON.") from error
    keys={"contract","type","dispatch_id","session_id","source_commit","stage","kind","artifact_id","bytes","sha256","id"}
    if (not isinstance(value,dict) or set(value)!=keys or value["contract"]!=CONTRACT
            or value["id"]!=digest({k:v for k,v in value.items() if k!="id"})
            or any(value[k]!=dispatch[v] for k,v in (("dispatch_id","id"),("session_id","session_id"),("source_commit","source_commit")))
            or not all(isinstance(value[k],str) and re.fullmatch("[a-f0-9]{64}",value[k]) for k in ("artifact_id","sha256"))
            or type(value["bytes"]) is not int or not 0<value["bytes"]<=512*1024**2
            or len(json.dumps(value,allow_nan=False).encode())>MAX_HEADER):
        raise BalagError("Invalid incremental file header or foreign dispatch.")
    if value["type"]=="evidence":
        limit = HONEY_IMMERSIVE_EVIDENCE_BYTES if (value["stage"] == "honey-immersive-review"
            and dispatch.get("intent_id") in IMMERSIVE_REVIEW_INTENTS) else 8*1024**2 if value["stage"] == "installed-wheel" else (
            32*1024**2 if value["stage"] == "honey-review" and dispatch.get("intent_id") in
            ("4ca4fccaa84776adb369367b1707324f8f6e300a759627904dbe2f7197e8bd01", "6207a3d42086fa53b23f151d48abf93a5773575060f4280e81c9faac341369cb", "31f4f3fb3d68441e775fce9c2ca9587e3013591aef221023a92c3c9ae65c4350") else 0)
        if value["kind"]!="evidence" or value["bytes"]>limit:
            raise BalagError("Unknown bounded worker evidence role.")
    elif value["type"]!="packet" or not isinstance(value["stage"],str) or not re.fullmatch(r"(?:source-[a-f0-9]{64}|(?:field|master|receiver)-(?:0|[1-9][0-9]{0,2}))",value["stage"]):
        raise BalagError("Unknown processed packet stage.")
    elif value["kind"]!=value["stage"].split("-",1)[0]:
        raise BalagError("Incremental packet kind differs from its stage.")
    if value["type"]=="packet":
        maximum={"source":512*1024**2,"field":128*1024**2,
                 "master":32*1024**2+128*1024,"receiver":128*1024**2+128*1024}[value["kind"]]
        if value["bytes"]>maximum or (value["kind"]!="source" and int(value["stage"].split("-")[1])>=128):
            raise BalagError("Incremental packet exceeds its unchanged component bound.")
    return value


def stream(path, value, dispatch):
    validate(value,dispatch)
    fd=os.open(path,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as source:
        before=os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size!=value["bytes"]:
            raise BalagError("Incremental output must be one bounded unlinked regular file.")
        yield value
        hashed=hashlib.sha256()
        size=0
        while block:=source.read(BLOCK):
            size+=len(block)
            if size>value["bytes"]:
                raise BalagError("Incremental output grew during transfer.")
            hashed.update(block)
            yield block
        after=os.fstat(source.fileno())
        if (size!=value["bytes"] or hashed.hexdigest()!=value["sha256"]
                or any(getattr(before,k)!=getattr(after,k) for k in ("st_dev","st_ino","st_size","st_mtime_ns","st_ctime_ns"))):
            raise BalagError("Incremental output changed during transfer.")
    yield {"type":"file-end","id":value["id"]}


def _binding(root, dispatch):
    from .authoring import _directory
    root=_directory(root)
    expected={"contract":"processed-session-wire-receive-v1","dispatch_id":dispatch["id"],
              "session_id":dispatch["session_id"],"source_commit":dispatch["source_commit"]}
    path=root/"binding.json"
    if path.exists() or path.is_symlink():
        if read_json(path,MAX_HEADER)!=expected:
            raise BalagError("Incoming stream belongs to another dispatch.")
    else:
        save(root,"binding.json",expected)
    return root


def _payload(folder, value, retained_packet):
    packet=folder/"payload.bin"
    reference=folder/"payload-reference.json"
    if (retained_packet is not None and not packet.exists() and not packet.is_symlink()
            and not reference.exists() and not reference.is_symlink() and (folder/"adopted.json").exists()):
        raise BalagError("Canonical payload reference is missing; preserve the closed session.")
    if reference.exists() or reference.is_symlink():
        expected={"contract":"processed-canonical-packet-reference-v1","file_id":value["id"]}
        receipt={"contract":"processed-session-wire-adopted-v1","file_id":value["id"]}
        if (value["type"]!="packet" or retained_packet is None
                or read_json(reference,MAX_HEADER)!=expected
                or read_json(folder/"adopted.json",MAX_HEADER)!=receipt):
            raise BalagError("Invalid or unsupported canonical packet reference.")
        retained=retained_packet(value)
        if retained is None:
            raise BalagError("Canonical packet reference has no authenticated retained capsule.")
        from . import jobs
        if jobs._hash_file(retained,maximum=512*1024**2)!={k:value[k] for k in ("bytes","sha256")}:
            raise BalagError("Referenced canonical packet changed; preserve evidence.")
        if not packet.exists() and not packet.is_symlink():
            return retained
    return packet


def _compact(folder, value, retained_packet):
    if value["type"]!="packet" or retained_packet is None:
        return
    retained=retained_packet(value)
    if retained is None:
        raise BalagError("Cannot compact an unregistered packet.")
    from pathlib import Path
    if Path(retained).absolute()==(folder/"payload.bin").absolute():
        raise BalagError("Canonical packet must be independent of its transport copy.")
    from . import jobs
    if jobs._hash_file(retained,maximum=512*1024**2)!={k:value[k] for k in ("bytes","sha256")}:
        raise BalagError("Canonical packet differs; preserve the received payload.")
    save(folder,"payload-reference.json",{"contract":"processed-canonical-packet-reference-v1","file_id":value["id"]},MAX_HEADER)
    (folder/"payload.bin").unlink()


def recover(directory, dispatch, adopt, *, retained_packet=None, admit_packet=None):
    """Replay only complete received files. Partial files stay unclaimed."""
    root=_binding(directory,dispatch)
    folders=sorted(root.glob("file-[0-9][0-9][0-9][0-9]"))
    if len(folders)>MAX_FILES:
        raise BalagError("Incremental stream exceeds its bounded inventory.")
    total=0
    for index,folder in enumerate(folders):
        if folder.name!=f"file-{index:04d}" or folder.is_symlink() or not folder.is_dir():
            raise BalagError("Reordered incremental receive inventory.")
        value=validate(read_json(folder/"header.json",MAX_HEADER),dispatch)
        total+=value["bytes"]
        if total>16*1024**3+8*1024**2:
            raise BalagError("Incremental stream exceeds its separate16GiBpacket/evidence budget.")
        packet=_payload(folder,value,retained_packet)
        if not packet.exists() and not packet.is_symlink():
            continue
        from . import jobs
        if jobs._hash_file(packet,maximum=512*1024**2)!={k:value[k] for k in ("bytes","sha256")}:
            raise BalagError("Retained incremental payload changed; preserve it.")
        receipt={"contract":"processed-session-wire-adopted-v1","file_id":value["id"]}
        if (folder/"adopted.json").exists():
            if read_json(folder/"adopted.json",MAX_HEADER)!=receipt:
                raise BalagError("Incremental adoption receipt differs from its file.")
        if admit_packet is not None:
            admit_packet(value)
        adopt(value,packet)
        if not (folder/"adopted.json").exists():
            save(folder,"adopted.json",receipt)
    return len(folders)


def receive(iterator, directory, dispatch, adopt, *, retained_packet=None, admit_packet=None):
    root=_binding(directory,dispatch)
    if any(root.glob("file-*")):
        raise BalagError("Receive into a new attempt stream; recover existing complete files separately.")
    iterator=iter(iterator)
    seen=set()
    total=0
    for index in range(MAX_FILES+1):
        try:
            value=next(iterator)
        except StopIteration:
            raise BalagError("Incremental stream ended without its terminal receipt; prefix retained.") from None
        if isinstance(value,dict) and value.get("type")=="result":
            if (set(value)!={"type","dispatch_id","session_id","source_commit","outcome","worker"}
                    or any(value[k]!=dispatch[v] for k,v in (("dispatch_id","id"),("session_id","session_id"),("source_commit","source_commit")))
                    or value["outcome"] not in ("complete","bounded_partial","failed") or not isinstance(value["worker"],dict)
                    or len(json.dumps(value,allow_nan=False).encode())>MAX_RESULT):
                raise BalagError("Invalid terminal processed-worker receipt.")
            if next(iterator,None) is not None:
                raise BalagError("Unexpected frames after the terminal worker receipt.")
            save(root,"result.json",value)
            return value
        if index>=MAX_FILES:
            raise BalagError("Incremental stream exceeds417files.")
        value=validate(value,dispatch)
        total+=value["bytes"]
        if total>16*1024**3+8*1024**2:
            raise BalagError("Incremental stream exceeds its separate16GiBpacket/evidence budget.")
        if value["stage"] in seen:
            raise BalagError("Duplicate incremental file role.")
        seen.add(value["stage"])
        if admit_packet is not None:
            admit_packet(value)
        folder=root/f"file-{index:04d}"
        folder.mkdir()
        save(folder,"header.json",value,MAX_HEADER)
        hashed=hashlib.sha256()
        remaining=value["bytes"]
        temporary=folder/"payload.part"
        with temporary.open("xb") as sink:
            while remaining:
                block=next(iterator,None)
                if not isinstance(block,bytes) or not 0<len(block)<=min(BLOCK,remaining):
                    raise BalagError("Truncated or oversized incremental payload; partial bytes retained.")
                sink.write(block)
                hashed.update(block)
                remaining-=len(block)
            sink.flush()
            os.fsync(sink.fileno())
        if next(iterator,None)!={"type":"file-end","id":value["id"]} or hashed.hexdigest()!=value["sha256"]:
            raise BalagError("Incremental payload differs from its externally bound header; retained.")
        from .job_transport import _publish_new
        _publish_new(temporary,folder/"payload.bin")
        fd=os.open(folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        # The complete payload/header are durable before this fallible callback.
        adopt(value,folder/"payload.bin")
        save(folder,"adopted.json",{"contract":"processed-session-wire-adopted-v1","file_id":value["id"]},MAX_HEADER)
        _compact(folder,value,retained_packet)
