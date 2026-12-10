"""Pure promoted owned-IR discovery/header/content binding and portable lineage."""

from pathlib import Path
import re

from . import assets
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .studio_ir23 import MAX_IRS, MAX_CONVERTED_BYTES, canonical, geometry


def effects(project):
    return (
        [e for t in project.tracks for e in t.get("effects", [])]
        + [e for b in project.config.get("buses", []) for e in b.get("effects", [])]
        + list(project.config.get("master_effects", []))
    )


def ir_ids(project):
    rows = [e for e in effects(project) if e.get("op") == "convolve_ir"]
    if not rows:
        return set()
    if len(rows) > 32:
        raise BalagError("At most32convolution instances keep processing/receipts bounded.")
    from .source23 import enabled

    if project.config["schema_version"] < 23 or not enabled():
        raise BalagError("Owned IR effects require supported source23.")
    ids = {
        canonical({k: v for k, v in e.items() if k != "automation"}, project.config["sample_rate"])[
            "ir_id"
        ]
        for e in rows
    }
    if len(ids) > MAX_IRS:
        raise BalagError("At most16distinct owned IR IDs are allowed per project.")
    return ids


def bind(project, effect, *, root=None):
    """Return a public descriptor and separate private path, without DSP imports."""
    from .jobs import MAX_METADATA, _hash_file
    from .job_assets import POLICY
    from .authoring import _directory
    from .sampler16 import wave_geometry

    from .source23 import enabled

    if project.config["schema_version"] < 23 or not enabled():
        raise BalagError("Owned IR binding requires supported source23.")
    p = canonical(
        {k: v for k, v in effect.items() if k != "automation"}, project.config["sample_rate"]
    )
    root = Path(project.root if root is None else root)
    read_json(root / ".balag-cache/manifest.json", MAX_METADATA)
    record = assets.load_asset(root, p["ir_id"])
    if record["kind"] != "sample":
        raise BalagError(
            "An IR must be a promoted owned sample; candidates/references are excluded."
        )
    path = root / record["path"]
    _directory(path.parent)
    actual = _hash_file(path)
    if actual["sha256"] != record["sha256"] or actual["bytes"] != record["size_bytes"]:
        raise BalagError("IR immutable content/size differs from the promoted asset record.")
    source = wave_geometry(path)
    processing = geometry(p, project.config["sample_rate"], source)
    provenance = record["provenance"]
    if not isinstance(provenance, dict) or not isinstance(record["processing_chain"], list):
        raise BalagError("Owned IR provenance/processing metadata has an unknown shape.")
    lineage = {
        "kind": POLICY,
        "original_record_sha256": digest(record),
        "provenance_sha256": digest(provenance),
        "processing_chain_sha256": digest(record["processing_chain"]),
    }
    if provenance.get("kind") == POLICY:
        if (
            set(provenance) != set(lineage)
            or record["processing_chain"] != []
            or any(
                not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v)
                for k, v in provenance.items()
                if k != "kind"
            )
        ):
            raise BalagError("Portable owned IR lineage has an unknown shape.")
        lineage = dict(provenance)
    return {
        "contract": "owned-ir-material-v1",
        "asset_id": p["ir_id"],
        "sha256": actual["sha256"],
        "bytes": actual["bytes"],
        "source_geometry": source,
        "processing": processing,
        "lineage": lineage,
    }, path


def project_bindings(project, *, root=None):
    ids = ir_ids(project)
    if not ids:
        return {}
    result = {}
    converted = {}
    for e in effects(project):
        if e.get("op") != "convolve_ir":
            continue
        descriptor, _ = bind(project, e, root=root)
        # Different declared rate policies/gain controls can share one owned IR.
        # Count each material conversion once, while retaining per-effect descriptors.
        conversion = descriptor["processing"]
        key = (descriptor["sha256"], conversion["up"], conversion["down"], conversion["fir_taps"])
        converted[key] = descriptor["processing"]["converted_stereo_double_bytes"]
        result.setdefault(descriptor["asset_id"], []).append(descriptor)
    if sum(converted.values()) > MAX_CONVERTED_BYTES:
        raise BalagError("Converted owned IR pool exceeds64MiB stereo-double material.")
    return result


def validate_descriptor(value, effect, rate):
    """Validate the closed, portable metadata boundary without opening an asset."""
    from copy import deepcopy
    from .job_assets import POLICY

    if not isinstance(value, dict) or set(value) != {
        "contract",
        "asset_id",
        "sha256",
        "bytes",
        "source_geometry",
        "processing",
        "lineage",
    }:
        raise BalagError("Resolved IR material descriptor has an unknown shape.")
    p = canonical(effect, rate)
    if (
        value["contract"] != "owned-ir-material-v1"
        or value["asset_id"] != p["ir_id"]
        or not isinstance(value["sha256"], str)
        or not re.fullmatch("[a-f0-9]{64}", value["sha256"])
        or type(value["bytes"]) is not int
        or not 44 <= value["bytes"] <= 32 * 1024**2
    ):
        raise BalagError("Resolved IR identity/content geometry is invalid.")
    if value["processing"] != geometry(p, rate, value["source_geometry"]):
        raise BalagError("Resolved IR conversion/rate/latency geometry differs from its source.")
    lineage = value["lineage"]
    if (
        not isinstance(lineage, dict)
        or set(lineage)
        != {"kind", "original_record_sha256", "provenance_sha256", "processing_chain_sha256"}
        or lineage["kind"] != POLICY
        or any(
            not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v)
            for k, v in lineage.items()
            if k != "kind"
        )
    ):
        raise BalagError("Resolved IR portable lineage is invalid.")
    return deepcopy(value)


def verify_path(path, descriptor):
    """Recheck actual bounded regular IR bytes/header before DSP imports."""
    from .jobs import _hash_file
    from .sampler16 import wave_geometry
    from .authoring import _directory

    path = Path(path)
    _directory(path.parent)
    actual = _hash_file(path)
    if (actual["sha256"], actual["bytes"]) != (descriptor["sha256"], descriptor["bytes"]):
        raise BalagError("Supplied IR bytes differ from the bound owned material.")
    if wave_geometry(path) != descriptor["source_geometry"]:
        raise BalagError("Supplied IR header differs from its bound source geometry.")
    return path


def read_bound(path, descriptor):
    """Capture stable bytes for the decoder, with no asset path in the packet."""
    import hashlib
    from .bounded_io import read_regular

    path = verify_path(path, descriptor)
    raw = read_regular(path, 32 * 1024**2)
    if len(raw) != descriptor["bytes"] or hashlib.sha256(raw).hexdigest() != descriptor["sha256"]:
        raise BalagError("IR changed between bound inspection and stable decoding snapshot.")
    return raw
