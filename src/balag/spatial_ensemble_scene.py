"""Scene8: complete ensembles with geometry bounded by requested field support.

The authored scene keeps one whole-project identity. A scene inspection validates
structure/ownership, not all global paths. Each field work plan must separately
validate every requested source-control point, including actual FIR support.
Legacy scene6/7 limits and whole-scene validation remain unchanged.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_processed_scene import schema as processed_schema, _ownership, CLOCK
from .spatial_projection_scene import emitter_count, emitters, emitter_at, mapping
from .spatial_trajectory import sample, control_frames
from .spatial_objects import paths
from .spatial_scene import MAX_DOCUMENT

MAX_EMITTERS = 48
MAX_SOURCES = 24
MAX_LOOKUPS = 65536


def schema():
    value = processed_schema()
    value["properties"]["schema_version"] = {"const":8}
    value["properties"]["sources"]["maxItems"] = MAX_SOURCES
    return value


def normalize(value):
    try:
        raw=json.dumps(value,allow_nan=False)
    except (ValueError,TypeError,OverflowError,RecursionError) as error:
        raise BalagError("Ensemble scene requires finite JSON.") from error
    if len(raw.encode())>MAX_DOCUMENT:
        raise BalagError("Ensemble scene exceeds128KiB.")
    from jsonschema import Draft202012Validator
    error=next(Draft202012Validator(schema()).iter_errors(value),None)
    if error:
        raise BalagError("Ensemble scene: "+error.message[:300])
    if any(type(value[k]) is not int for k in ("schema_version","sample_rate","control_quantum_frames")):
        raise BalagError("Ensemble version/rate/quantum require integers.")
    if value["duration_seconds"]*len(value["poses"])>600:
        raise BalagError("Ensemble pose expansion exceeds600seconds.")
    if emitter_count(value)>MAX_EMITTERS:
        raise BalagError("Ensemble scene exceeds48declared physical emitters.")
    final=round(value["duration_seconds"]*48000)-1
    for field in ("sources","poses"):
        if len({r["id"] for r in value[field]})!=len(value[field]):
            raise BalagError("Ensemble source/pose IDs must be unique.")
        for item in value[field]:
            keys=item.get("trajectory")
            if keys is None:
                continue
            times=[k["frame"] for k in keys]
            if (any(type(t) is not int for t in times) or times[0]!=0 or times[-1]!=final
                    or any(a>=b for a,b in zip(times,times[1:]))
                    or any(v!=item[k] for k,v in keys[0].items() if k!="frame")):
                raise BalagError("Ensemble paths must span the original project from their identical static first key.")
    if len({s["signal"]["source_id"] for s in value["sources"]})!=1:
        raise BalagError("Ensemble outputs must bind one immutable original source.")
    _ownership(value)
    return deepcopy(value)


def geometry_work(scene, profile, frames):
    """Validate only the explicit original control support, with a fixed budget."""
    count=emitter_count(scene)
    if (not isinstance(frames,list) or not frames or any(type(f) is not int for f in frames)
            or frames!=sorted(set(frames)) or len(frames)*count>MAX_LOOKUPS):
        raise BalagError("Ensemble requested support exceeds65,536source/receiver geometry samples.")
    controls=set(control_frames(scene))
    if not set(frames)<=controls:
        raise BalagError("Ensemble geometry must use the original global control grid.")
    selected=[p for p in scene["poses"] if p["id"]==profile["pose_id"]]
    if len(selected)!=1:
        raise BalagError("Ensemble work requires one uniquely selected authored pose.")
    trace=hashlib.sha256()
    actual=0
    for frame in frames:
        pose=sample(selected[0],frame)
        for source in scene["sources"]:
            for emitter in emitters(source):
                row={"frame":frame,"emitter_id":emitter["id"],"pose_id":pose["id"],
                     "path":paths(emitter_at(emitter,frame),pose)}
                trace.update((json.dumps(row,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode())
                actual+=1
    return {"contract":"ensemble-requested-support-geometry-v1","scene_id":digest(scene),
        "pose_id":profile["pose_id"],"control_span_original_frames":[frames[0],frames[-1]],
        "control_count":len(frames),"declared_physical_emitters":count,
        "maximum_declared_emitters":MAX_EMITTERS,"conservative_geometry_samples":len(frames)*count,
        "actual_propagation_samples":actual,"maximum_geometry_samples":MAX_LOOKUPS,
        "geometry_sha256":trace.hexdigest(),
        "scope":"Requested control samples and actual FIR support only; no unrequested/continuous geometry or audio acceptance."}


def inspect(scene, *, detail="summary", max_bytes=12000):
    if type(max_bytes) is not int or not 1024<=max_bytes<=131072 or detail not in ("summary","full"):
        raise BalagError("Ensemble inspection requires bounded summary/full output.")
    value=normalize(read_json(scene,MAX_DOCUMENT) if isinstance(scene,(str,Path)) else scene)
    result={"contract":"spatial-ensemble-scene-inspection-v1","scene_id":digest(value),"scene":value,
        "clock":CLOCK,"project_frames":round(value["duration_seconds"]*48000),
        "logical_sources":len(value["sources"]),"declared_physical_emitters":emitter_count(value),
        "maximum_declared_emitters":MAX_EMITTERS,"geometry_validation":"structure_and_ownership_only",
        "scope":"A field request must separately validate all selected-pose control/FIR support. No whole-scene path or audio admission."}
    if detail=="full":
        result["emitter_mappings"]={s["id"]:mapping(s) for s in value["sources"]}
    if len(json.dumps(result,allow_nan=False).encode())>max_bytes:
        raise BalagError("Ensemble inspection exceeds max-bytes.")
    return result
