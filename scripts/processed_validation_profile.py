"""Read-only/checkpoint profiling helpers; actual SHA functions still compute all digests."""
from contextlib import contextmanager
import hashlib
import shutil
import tarfile
import time
from unittest.mock import patch


@contextmanager
def measure():
    stats={"sha256_bytes":0,"sha256_objects":0,"helper_copy_bytes":0}
    started=time.monotonic()
    from balag import jobs
    sha,new=hashlib.sha256,hashlib.new
    hash_file=jobs._hash_file
    class Hash:
        def __init__(self,inner):
            self.inner=inner
        def update(self,data):
            stats["sha256_bytes"]+=memoryview(data).nbytes
            return self.inner.update(data)
        def copy(self):
            return Hash(self.inner.copy())
        def __getattr__(self,name):
            return getattr(self.inner,name)
    def counted_sha(data=b"",**kwargs):
        stats["sha256_objects"]+=1
        stats["sha256_bytes"]+=memoryview(data).nbytes
        return Hash(sha(data,**kwargs))
    def counted_new(name,data=b"",**kwargs):
        result=new(name,data,**kwargs)
        if name.lower().replace('-','')!='sha256':
            return result
        stats["sha256_objects"]+=1
        stats["sha256_bytes"]+=memoryview(data).nbytes
        return Hash(result)
    class Reader:
        def __init__(self,source):
            self.source=source
        def read(self,*args):
            value=self.source.read(*args)
            stats["helper_copy_bytes"]+=len(value)
            return value
        def __getattr__(self,name):
            return getattr(self.source,name)
    class Writer:
        def __init__(self,destination):
            self.destination=destination
        def write(self,data):
            count=self.destination.write(data)
            stats["helper_copy_bytes"]+=len(data) if count is None else count
            return count
        def __getattr__(self,name):
            return getattr(self.destination,name)
    def counted_hash_file(path,*,copy_to=None,maximum=jobs.MAX_FILE):
        return hash_file(path,copy_to=Writer(copy_to) if copy_to is not None else None,maximum=maximum)
    copy,tarcopy=shutil.copyfileobj,tarfile.copyfileobj
    def counted_copy(source,*args,**kwargs):
        return copy(Reader(source),*args,**kwargs)
    def counted_tarcopy(source,*args,**kwargs):
        return tarcopy(Reader(source),*args,**kwargs)
    try:
        with patch.object(hashlib,"sha256",counted_sha),patch.object(hashlib,"new",counted_new), \
                patch.object(shutil,"copyfileobj",counted_copy),patch.object(tarfile,"copyfileobj",counted_tarcopy),                 patch.object(jobs,"_hash_file",counted_hash_file):
            yield stats
    finally:
        stats["elapsed_seconds"]=round(time.monotonic()-started,6)
        stats["scope"]="SHA256 input bytes and jobs/shutil/tarfile copy helper bytes; real hashing/copying unchanged."
