"""Pure receiver measurement catalog and explicit, source-bound numeric targets.

Consumes sealed render observations; this is not another PCM analyzer or a
perceptual scoring model. Artifact authenticity belongs to the caller/job audit.
"""

from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat

from .errors import BalagError
from .project import digest

CONTRACTS = {"spatial-binaural-render-v1", "spatial-motion-render-v1", "spatial-production-render-v1",
             "spatial-room-production-render-v1"}
_ID = re.compile(r"[a-z][a-z0-9-]{0,47}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")


def identity():
    return {"contract": "spatial-report-implementation-v1",
            "code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def schema(version=1):
    if type(version) is not int or version not in (1, 2):
        raise BalagError("Spatial targets require version1or explicit production version2.")
    interval = {"type": "object", "additionalProperties": False,
                "properties": {"minimum": {"type": "number"}, "maximum": {"type": "number"}},
                "minProperties": 1}
    value = {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
        "additionalProperties": False,
        "properties": {
            "schema_version": {"const": version},
            "scene_id": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "implementation_id": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "sample_rate": {"const": 48000},
            "file_frames": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 28800000 if version == 2 else 1440000},
                            "minItems": 2, "maxItems": 2},
            "poses": {"type": "object", "minProperties": 1, "maxProperties": 64,
                      "propertyNames": {"pattern": "^[a-z][a-z0-9-]{0,47}$"},
                      "additionalProperties": {"type": "object", "minProperties": 1, "maxProperties": 256,
                                               "propertyNames": {"pattern": "^[a-z0-9.-]{1,160}$"},
                                               "additionalProperties": interval}},
        },
        "required": ["schema_version", "scene_id", "implementation_id", "sample_rate", "file_frames", "poses"],
    }
    if version == 2:
        value["properties"]["observation_contract"] = {"const": "received-digital-ear-levels-v2"}
        value["required"].append("observation_contract")
    return value


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def measurements(receipt):
    try:
        content_id = digest({k: v for k, v in receipt.items() if k != "id"}) if isinstance(receipt, dict) else None
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise BalagError("Spatial observations require finite JSON.") from exc
    if (not isinstance(receipt, dict) or receipt.get("contract") not in CONTRACTS
            or not _HASH.fullmatch(str(receipt.get("id", "")))
            or receipt["id"] != content_id):
        raise BalagError("Spatial metrics require a sealed supported receiver observation.")
    if (receipt.get("sample_rate") != 48000 or not isinstance(receipt.get("observed"), dict)
            or not isinstance(receipt.get("sources"), dict) or not 1 <= len(receipt["sources"]) <= 16):
        raise BalagError("Spatial metrics require48k received ears and1..16source observations.")
    if (not _ID.fullmatch(str(receipt.get("pose_id", "")))
            or not _HASH.fullmatch(str(receipt.get("scene_id", "")))
            or not isinstance(receipt.get("implementation"), dict)
            or not _HASH.fullmatch(str(receipt["implementation"].get("id", "")))):
        raise BalagError("Spatial observation pose/scene/implementation binding is invalid.")
    result = {}

    def add(name, value, unit, reason=None):
        if value is not None and not _number(value):
            raise BalagError("Spatial metric is not a finite number: " + name)
        if value is None and not isinstance(reason, str):
            raise BalagError("Unavailable spatial metric must declare its reason: " + name)
        result[name] = {"value": value, "unit": unit, "valid": value is not None,
                        "unavailable_reason": reason if value is None else None}

    def collect(prefix, row):
        expected = "received-digital-ear-levels-v2" if receipt["contract"] == "spatial-production-render-v1" else "received-digital-ear-levels-v1"
        if not isinstance(row, dict) or row.get("contract") != expected:
            raise BalagError("Unsupported received ear measurement method.")
        for field, label in (("ear_rms", "rms"), ("ear_sample_peak", "sample-peak")):
            values = row.get(field)
            if not isinstance(values, list) or len(values) != 2 or any(not _number(v) or v < 0 for v in values):
                raise BalagError("Spatial ear levels require two finite nonnegative numbers.")
            for ear, value in zip(("left", "right"), values):
                add(prefix + "." + ear + "." + label, value, "linear-digital-amplitude")
        if not isinstance(row.get("bands"), list) or len(row["bands"]) != 4 or any(not isinstance(b, dict) for b in row["bands"]):
            raise BalagError("Spatial band metrics require the declared four FFT bands.")
        for i, band in enumerate(row["bands"]):
            if band.get("hz") != [[0, 200], [200, 1000], [1000, 5000], [5000, 24000]][i]:
                raise BalagError("Spatial band edges differ from the48k FFT contract.")
            values = band.get("ear_rms")
            if not isinstance(values, list) or len(values) != 2 or any(not _number(v) or v < 0 for v in values):
                raise BalagError("Spatial band levels require two finite nonnegative values.")
            for ear, value in zip(("left", "right"), values):
                add(prefix + f".band-{i}." + ear + ".rms", value, "linear-digital-amplitude")
            valid = band.get("balance_valid")
            balance = band.get("rms_balance_db_left_minus_right")
            if type(valid) is not bool or valid != (balance is not None):
                raise BalagError("Spatial band balance value and validity differ.")
            add(prefix + f".band-{i}.balance-db", balance, "dB-left-minus-right",
                band.get("unavailable_reason"))

    collect("mix", receipt["observed"])
    for source, row in receipt["sources"].items():
        if not isinstance(source, str) or not _ID.fullmatch(source) or not isinstance(row, dict) or "observed" not in row:
            raise BalagError("Spatial metric source ID is invalid.")
        collect("source." + source, row["observed"])
        if "projection_input" in row:
            from .spatial_projection_stats import validate
            projection = row["projection_input"]
            if not isinstance(projection, dict):
                raise BalagError("Spatial projection input observation must be a closed object.")
            validate(projection, {"id": source, "signal": row.get("signal"), "projection": row.get("projection")},
                     projection.get("input_files", {}), receipt.get("full_frames"))
            prefix = "source." + source + ".projection."
            for ear, value in zip(("left", "right"), projection["input_energy"]):
                add(prefix + "input-" + ear + "-energy", value, "sum-squared-digital-amplitude")
            add(prefix + "input-cross-energy", projection["input_cross_energy"], "sum-channel-products")
            add(prefix + "input-correlation", projection["input_correlation"], "normalized-correlation",
                projection["correlation_unavailable_reason"])
            add(prefix + "coincident-half-sum-energy", projection["coincident_half_sum_energy"], "sum-squared-digital-amplitude")
            add(prefix + "coincident-energy-ratio", projection["coincident_energy_ratio"], "relative-mean-channel-energy",
                projection["coincident_ratio_unavailable_reason"])
            add(prefix + "coincident-loss-db", projection["coincident_loss_db"], "dB-relative-mean-channel-energy",
                projection["coincident_loss_unavailable_reason"])
            add(prefix + "uncoupled-leg-energy", sum(projection["emitted_leg_energy"]), "sum-squared-digital-amplitude")
    return result


