"""Invocation-local buffering adapter for the pinned Modal1.6.4 file transport.

Only upload concurrency/read-buffer sizes change. Existing SDK hashes, retries,
ETag checks, file mutation checks and remote closed packet readers remain active.
"""
import asyncio
import importlib
import json
import weakref

CHUNK_BYTES=256*1024
MULTIPART_BYTES=16*1024**2


def configure():
    import modal
    if modal.__version__!='1.6.4':
        raise RuntimeError('Honey upload adapter requires the inspected Modal1.6.4 implementation')
    mount=importlib.import_module('modal.mount')
    blobs=importlib.import_module('modal._utils.blob_utils')
    payloads=importlib.import_module('modal._utils.bytes_io_segment_payload')
    if getattr(mount.blob_upload_file,'_honey_bounded',False):
        return
    upload=mount.blob_upload_file
    payload=payloads.BytesIOSegmentPayload
    locks=weakref.WeakKeyDictionary()
    async def bounded_upload(*args,**kwargs):
        loop=asyncio.get_running_loop()
        if loop not in locks:
            locks[loop]=asyncio.Semaphore(1)
        async with locks[loop]:
            if kwargs.get('byte_budget') is None:
                kwargs['byte_budget']=blobs._ByteBudget(MULTIPART_BYTES)
            return await upload(*args,**kwargs)
    bounded_upload._honey_bounded=True
    class BoundedPayload(payload):
        def __init__(self,bytes_io,segment_start,segment_length,chunk_size=CHUNK_BYTES,progress_report_cb=None):
            super().__init__(bytes_io,segment_start,segment_length,
                chunk_size=min(chunk_size,CHUNK_BYTES),progress_report_cb=progress_report_cb)
    mount.blob_upload_file=bounded_upload
    payloads.BytesIOSegmentPayload=BoundedPayload
    blobs.DEFAULT_SEGMENT_CHUNK_SIZE=CHUNK_BYTES
    print('HONEY_UPLOAD_BOUNDS='+json.dumps({'modal_version':modal.__version__,'concurrent_blobs':1,
        'payload_read_bytes':CHUNK_BYTES,'multipart_inflight_budget_bytes':MULTIPART_BYTES,
        'scope':'Buffering only; original SDK hash, ETag, mutation and retry checks retained.'}),flush=True)
