"""Ephemeral lease-scoped proofs; never serialize or trust them after restart."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import stat
import time

from .errors import BalagError

CURRENT=ContextVar("processed_validation",default=None)
MAX_WITNESSES=8192


def witness(path,stats=None):
    root=Path(path)
    pending=[(root,"")]
    rows=[]
    total=0
    while pending:
        current,name=pending.pop()
        info=current.lstat()
        content=None
        if stat.S_ISREG(info.st_mode):
            from . import jobs
            total+=info.st_size
            if total>514*1024**2 or info.st_nlink!=1:
                raise BalagError("Processed proof witness exceeds its component byte/link bound.")
            if info.st_size:
                content=jobs._hash_file(current,maximum=512*1024**2)["sha256"]
            else:
                from .bounded_io import read_regular
                content=hashlib.sha256(read_regular(current,1)).hexdigest()
            if stats is not None:
                stats["witness_bytes_hashed"]+=info.st_size
        elif not stat.S_ISDIR(info.st_mode):
            raise BalagError("Processed proof refuses symlinks and nonregular files.")
        rows.append((name,info.st_dev,info.st_ino,info.st_mode,info.st_nlink,info.st_size,
                     info.st_mtime_ns,info.st_ctime_ns,content))
        if len(rows)>MAX_WITNESSES:
            raise BalagError("Processed validation witness inventory exceeds its bound.")
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(current) as entries:
                pending.extend((current/e.name,name+"/"+e.name) for e in entries)
    return tuple(sorted(rows))


class Proofs:
    def __init__(self,reuse=True):
        self.reuse=reuse
        self.values={}
        self.pure_values={}
        self.started=time.monotonic()
        self.stats={"artifact_requests":0,"semantic_validations":0,"proof_hits":0,
                    "witness_invalidations":0,"witness_entries":0,"witness_bytes_hashed":0,"packet_hash_bytes":0,
                    "packet_copy_bytes":0,"packet_hash_reads":0,"file_proof_hits":0,
                    "pure_plan_requests":0,"pure_plan_hits":0}

    def pure(self, namespace, inputs, implementation, compute):
        """Memoize value-only planning, never file validation or a persisted receipt."""
        from .project import digest
        self.stats["pure_plan_requests"] += 1
        if not self.reuse:
            return compute()
        key = (namespace, digest(inputs), implementation)
        if key in self.pure_values:
            self.stats["pure_plan_hits"] += 1
            return deepcopy(self.pure_values[key])
        result = compute()
        if key[1] != digest(inputs):
            raise BalagError("Pure planning mutated its bound inputs.")
        if len(self.pure_values) >= 256:
            self.pure_values.pop(next(iter(self.pure_values)))
        self.pure_values[key] = deepcopy(result)
        return result

    def checked(self,key,path,validate,*,artifact=True):
        if artifact:
            self.stats["artifact_requests"]+=1
        if not self.reuse:
            if artifact:
                self.stats["semantic_validations"]+=1
            return validate()
        before=witness(path,self.stats)
        self.stats["witness_entries"]+=len(before)
        prior=self.values.get(key)
        if self.reuse and prior is not None and before==prior[0]:
            self.stats["proof_hits" if artifact else "file_proof_hits"]+=1
            return deepcopy(prior[1])
        if prior is not None and before!=prior[0]:
            self.stats["witness_invalidations"]+=1
        if artifact:
            self.stats["semantic_validations"]+=1
        result=validate()
        if before!=witness(path,self.stats):
            raise BalagError("Processed artifact changed during lease-scoped validation.")
        self.values[key]=(before,deepcopy(result))
        return result

    @contextmanager
    def fresh(self):
        old=self.reuse
        self.reuse=False
        try:
            yield
        finally:
            self.reuse=old

    def report(self):
        return {**self.stats,"elapsed_seconds":round(time.monotonic()-self.started,6),
                "scope":"Ephemeral file identity plus full SHA256 content witnesses under the session lease; fresh semantic final scan."}


@contextmanager
def scope(*,reuse=True):
    proof=Proofs(reuse)
    token=CURRENT.set(proof)
    try:
        yield proof
    finally:
        CURRENT.reset(token)


def packet_fact(path,*,maximum,copy_to=None):
    from . import jobs
    proof=CURRENT.get()
    def read():
        result=jobs._hash_file(path,maximum=maximum,copy_to=copy_to)
        if proof is not None:
            proof.stats["packet_hash_reads"]+=1
            proof.stats["packet_hash_bytes"]+=result["bytes"]
            if copy_to is not None:
                proof.stats["packet_copy_bytes"]+=result["bytes"]
        return result
    if proof is None or copy_to is not None:
        return read()
    return proof.checked(("packet",str(Path(path).absolute()),maximum),path,read,artifact=False)