def assess(receipts, targets):
    """Every requested target must exist and be valid; no missing-target pass."""
    from jsonschema import Draft202012Validator

    version = targets.get("schema_version") if isinstance(targets, dict) else None
    error = next(Draft202012Validator(schema(version)).iter_errors(targets), None)
    if error or type(targets.get("schema_version")) is not int:
        raise BalagError("Invalid spatial target document: " + (error.message[:300] if error else "integer version required"))
    if (type(targets["sample_rate"]) is not int or any(type(x) is not int for x in targets["file_frames"])
            or targets["file_frames"][0] >= targets["file_frames"][1]):
        raise BalagError("Spatial target rate/frame interval requires ordered integers.")
    if sum(len(rows) for rows in targets["poses"].values()) > 256:
        raise BalagError("Spatial assessment exceeds256targets; split the plan.")
    if not isinstance(receipts, list) or not 1 <= len(receipts) <= 64:
        raise BalagError("Spatial assessment requires1..64receiver observations.")
    by_pose, ids = {}, {}
    for receipt in receipts:
        catalog = measurements(receipt)
        expected_observation = targets.get("observation_contract", "received-digital-ear-levels-v1")
        if receipt["observed"]["contract"] != expected_observation:
            raise BalagError("Spatial targets and receiver observations use different spectral measurement methods.")
        pose = receipt["pose_id"]
        if not _ID.fullmatch(pose) or pose in by_pose:
            raise BalagError("Spatial assessment pose IDs must be valid and unique.")
        if receipt["scene_id"] != targets["scene_id"] or receipt["implementation"]["id"] != targets["implementation_id"]:
            raise BalagError("Spatial target scene/implementation differs from the observation.")
        if receipt.get("sample_rate") != targets["sample_rate"] or receipt.get("file_frames") != targets["file_frames"]:
            raise BalagError("Spatial target sample rate/frame interval differs from the observation.")
        by_pose[pose], ids[pose] = catalog, receipt["id"]
    rows = []
    for pose, metrics in targets["poses"].items():
        for metric, bounds in metrics.items():
            if any(not _number(x) for x in bounds.values()) or bounds.get("minimum", -math.inf) > bounds.get("maximum", math.inf):
                raise BalagError("Spatial target interval must be finite and ordered.")
            value = by_pose.get(pose, {}).get(metric)
            reason = "missing-pose" if pose not in by_pose else "missing-metric" if value is None else value["unavailable_reason"]
            ok = bool(value is not None and value["valid"] and
                      bounds.get("minimum", -math.inf) <= value["value"] <= bounds.get("maximum", math.inf))
            rows.append({"pose_id": pose, "metric": metric, "target": deepcopy(bounds),
                         "measurement": value, "pass": ok, "unavailable_reason": reason})
    result = {"contract": "spatial-target-assessment-v1", "scene_id": targets["scene_id"],
              "assessment_implementation": identity(),
              "sample_rate": targets["sample_rate"], "file_frames": targets["file_frames"],
              "implementation_id": targets["implementation_id"], "input_receipt_ids": ids,
              "targets_id": digest(targets), "rows": rows, "pass": all(r["pass"] for r in rows),
              "scope": "Targets against sealed reported digital receiver measurements. Caller verifies actual bound audio/artifacts; no PCM reanalysis, universal quality score or hearing judgment."}
    result["id"] = digest(result)
    return result


