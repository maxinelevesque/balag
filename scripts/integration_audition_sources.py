"""Fresh-agent source variants; bind only the separately authenticated own piano."""

from pathlib import Path
import shutil

from balag.authoring import _dump_toml
from balag.project import identifier, load

ROOT = Path(__file__).resolve().parents[1]


def sources(work, *, sample_id, root=ROOT, revision=False):
    identifier(sample_id, "owned integration material")
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    names = ("study-v1", "study-v2") if revision else ("study-v1",)
    result = {}
    for name in names:
        path = work / name
        shutil.copytree(
            root / "examples" / ("synthesis-integration-" + name),
            path,
            ignore=shutil.ignore_patterns(".balag-cache"),
        )
        project = load(path)
        for patch in project.instruments.values():
            if "granular" in patch:
                if patch["granular"]["sample"] != "own-piano-material":
                    raise ValueError(
                        "Integration source must declare its owned-material placeholder"
                    )
                patch["granular"]["sample"] = sample_id
                (path / "instruments" / (patch["id"] + ".toml")).write_text(_dump_toml(patch))
        result[name] = path
    return result
