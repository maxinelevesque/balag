"""Immutable backend-neutral periodic table assets, built only during rendering."""

import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil
import tempfile

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest
from .waveforms12 import canonical_recipe, recipe_id, validate_recipe, TABLE_SIZE, MIP_LIMITS

CONTRACT = "periodic-table-asset-v1"


def construction_identity():
    return {
        "contract": CONTRACT,
        "implementation": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "numpy": importlib.metadata.version("numpy"),
    }


def prepare(recipe, directory):
    """Validate immutable hits; publish a complete cold asset atomically."""
    from .authoring import _directory, _publish_new

    validate_recipe(recipe)
    identity = construction_identity()
    rid = recipe_id(recipe)
    key = digest({"recipe_id": rid, "construction": identity})
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    _directory(directory)
    output = directory / key
    if output.is_symlink():
        raise BalagError("Wavetable assets must be regular immutable directories.")
    if output.exists():
        value = read_json(output / "manifest.json", 65536)
        if (
            value.get("contract") != CONTRACT
            or value.get("samples_per_period") != TABLE_SIZE
            or value.get("format") != "little_endian_float32_period"
            or value.get("provenance")
            != {"kind": "owned_declarative_spectrum", "recipe": canonical_recipe(recipe)}
            or value.get("construction") != identity
            or value.get("recipe_id") != rid
            or value.get("asset_id") != digest({k: v for k, v in value.items() if k != "asset_id"})
            or [row["harmonic_limit"] for row in value.get("mips", [])] != list(MIP_LIMITS)
        ):
            raise BalagError("Wavetable asset manifest differs from its construction identity.")
        for row in value["mips"]:
            expected = "mip-" + str(row["harmonic_limit"]) + ".f32"
            if row["path"] != expected or row["bytes"] != TABLE_SIZE * 4:
                raise BalagError("Invalid wavetable geometry or path.")
            raw = read_regular(output / expected, TABLE_SIZE * 4)
            if len(raw) != row["bytes"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise BalagError("Immutable wavetable bytes changed; refuse the corrupt cache.")
        return output, value
    from .runtime import require_memory, limit_threads

    require_memory()
    limit_threads()
    import numpy as np

    stage = Path(tempfile.mkdtemp(prefix=".table-build-", dir=directory))
    try:
        phase = np.arange(TABLE_SIZE, dtype="float64") / TABLE_SIZE
        rows = []
        for maximum in MIP_LIMITS:
            data = np.zeros(TABLE_SIZE, dtype="float64")
            for partial in canonical_recipe(recipe)["partials"]:
                if partial["harmonic"] <= maximum:
                    data += partial["level"] * np.sin(
                        2 * np.pi * (phase * partial["harmonic"] + partial["phase_cycles"])
                    )
            canonical = data.astype("<f4")
            raw = canonical.tobytes()
            name = "mip-" + str(maximum) + ".f32"
            (stage / name).write_bytes(raw)
            rows.append(
                {
                    "harmonic_limit": maximum,
                    "path": name,
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "mean": float(canonical.mean(dtype="float64")),
                    "peak": float(np.max(np.abs(canonical))),
                }
            )
        value = {
            "contract": CONTRACT,
            "recipe_id": rid,
            "construction": identity,
            "samples_per_period": TABLE_SIZE,
            "format": "little_endian_float32_period",
            "provenance": {
                "kind": "owned_declarative_spectrum",
                "recipe": canonical_recipe(recipe),
            },
            "normalization": "none; absolute partial weights retained across mips",
            "mips": rows,
        }
        value["asset_id"] = digest(value)
        (stage / "manifest.json").write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
        _publish_new(stage, output)
        return output, value
    finally:
        if stage.exists():
            shutil.rmtree(stage)
