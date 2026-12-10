"""Build the bundled source-only catalog from exact accepted/auditioned recipes."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

from balag.authoring import read_source
from balag.project import digest

ROOT = Path(__file__).resolve().parents[1]
ACCEPTED = {1: "5e5c52a", 2: "fe1f14e", 3: "258a8f2", 4: "c74c3eb", 5: "4a1528f"}
SPECS = [
    ("expression-strike", "expression", "expression-controls-study", "strike", 1, 9),
    ("expression-held", "expression", "expression-controls-study", "held", 1, 9),
    ("expression-pad", "expression", "expression-controls-study", "pad", 1, 9),
    *[
        ("operator-" + p, "operator", "operator-palette-study", p, 2, 10)
        for p in ("electric-piano", "bell", "reed", "pad")
    ],
    *[
        ("resonant-" + p, "resonant", "resonant-palette-study", p, 3, 11)
        for p in ("metal", "wood", "pluck", "body-pad")
    ],
    *[
        ("spectral-" + p, "spectral", "waveform-palette-study", p, 4, 12)
        for p in ("morph", "fold-bass", "glass", "shaped-reed")
    ],
    *[
        ("grains-" + p, "granular", "granular-palette-study", p, 5, 13)
        for p in ("halo", "fragments", "cloud")
    ],
    *[
        ("fx-" + p, "effects", "depth-palette-study", p, 6, 14)
        for p in ("ensemble", "diffusion", "room", "motion")
    ],
    ("fx-duck", "effects", "ducking-harmony-study", "root", 6, 14),
]


def build(root=ROOT):
    rows = []
    for name, family, example, patch_id, phase, version in SPECS:
        accepted = phase in ACCEPTED
        commit = ACCEPTED.get(phase, "5816ea9")
        gate = root / f"experiments/synthesis-phase{phase}-v1/acceptance-ci.json"
        if phase == 6 and gate.exists():
            record = json.loads(gate.read_text())
            if record.get("status") == "success":
                commit = record["accepted_source_commit"]
                accepted = True
        commit = subprocess.check_output(["git", "rev-parse", commit], cwd=root, text=True).strip()
        source = read_source(root / "examples" / example)
        if family == "effects":
            track = next(t for t in source["tracks"] if t["id"] == patch_id)
            declaration = track["effects"]
            path = "examples/" + example + "/arrangement.toml"
            kind = "processing-chain"
            controls = {}
            from balag.production14 import BOUNDS

            for effect in declaration:
                controls[effect["id"]] = {
                    k: {"min": low, "max": high, "unit": unit, "default": effect.get(k, default)}
                    for k, (low, high, unit, default) in BOUNDS[effect["op"]].items()
                }
        else:
            declaration = source["instruments"][patch_id]
            path = "examples/" + example + "/instruments/" + patch_id + ".toml"
            kind = (
                "operators"
                if "operators" in declaration
                else declaration.get("resonator", {}).get("kind")
                or declaration.get("spectrum", {}).get("kind")
                or ("granular" if "granular" in declaration else "graph")
            )
            controls = declaration.get("parameters", {})
        raw = (root / path).read_bytes()
        pinned = subprocess.check_output(["git", "show", commit + ":" + path], cwd=root)
        if raw != pinned:
            raise ValueError(
                "Catalog recipe differs from its exact accepted/auditioned Git source: " + name
            )
        requirements = []
        if family == "granular":
            requirements.append(
                {
                    "field": "granular.sample",
                    "kind": "immutable_promoted_mono_sample",
                    "verified_own_material_sha256": "17d1fdedb4cdf09d21c161d2e75a188faf6d669b6d59a662258b5a7c0f3593d3",
                    "how": "Bind owned sample via sample resample or a verified Phase5job source/cache; placeholder is not playable",
                }
            )
        if family == "effects" and any("sidechain_track" in e for e in declaration):
            requirements.append(
                {
                    "field": "sidechain_track",
                    "kind": "existing_track_id",
                    "how": "Bind the desired detector track; preserve an acyclic post-insert dependency graph",
                }
            )
        rows.append(
            {
                "id": name,
                "family": family,
                "kind": kind,
                "minimum_source_version": version,
                "category": "effects" if family == "effects" else "instrument",
                "declaration": declaration,
                "declaration_id": digest(declaration),
                "controls": controls,
                "macro_names": sorted(declaration.get("macros", {}))
                if isinstance(declaration, dict)
                else [],
                "requires_binding": requirements,
                "source": {
                    "commit": commit,
                    "path": path,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "selector": patch_id,
                },
                "verification": {
                    "phase": phase,
                    "state": "accepted" if accepted else "audition_verified_full_pending",
                    "evidence": "experiments/synthesis-phase"
                    + str(phase)
                    + "-v1/"
                    + ("ACCEPTANCE.md" if accepted else "AUDITION.md"),
                },
                "scope": "Engineering/source/actual audition evidence; no hearing, acoustic realism or preference qualification",
            }
        )
    result = {
        "contract": "patch-catalog-v1",
        "entries": rows,
        "scope": "Bundled backend-neutral source declarations; no execution, network or implicit sample import",
    }
    result["catalog_id"] = digest(result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(ROOT / "src/balag/data/patch_catalog.json"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    value = build()
    path = Path(args.output)
    if args.check:
        if json.loads(path.read_text()) != value:
            raise SystemExit("Catalog source/evidence drift; regenerate the bundled catalog")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")
    print(
        json.dumps(
            {
                "catalog_id": value["catalog_id"],
                "entries": len(value["entries"]),
                "checked": args.check,
            }
        )
    )
