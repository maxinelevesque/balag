"""Fixed source-native depth, ducking harmony and identical-note dry/spatial lead."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("bank", "rhythm", "lead-new", "lead-base")
MATCHED = NAMES[2:]


def sources(work, *, root=ROOT):
    Path(work).mkdir(parents=True, exist_ok=True)
    return {
        "bank": root / "examples/depth-palette-study",
        "rhythm": root / "examples/ducking-harmony-study",
        "lead-new": root / "examples/depth-lead-study",
        "lead-base": root / "examples/depth-lead-dry-study",
    }
