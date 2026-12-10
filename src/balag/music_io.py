"""Small public musical-authoring file adapters; never overwrite or execute input."""

import json
import os
from pathlib import Path
import tempfile

from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .motifs import transform
from .music_schema import validate
from .project import digest


def publish_json(value, output):
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    encoded = (json.dumps(value, indent=2, allow_nan=False) + "\n").encode()
    if len(encoded) > 16 * 1024 * 1024:
        raise BalagError("Authoring result exceeds16MiB; reduce its expansion.")
    fd, tmp = tempfile.mkstemp(prefix=".balag-music-json-", dir=output.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, output, follow_symlinks=False)
    except FileExistsError:
        raise BalagError(
            "Output already exists; choose a new filename. Nothing was overwritten."
        ) from None
    finally:
        Path(tmp).unlink(missing_ok=True)
    return {"output": str(output), "bytes": len(encoded), "identity": digest(value)}


def transform_file(source, output):
    value = read_json(source, 512 * 1024)
    if set(value) != {"motif", "operations"}:
        raise BalagError("Transform input requires only motif and operations.")
    validate(value["motif"], "motif")
    validate(value["operations"], "operations")
    result = transform(value["motif"], value["operations"])
    result["input_id"] = digest(value)
    return {
        **publish_json(result, output),
        "notes": len(result["motif"]["notes"]),
        "scope": "Exact source transformation. No audio/render/model call.",
    }


def voicelead_file(path, max_bytes=12000):
    from .voiceleading import alternatives

    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError("Voice-leading max-bytes must be1024..131072.")
    result = alternatives(read_json(path, 128 * 1024))
    result["available_choices"] = len(result["choices"])
    while (
        len((json.dumps(result, separators=(",", ":")) + "\n").encode()) > max_bytes
        and result["choices"]
    ):
        result["choices"].pop()
        result["view_truncated"] = True
    if len((json.dumps(result, separators=(",", ":")) + "\n").encode()) > max_bytes:
        raise BalagError("Voice-leading framing exceeds max-bytes; use a larger budget.")
    return result