def load_observation(path):
    """Verify the adjacent canonical ear WAV's byte binding, without decoding it."""
    from .bounded_io import read_json

    path = Path(path)
    if not path.name.endswith(".receipt.json"):
        raise BalagError("Spatial observation input must be a.receipt.json file.")
    row = read_json(path, 512 * 1024)
    measurements(row)
    audio = path.with_name(path.name.removesuffix(".receipt.json") + ".wav")
    bounds = row.get("file_frames")
    production = row["contract"] == "spatial-production-render-v1"
    if (not isinstance(bounds, list) or len(bounds) != 2 or any(type(x) is not int for x in bounds)
            or not 0 <= bounds[0] < bounds[1] <= (28800000 if production else 1440000)):
        raise BalagError("Spatial observation frame interval is invalid.")
    from .render_journal import _wave_header

    try:
        descriptor = os.open(audio, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= (256 if production else 16) * 1024**2:
                raise BalagError("Spatial observation needs its bounded regular adjacent ear WAV.")
            _wave_header(stream.fileno(), before.st_size, "mix.wav", 48000, bounds[1] - bounds[0])
            if hashlib.file_digest(stream, "sha256").hexdigest() != row.get("file_sha256"):
                raise BalagError("Spatial observation audio bytes differ from its receipt.")
            fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            for after in (os.fstat(stream.fileno()), os.stat(audio, follow_symlinks=False)):
                if any(getattr(before, k) != getattr(after, k) for k in fields):
                    raise BalagError("Spatial observation audio changed during verification.")
    except (OSError, ValueError) as exc:
        raise BalagError("Cannot verify bounded spatial audio: " + str(exc)[:200]) from None
    return row


def cli_report(action, receipt_paths, *, targets=None, scope="mix", max_bytes=12000):
    from .bounded_io import read_json

    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError("Spatial report max-bytes must be1024..131072.")
    if not 1 <= len(receipt_paths) <= 64:
        raise BalagError("Spatial report requires1..64observations.")
    receipts = [load_observation(p) for p in receipt_paths]
    if action == "assess":
        result = assess(receipts, read_json(Path(targets), 128 * 1024))
    elif action == "metrics" and len(receipts) == 1 and scope in ("mix", "all"):
        row = receipts[0]
        catalog = measurements(row)
        if scope == "mix":
            catalog = {k: v for k, v in catalog.items() if k.startswith("mix.")}
        result = {"contract": "spatial-measurement-catalog-v1", "scene_id": row["scene_id"],
                  "observation_contract": row["observed"]["contract"], "band_method": row["observed"].get("band_method"),
                  "assessment_implementation": identity(),
                  "sample_rate": row["sample_rate"], "file_frames": row["file_frames"],
                  "pose_id": row["pose_id"], "receipt_id": row["id"], "metrics": catalog,
                  "scope": "Sealed reported digital levels with verified adjacent audio bytes; no PCM reanalysis or hearing inference."}
    else:
        raise BalagError("Unknown spatial report action/scope.")
    if len(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()) + 1 > max_bytes:
        raise BalagError("Spatial report exceeds max-bytes; request fewer targets/mix scope or a larger budget.")
    return result
