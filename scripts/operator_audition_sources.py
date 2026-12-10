"""Materialized operator auditions and byte-reproducible fixed-note baselines."""

import copy
from pathlib import Path
import shutil

from balag.authoring import _dump_toml
from balag.project import load

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("bank", "lead-new", "lead-base", "filigree-new", "filigree-base")
MATCHED = NAMES[1:]


def sources(work, *, root=ROOT):
    """Source-only preparation, shared by worker and independent pack verifier."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    result = {
        "bank": root / "examples/operator-palette-study",
        "lead-new": root / "examples/operator-lead-study",
        "filigree-new": root / "examples/operator-filigree-study",
    }
    for kind, original_name, original_track, instrument in (
        ("lead", "gold-the-distance", "gold-thread", "held"),
        ("filigree", "gold-soft-entry", "filigree-thread", "filigree"),
    ):
        baseline = work / (kind + "-baseline")
        shutil.copytree(result[kind + "-new"], baseline)
        original = load(root / "examples" / original_name)
        track = next(t for t in original.tracks if t["id"] == original_track)
        patch = copy.deepcopy(original.instruments[track["instrument"]])
        patch["id"] = instrument
        (baseline / "instruments" / f"{instrument}.toml").write_text(_dump_toml(patch))
        result[kind + "-base"] = baseline
    return {name: result[name] for name in NAMES}
