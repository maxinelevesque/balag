"""Explicit arrangement expression compiled to ordinary source; no DSP imports."""

import copy
from fractions import Fraction
import json
import os
from pathlib import Path
import shutil
import tempfile

from .authoring import _directory, _dump_toml, _plain, _write_files, read_source
from .bounded_io import read_json
from .errors import BalagError
from .motifs import rational
from .project import digest, load, number

MAX_PLAN = 256 * 1024
MAX_RECEIPT = 2 * 1024 * 1024
CONTRACT = "arrangement-expression-v1"


def schema():
    from .schemas import DRAFT, _object as obj, _number as n
    from .music_schema import ID, Q, TRACK

    scope = {
        "type": "string",
        "pattern": r"^(track:[a-z][a-z0-9_-]{0,47}|bus:[a-z][a-z0-9_-]{0,47}|master)$",
    }
    point = obj({"anchor": ID, "offset_q": Q, "value": n(0, 1)}, ("anchor", "value"))
    curve = {"type": "array", "minItems": 2, "maxItems": 64, "items": point}
    common = {
        "id": ID,
        "role": ID,
        "curve": ID,
        "intent": {"enum": ["prominence", "attack", "brightness", "density", "space"]},
    }
    unit = {
        "enum": [
            "db",
            "dbfs",
            "hz",
            "seconds",
            "dimensionless",
            "semitones",
            "radians",
            "cents",
            "volts",
        ]
    }
    bounds = {"type": "array", "minItems": 2, "maxItems": 2, "items": n(-96000, 96000)}
    choices = []
    for kind, extra in {
        "gain": {},
        "touch": {},
        "parameter": {"parameter": TRACK, "evaluation": {"enum": ["onset", "continuous"]}},
        "effect": {"effect": TRACK, "field": TRACK},
        "send": {"bus": TRACK},
    }.items():
        choices.append(
            obj(
                common | {"kind": {"const": kind}, "range": bounds, "unit": unit} | extra,
                tuple(common) + ("kind", "range", "unit") + tuple(extra),
            )
        )
    optional = {
        "type": "object",
        "minProperties": 1,
        "maxProperties": 32,
        "propertyNames": TRACK,
        "additionalProperties": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4096,
            "items": obj({"id": ID, "threshold": n(0, 1)}, ("id", "threshold")),
        },
    }
    choices.append(
        obj(
            common | {"kind": {"const": "density"}, "optional": optional},
            tuple(common) + ("kind", "optional"),
        )
    )
    return {
        "$schema": DRAFT,
        **obj(
            {
                "schema_version": {"const": 1, "type": "integer"},
                "id": ID,
                "anchors": {
                    "type": "object",
                    "minProperties": 2,
                    "maxProperties": 256,
                    "propertyNames": ID,
                    "additionalProperties": Q,
                },
                "curves": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 32,
                    "propertyNames": ID,
                    "additionalProperties": curve,
                },
                "roles": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": 32,
                    "propertyNames": ID,
                    "additionalProperties": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 32,
                        "uniqueItems": True,
                        "items": scope,
                    },
                },
                "protect_notes": {
                    "type": "array",
                    "maxItems": 32,
                    "uniqueItems": True,
                    "items": TRACK,
                },
                "mappings": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 128,
                    "items": {"oneOf": choices},
                },
            },
            ("schema_version", "id", "anchors", "curves", "roles", "mappings"),
        ),
    }


def read_plan(path):
    return read_json(path, MAX_PLAN)


def _at(curve, seconds):
    if seconds <= curve[0]["seconds"]:
        return curve[0]["value"]
    for a, b in zip(curve, curve[1:]):
        if seconds <= b["seconds"]:
            f = (seconds - a["seconds"]) / (b["seconds"] - a["seconds"])
            return a["value"] + (b["value"] - a["value"]) * f
    return curve[-1]["value"]


