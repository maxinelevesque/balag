"""Pure exact-note granular source preparation; owned material is bound separately."""

import copy
from pathlib import Path
import shutil

from balag.authoring import _dump_toml
from balag.project import identifier, load

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("bank", "lead-new", "lead-base", "filigree-new", "filigree-base")
MATCHED = NAMES[1:]


def sources(work, *, sample_id, root=ROOT):
    identifier(sample_id, "owned piano material")
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    result = {}
    for name, example in (
        ("bank", "granular-palette-study"),
        ("lead-new", "granular-lead-study"),
        ("filigree-new", "granular-filigree-study"),
    ):
        path = work / name
        shutil.copytree(root / "examples" / example, path)
        project = load(path)
        for patch in project.instruments.values():
            if "granular" in patch:
                if patch["granular"]["sample"] != "own-piano-material":
                    raise ValueError("Expected the explicit owned material placeholder")
                patch["granular"]["sample"] = sample_id
                (path / "instruments" / (patch["id"] + ".toml")).write_text(_dump_toml(patch))
        result[name] = path
    for kind, original_name, original_track, instrument in (
        ("lead", "gold-the-distance", "gold-thread", "held"),
        ("filigree", "gold-soft-entry", "filigree-thread", "filigree"),
    ):
        baseline = work / (kind + "-base")
        shutil.copytree(result[kind + "-new"], baseline)
        original = load(root / "examples" / original_name)
        track = next(t for t in original.tracks if t["id"] == original_track)
        patch = copy.deepcopy(original.instruments[track["instrument"]])
        patch["id"] = instrument
        (baseline / "instruments" / f"{instrument}.toml").write_text(_dump_toml(patch))
        result[kind + "-base"] = baseline
    return {name: result[name] for name in NAMES}


def attach_material(prepared, owner, sample_id):
    """Copy only this generated material's immutable cache and original registry."""
    from balag import assets

    owner = Path(owner)
    record = assets.load_asset(owner, sample_id)
    if record["kind"] != "sample" or record["provenance"]["details"]["contract"] != "owned-render-resample-v1":
        raise ValueError("Granular palette requires our exact own-render material")
    for name, source in prepared.items():
        if name.endswith("-base"):
            continue
        source = Path(source)
        cache = source / ".balag-cache"
        (cache / "samples").mkdir(parents=True)
        shutil.copyfile(owner / ".balag-cache/manifest.json", cache / "manifest.json")
        shutil.copyfile(owner / record["path"], source / record["path"])
