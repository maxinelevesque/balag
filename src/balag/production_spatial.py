"""Pure explicit spatial inheritance/protection for ordinary production revisions."""

from copy import deepcopy

from .errors import BalagError
from .project import digest


def protection_schema():
    ids = {"type": "array", "maxItems": 32, "uniqueItems": True,
           "items": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,47}$"}}
    return {"type": "object", "additionalProperties": False,
            "properties": {"sources": ids, "poses": ids, "room": {"type": "boolean"},
                           "receiver": {"type": "boolean"}},
            "anyOf": [{"required": [key], "properties": {key: {"minItems": 1}}} for key in ("sources", "poses")]
                     + [{"required": [key], "properties": {key: {"const": True}}} for key in ("room", "receiver")]}


def select(root, request, project, *, spatial_scene=None, drop_spatial=False, hrtf_dataset=None):
    if type(drop_spatial) is not bool:
        raise BalagError("Spatial removal must be an explicit boolean.")
    parent = request.get("spatial")
    if drop_spatial:
        if spatial_scene is not None or hrtf_dataset is not None or parent is None:
            raise BalagError("Drop-spatial requires a spatial parent and no replacement scene/filter.")
        return None, None, "removed"
    if spatial_scene is not None:
        mode = "replaced" if parent else "attached"
    elif parent is not None:
        spatial_scene = deepcopy(parent["scene"])
        for source in spatial_scene["sources"]:
            source["signal"]["source_id"] = project.identity
        mode = "inherited"
    else:
        if hrtf_dataset is not None:
            raise BalagError("A rendering-filter replacement requires a spatial scene.")
        return None, None, None
    if hrtf_dataset is None and parent is not None:
        from .job_spatial import input_names
        hrtf_dataset = root / input_names()[0]
    return spatial_scene, hrtf_dataset, mode


def _object(scene, kind, name):
    row = next((value for value in scene[kind] if value["id"] == name), None)
    if row is None:
        raise BalagError("Protected spatial " + kind + " entry is missing: " + name)
    row = deepcopy(row)
    if kind == "sources":
        # Only the immutable song binding follows a changed source. Preserve the
        # track partition, channel policy and every authored geometry field.
        row["signal"].pop("source_id")
    return row


def describe(parent, candidate, mode, declaration):
    old, new = (value["scene"] if value else None for value in (parent, candidate))
    protection, clauses = declaration.get("protect_spatial"), []
    if protection is not None:
        if old is None or new is None:
            raise BalagError("Spatial protection requires both a parent and candidate receiver scene.")
        for kind in ("sources", "poses"):
            for name in protection.get(kind, []):
                left, right = _object(old, kind, name), _object(new, kind, name)
                if left != right:
                    raise BalagError("Protected spatial " + kind + " changed: " + name)
                clauses.append({"kind": kind, "id": name, "digest": digest(left)})
        for kind in ("room", "receiver"):
            if protection.get(kind):
                if old[kind] != new[kind]:
                    raise BalagError("Protected spatial " + kind + " changed.")
                clauses.append({"kind": kind, "digest": digest(old[kind])})
    if parent is None and candidate is None:
        return None
    return {"contract": "production-spatial-revision-v1", "mode": mode,
            "parent_spatial_id": parent["spatial_id"] if parent else None,
            "candidate_spatial_id": candidate["spatial_id"] if candidate else None,
            "parent_scene_id": parent["scene_id"] if parent else None,
            "candidate_scene_id": candidate["scene_id"] if candidate else None,
            "protection": clauses,
            "scope": "Exact selected scene source/pose/room/receiver preservation, excluding only immutable song IDs. No ear-audio or cache-reuse claim."}


def verify(record, candidate_request, declaration, *, parent_request=None):
    candidate = candidate_request.get("spatial")
    if record is None:
        if candidate is not None or declaration.get("protect_spatial") is not None:
            raise BalagError("Spatial revision is missing its scene/protection evidence.")
        if parent_request is not None and parent_request.get("spatial") is not None:
            raise BalagError("Spatial parent was dropped without a recorded revision policy.")
        return
    from .feedback import HASH
    required = {"contract", "mode", "parent_spatial_id", "candidate_spatial_id", "parent_scene_id",
                "candidate_scene_id", "protection", "scope"}
    if (not isinstance(record, dict) or set(record) != required
            or record["contract"] != "production-spatial-revision-v1"
            or record["mode"] not in ("inherited", "replaced", "removed", "attached")
            or any(value is not None and (not isinstance(value, str) or not HASH.fullmatch(value))
                   for name, value in record.items() if name.endswith("_id"))
            or record["candidate_spatial_id"] != (candidate["spatial_id"] if candidate else None)
            or record["candidate_scene_id"] != (candidate["scene_id"] if candidate else None)
            or (record["parent_spatial_id"] is None) != (record["parent_scene_id"] is None)
            or (record["mode"] == "removed") != (candidate is None)
            or (record["mode"] == "attached") != (record["parent_spatial_id"] is None)):
        raise BalagError("Spatial revision policy differs from its immutable candidate scene.")
    if candidate is None:
        expected = []
        if declaration.get("protect_spatial") is not None:
            raise BalagError("Spatial protection cannot remove the receiver scene.")
    else:
        expected = describe(candidate, candidate, "inherited", declaration)["protection"]
    if record["protection"] != expected:
        raise BalagError("Spatial protection evidence differs from the declaration/candidate scene.")
    if parent_request is not None:
        parent = parent_request.get("spatial")
        if record != describe(parent, candidate, record["mode"], declaration):
            raise BalagError("Spatial revision evidence differs from its current parent.")
        if record["mode"] == "inherited":
            expected_scene = deepcopy(parent["scene"])
            for source in expected_scene["sources"]:
                source["signal"]["source_id"] = candidate_request["source_id"]
            if candidate["scene"] != expected_scene:
                raise BalagError("Inherited spatial scene changed beyond the immutable song binding.")