def build(plan, base):
    from jsonschema import Draft202012Validator
    from .automation8 import effect_bounds
    from .production14 import BOUNDS, AUTOMATABLE

    _plain(plan)
    if len(json.dumps(plan, allow_nan=False).encode()) > MAX_PLAN:
        raise BalagError("Expression plan exceeds 256 KiB.")
    error = next(Draft202012Validator(schema()).iter_errors(plan), None)
    if error:
        raise BalagError("Invalid expression plan: " + error.message[:250])
    original = load(base)
    if original.config["schema_version"] < 15:
        raise BalagError("Arrangement expression requires explicit source 15 or later.")
    data = read_source(base)
    tracks = {t["id"]: t for t in data["tracks"]}
    buses = {b["id"]: b for b in data["config"].get("buses", [])}
    scopes = (
        {"track:" + k: v for k, v in tracks.items()}
        | {"bus:" + k: v for k, v in buses.items()}
        | {"master": data["config"]}
    )
    protected = set(plan.get("protect_notes", []))
    if protected - tracks.keys():
        raise BalagError("Expression protection names an unknown track.")
    if any(s not in scopes for role in plan["roles"].values() for s in role):
        raise BalagError("Expression role names an unknown track, bus or master.")
    anchors = {name: rational(value) for name, value in plan["anchors"].items()}
    if any(not 0 <= q <= original.musical_time.length for q in anchors.values()):
        raise BalagError("Expression anchor falls outside the project.")
    beats = original.config["beats_per_bar"]
    rate = original.config["sample_rate"]
    curves = {}
    for name, points in plan["curves"].items():
        resolved = []
        for point in points:
            if point["anchor"] not in anchors:
                raise BalagError("Expression curve names an unknown anchor.")
            q = anchors[point["anchor"]] + rational(point.get("offset_q", [0, 1]))
            if not 0 <= q <= original.musical_time.length:
                raise BalagError("Expression curve point falls outside the project.")
            seconds = original.musical_time.seconds_at(q)
            frame = round(seconds * rate)
            if resolved and (
                q <= Fraction(*resolved[-1]["at_q"]) or frame <= resolved[-1]["frame"]
            ):
                raise BalagError(
                    "Expression curve points must increase in musical time and sample frames."
                )
            resolved.append(
                {
                    "at_q": [q.numerator, q.denominator],
                    "bar": float(q / beats + 1),
                    "seconds": seconds,
                    "frame": frame,
                    "value": point["value"],
                }
            )
        curves[name] = resolved
    owners = set()
    ids = set()
    operations = []
    performed = original.performed()

    def claim(key, existing):
        if key in owners or existing:
            raise BalagError(
                "Expression target already has an owner or authored automation: " + str(key)
            )
        owners.add(key)

    def ranged(mapping, low, high, unit):
        if mapping["unit"] != unit:
            raise BalagError("Expression target requires unit " + unit + ".")
        return [number(v, "expression range", low, high) for v in mapping["range"]]

    for mapping in plan["mappings"]:
        if (
            mapping["id"] in ids
            or mapping["role"] not in plan["roles"]
            or mapping["curve"] not in curves
        ):
            raise BalagError("Expression IDs must be unique and role/curve references must exist.")
        ids.add(mapping["id"])
        curve = curves[mapping["curve"]]
        selected = plan["roles"][mapping["role"]]
        kind = mapping["kind"]
        if kind == "density" and set(mapping["optional"]) != {
            s.removeprefix("track:") for s in selected if s.startswith("track:")
        }:
            raise BalagError("Density needs explicit optional notes for every selected track.")
        for scope in selected:
            target = scopes[scope]
            track = scope.startswith("track:")
            name = scope.split(":")[-1]
            row = {
                "mapping": mapping["id"],
                "intent": mapping["intent"],
                "role": mapping["role"],
                "scope": scope,
                "kind": kind,
            }
            if kind in ("touch", "density"):
                if not track or name in protected or target.get("regions"):
                    raise BalagError(
                        "Touch/density needs unprotected literal-note tracks without pattern regions."
                    )
                claim((scope, kind), False)
                row["target"] = [scope, "notes", kind]
                notes = target.get("notes", [])
                if kind == "touch":
                    low, high = ranged(mapping, 0, 1, "dimensionless")
                    changes = []
                    for note in notes:
                        seconds = original.musical_time.seconds_at(rational(note["at_q"]))
                        value = low + (high - low) * _at(curve, seconds)
                        changes.append(
                            {
                                "id": note["id"],
                                "before": note.get("touch", target.get("touch", 1)),
                                "after": value,
                            }
                        )
                        note["touch"] = value
                    row.update(
                        evaluation="written_onset_base_touch_before_existing_phrase_performance",
                        notes=changes,
                    )
                else:
                    optional = mapping["optional"][name]
                    known = {n["id"]: n for n in notes}
                    if len({n["id"] for n in optional}) != len(optional) or any(
                        n["id"] not in known for n in optional
                    ):
                        raise BalagError(
                            "Density optional IDs must be distinct existing literal notes."
                        )
                    decisions = []
                    removed = set()
                    for item in optional:
                        note = known[item["id"]]
                        value = _at(curve, original.musical_time.seconds_at(rational(note["at_q"])))
                        keep = value >= item["threshold"]
                        if not keep:
                            removed.add(note["id"])
                        decisions.append(item | {"value": value, "keep": keep})
                    target["notes"] = [n for n in notes if n["id"] not in removed]
                    row.update(evaluation="written_onset_threshold_inclusive", decisions=decisions)
            else:
                evaluation = "continuous_wall_time_between_rounded_frames"
                coordinates = curve
                if kind == "gain":
                    low, high = ranged(mapping, -60, 12, "db")
                    field = (
                        "gain_automation"
                        if track
                        else "master_gain_automation"
                        if scope == "master"
                        else "return_automation"
                    )
                    owner = target
                    key = (scope, field)
                    if track:
                        if "mechanical" in data["instruments"][target["instrument"]]:
                            raise BalagError(
                                "Physical prominence needs an explicit downstream effect/send/return gain target."
                            )
                        evaluation = "performed_onset_offset_db"
                elif kind == "parameter":
                    if not track:
                        raise BalagError("Instrument parameters require a track scope.")
                    parameter = mapping["parameter"]
                    specs = data["instruments"][target["instrument"]].get("parameters", {})
                    if parameter not in specs:
                        raise BalagError("Expression names an undeclared instrument parameter.")
                    spec = specs[parameter]
                    low, high = ranged(mapping, spec["min"], spec["max"], spec["unit"])
                    field = parameter
                    family = (
                        "continuous_parameters"
                        if mapping["evaluation"] == "continuous"
                        else "parameter_automation"
                    )
                    other = (
                        "parameter_automation"
                        if family == "continuous_parameters"
                        else "continuous_parameters"
                    )
                    if parameter in target.get(other, {}):
                        raise BalagError(
                            "Expression onset and continuous parameter ownership conflict."
                        )
                    owner = target.setdefault(family, {})
                    key = (scope, "parameter", parameter)
                    if mapping["evaluation"] == "onset":
                        evaluation = "performed_onset_native_parameter"
                elif kind == "send":
                    if not track or mapping["bus"] not in target.get("sends", {}):
                        raise BalagError("Expression send needs an existing explicit track send.")
                    low, high = ranged(mapping, -90, 12, "db")
                    field = mapping["bus"]
                    owner = target.setdefault("send_automation", {})
                    key = (scope, "send", field)
                else:
                    effects = target.get("master_effects" if scope == "master" else "effects", [])
                    matches = [e for e in effects if e["id"] == mapping["effect"]]
                    if len(matches) != 1:
                        raise BalagError(
                            "Expression effect ID must exist exactly once in the selected chain."
                        )
                    effect = matches[0]
                    op = effect["op"]
                    bounds = BOUNDS.get(op)
                    eligible = AUTOMATABLE.get(op)
                    if op in ("colour_preamp", "tape_echo", "spectral_band", "convolve_ir"):
                        from .source23 import definition
                        model = definition(op)
                        bounds, eligible = model.BOUNDS, model.AUTOMATABLE
                    if bounds is None:
                        try:
                            bounds = effect_bounds(op)
                        except KeyError:
                            raise BalagError(
                                "Expression effect does not support automation."
                            ) from None
                    field = mapping["field"]
                    if field not in bounds or eligible is not None and field not in eligible:
                        raise BalagError(
                            "Expression effect field is not an eligible automation target."
                        )
                    a, b, unit = bounds[field][:3]
                    low, high = ranged(mapping, a, b, unit)
                    owner = effect.setdefault("automation", {})
                    key = (scope, "effect", effect["id"], field)
                claim(key, field in owner)
                row["target"] = list(key)
                if evaluation.startswith("performed_onset"):
                    qset = sorted({n.at for n in performed[name].notes})
                    if not qset:
                        raise BalagError("Onset expression needs at least one performed note.")
                    coordinates = [
                        {
                            "bar": float(q / beats + 1),
                            "seconds": original.musical_time.seconds_at(q),
                            "frame": original.musical_time.frame_at(q, rate),
                            "value": _at(curve, original.musical_time.seconds_at(q)),
                        }
                        for q in qset
                    ]
                    if len(coordinates) > 1024:
                        raise BalagError("Onset expression expansion exceeds 1,024 lane points.")
                lane = [[p["bar"], low + (high - low) * p["value"]] for p in coordinates]
                owner[field] = lane
                row.update(
                    unit=mapping["unit"],
                    range=[low, high],
                    evaluation=evaluation,
                    lane=copy.deepcopy(lane),
                    resolved=coordinates,
                )
            operations.append(row)
    # All source validators still decide target eligibility, finite bounds, onset
    # capture conflicts and bank timing. No new runtime semantics are introduced.
    files = {
        "balag.toml": _dump_toml(data["config"]),
        "patterns.toml": _dump_toml(data["patterns"]),
        "arrangement.toml": _dump_toml({"tracks": data["tracks"]}, compact_notes=True),
    }
    files.update(
        {"instruments/" + k + ".toml": _dump_toml(v) for k, v in data["instruments"].items()}
    )
    from .authoring import _validated_project

    output = _validated_project(files)
    output.performed()
    before = read_source(base)
    for name in protected:
        a, b = tracks[name], next(t for t in before["tracks"] if t["id"] == name)
        if any(a.get(k) != b.get(k) for k in ("notes", "phrases", "voicing")):
            raise BalagError("Expression changed protected written/performance intent.")
    receipt = {
        "contract": CONTRACT,
        "plan": copy.deepcopy(plan),
        "plan_id": digest(plan),
        "base_source_id": original.identity,
        "source_id": output.identity,
        "curves": curves,
        "operations": operations,
        "protected_notes": sorted(protected),
        "timing": "Curves resolve musical anchors then interpolate wall time. Onset lanes sample performed note positions; touch/density sample written onsets. Native lane semantics are listed per operation.",
        "scope": "Explicit authoring operations; no DSP, inferred emotion, harmonic rewriting or listening judgment.",
    }
    receipt["expression_id"] = digest(receipt)
    raw = json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if len(raw.encode()) > MAX_RECEIPT:
        raise BalagError("Expression expansion exceeds the 2 MiB receipt bound.")
    files["expression.json"] = raw
    if load(base).identity != original.identity or read_source(base) != before:
        raise BalagError("Expression base changed during compilation.")
    return files, receipt


