"""Materialized resonant bank/rhythm and exact fixed-note baseline preparation."""

import copy
from pathlib import Path
import shutil

from balag.authoring import _dump_toml
from balag.project import load

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("bank", "rhythm", "filigree-new", "filigree-base")
MATCHED = ("filigree-new", "filigree-base")


def sources(work, *, root=ROOT):
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    baseline = work / "filigree-baseline"
    shutil.copytree(root / "examples/resonant-filigree-study", baseline)
    original = load(root / "examples/gold-soft-entry")
    track = next(t for t in original.tracks if t["id"] == "filigree-thread")
    patch = copy.deepcopy(original.instruments[track["instrument"]])
    patch["id"] = "filigree"
    (baseline / "instruments/filigree.toml").write_text(_dump_toml(patch))
    return {
        "bank": root / "examples/resonant-palette-study",
        "rhythm": root / "examples/resonant-rhythm-study",
        "filigree-new": root / "examples/resonant-filigree-study",
        "filigree-base": baseline,
    }
