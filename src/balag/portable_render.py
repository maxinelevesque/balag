"""Lossless bounded renderer diagnostics outside the compact job record.

Small v1 manifests retain their exact representation. Explicit v2 manifests
reference a closed, hash-bound details artifact; callers must resolve it before
using diagnostics. This module performs no rendering or numerical imports.
"""
import json
from pathlib import Path

from . import jobs
from .bounded_io import read_json
from .errors import BalagError

DETAILS = "renderer-details.json"
MAX_DETAILS = 16*1024**2
DIAGNOSTICS = ("waveform_assets", "expressive_controls", "waveform_instruments",
               "operator_instruments", "resonant_instruments", "performance",
               "modulations", "voice_processing", "continuous_parameters", "track_effects")


def _encoded(value):
    return (json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()


def write(output, source_id, metadata, files):
    output = Path(output)
    payload = {"contract":"audition-render-v1", "source_id":source_id,
               "renderer":metadata, "exported_files":sorted(files)}
    if len(_encoded(payload)) <= jobs.MAX_METADATA:
        (output/'render.json').write_bytes(jobs._json(payload))
        return {**files,'render.json':output/'render.json'}
    body = _encoded({"contract":"audition-renderer-details-v1", "source_id":source_id,
                     "renderer":metadata})
    if len(body) > MAX_DETAILS:
        raise BalagError("Renderer diagnostics exceed their explicit16MiBartifact bound.")
    if DETAILS in files:
        raise BalagError("Reserved renderer details artifact already exists.")
    import hashlib
    detail = {"file":DETAILS,"bytes":len(body),"sha256":hashlib.sha256(body).hexdigest()}
    compact, omitted = dict(metadata), []
    payload.update(contract="audition-render-v2",renderer=compact,
                   exported_files=sorted([*files,DETAILS]),details=detail,omitted_fields=omitted)
    for key in DIAGNOSTICS:
        if key in compact:
            compact.pop(key)
            omitted.append(key)
        if len(_encoded(payload)) <= jobs.MAX_METADATA:
            (output/DETAILS).write_bytes(body)
            (output/'render.json').write_bytes(jobs._json(payload))
            return {**files,DETAILS:output/DETAILS,'render.json':output/'render.json'}
    raise BalagError("Essential renderer metadata exceeds the unchanged256KiBjob bound.")


def resolve(root, portable, files):
    if portable.get('contract') != 'audition-render-v2':
        return portable
    if set(portable) != {'contract','source_id','renderer','exported_files','details','omitted_fields'}:
        raise BalagError("Invalid compact renderer details reference.")
    ref, omitted = portable['details'], portable['omitted_fields']
    if (not isinstance(ref,dict) or set(ref) != {'file','bytes','sha256'} or ref['file'] != DETAILS
            or type(ref['bytes']) is not int or not 0 < ref['bytes'] <= MAX_DETAILS
            or not isinstance(omitted,list) or not omitted
            or any(not isinstance(k,str) or k not in DIAGNOSTICS for k in omitted)
            or len(set(omitted)) != len(omitted)
            or not isinstance(portable['exported_files'],list)
            or DETAILS not in portable['exported_files']):
        raise BalagError("Invalid renderer diagnostics inventory or bounds.")
    expected = {k:ref[k] for k in ('bytes','sha256')}
    if files.get(DETAILS) != expected or jobs._hash_file(Path(root)/DETAILS,maximum=MAX_DETAILS) != expected:
        raise BalagError("Renderer details differ from the closed published artifact.")
    value = read_json(Path(root)/DETAILS,MAX_DETAILS)
    if (set(value) != {'contract','source_id','renderer'} or value['contract'] != 'audition-renderer-details-v1'
            or value['source_id'] != portable['source_id'] or not isinstance(value['renderer'],dict)
            or any(k not in value['renderer'] for k in omitted)
            or {k:v for k,v in value['renderer'].items() if k not in omitted} != portable['renderer']):
        raise BalagError("Compact renderer and full diagnostics disagree.")
    return {'contract':'audition-render-v1','source_id':value['source_id'],
            'renderer':value['renderer'],'exported_files':portable['exported_files']}