def inspect(plan, base, max_bytes=12000, detail="summary"):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError("Expression inspection max-bytes must be 1,024..131,072.")
    if detail not in ("summary", "full"):
        raise BalagError("Expression inspection detail must be summary or full.")
    _, receipt = build(plan, base)
    result = {
        k: receipt[k]
        for k in (
            "contract",
            "expression_id",
            "plan_id",
            "base_source_id",
            "source_id",
            "protected_notes",
            "timing",
            "scope",
        )
    }
    if detail == "full":
        result.update(curves=receipt["curves"], operations=receipt["operations"])
    else:
        result["curves"] = {
            name: {
                "points": len(rows),
                "value_range": [min(p["value"] for p in rows), max(p["value"] for p in rows)],
                "frame_span": [rows[0]["frame"], rows[-1]["frame"]],
            }
            for name, rows in receipt["curves"].items()
        }
        result["operations"] = []
        for row in receipt["operations"]:
            compact = {
                k: v for k, v in row.items() if k not in ("lane", "resolved", "notes", "decisions")
            }
            if "lane" in row:
                compact["lane_points"] = len(row["lane"])
            if "notes" in row:
                compact["base_touch_changes"] = sum(p["before"] != p["after"] for p in row["notes"])
            if "decisions" in row:
                compact["optional_notes"] = len(row["decisions"])
                compact["removed_notes"] = sum(not p["keep"] for p in row["decisions"])
            result["operations"].append(compact)
        result["full_expansion"] = (
            "expression inspect --detail full, or expression.json in the compiled source"
        )
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError(
            "Expression inspection exceeds max-bytes; compile for the full saved receipt."
        )
    return result


def compile_project(plan, base, output):
    base = _directory(base)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if os.path.lexists(output) or output == base or output.is_relative_to(base):
        raise BalagError("Expression needs a new output outside its original source.")
    files, receipt = build(plan, base)
    stage = Path(tempfile.mkdtemp(prefix=".balag-expression-", dir=output.parent))
    try:
        source = stage / "source"
        source.mkdir()
        _write_files(source, files)
        # Reuse owned-asset snapshot rules and exclude reference material. Native
        # binaries remain an explicit dependency of normal jobs/workbenches.
        from .job_assets import snapshot, verify
        from .job_transport import _publish_new

        original = load(base)
        if original.identity != receipt["base_source_id"]:
            raise BalagError("Expression base changed before asset snapshot.")
        assets = snapshot(original, stage)
        verify(stage, original, assets)
        if (
            load(source).identity != receipt["source_id"]
            or load(base).identity != original.identity
        ):
            raise BalagError("Expression source changed before publication.")
        _publish_new(source, output)
        return {
            k: receipt[k]
            for k in (
                "contract",
                "expression_id",
                "plan_id",
                "base_source_id",
                "source_id",
                "scope",
            )
        } | {"output": str(output), "asset_files": len(assets)}
    finally:
        shutil.rmtree(stage, ignore_errors=True)
