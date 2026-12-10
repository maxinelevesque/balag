"""Core interpolating table/additive oscillation and explicit per-voice shaping."""

import hashlib
import math
from pathlib import Path
import struct

from ..bounded_io import read_regular
from ..errors import BalagError
from ..project import digest
from ..table_assets12 import prepare
from ..waveforms12 import TABLE_SIZE, MIP_LIMITS


def _wave(raw, frames):
    # Deterministic float WAV container, including FACT, without clock metadata.
    fmt = struct.pack("<HHIIHH", 3, 1, 24000, 24000 * 4, 4, 32)
    chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"fact" + struct.pack("<II", 4, frames)
    chunks += b"data" + struct.pack("<I", len(raw)) + raw
    return b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks


def prepare_tables(patch, root):
    """Bind neutral table bytes and deterministic backend buffer derivatives."""
    if patch.get("spectrum", {}).get("kind") != "wavetable":
        return [], {}
    from ..runtime import require_memory, limit_threads

    require_memory()
    limit_threads()
    import numpy as np

    folder = Path(root) / ".balag-cache/wavetables"
    packed_root = Path(root) / ".balag-cache/table-buffers"
    packed_root.mkdir(parents=True, exist_ok=True)
    from ..authoring import _directory

    _directory(packed_root)
    packing = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    assets = {}
    paths = {}
    for name, recipe in patch["wavetables"].items():
        source, manifest = prepare(recipe, folder)
        key = digest({"asset_id": manifest["asset_id"], "packing_implementation": packing})
        files = []
        rows = []
        for row in manifest["mips"]:
            samples = np.frombuffer(read_regular(source / row["path"], TABLE_SIZE * 4), dtype="<f4")
            following = np.roll(samples, -1)
            data = np.empty(TABLE_SIZE * 2, dtype="<f4")
            data[::2] = 2 * samples - following
            data[1::2] = following - samples
            raw = _wave(data.tobytes(), TABLE_SIZE * 2)
            path = packed_root / (key + "-" + str(row["harmonic_limit"]) + ".wav")
            if path.exists() or path.is_symlink():
                if read_regular(path, len(raw)) != raw:
                    raise BalagError(
                        "Immutable backend table buffer changed; refuse the corrupt cache."
                    )
            else:
                import tempfile
                from ..authoring import _publish_new

                with tempfile.NamedTemporaryFile(dir=packed_root, delete=False) as output:
                    temporary = Path(output.name)
                    output.write(raw)
                try:
                    _publish_new(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
            files.append(path)
            rows.append(
                {
                    "harmonic_limit": row["harmonic_limit"],
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "canonical_sha256": row["sha256"],
                }
            )
        assets[name] = {
            "canonical": manifest,
            "buffer_derivatives": rows,
            "packing_implementation": packing,
            "buffer_format": "paired_interpolation_coefficients; deterministic_float_wav_not_recording",
        }
        paths[name] = files
    frames = patch["spectrum"]["frames"]
    ordered = []
    for index in range(len(MIP_LIMITS)):
        ordered.extend(paths[name][index] for name in [*frames, frames[-1]])
    return ordered, {
        "contract": "wavetable-runtime-assets-v1",
        "assets": assets,
        "buffer_count": len(ordered),
        "mip_stride": len(frames) + 1,
        "endpoint_sentinel": True,
    }


def lower(patch, builder, values, ugens, rate):
    def resolve(value):
        return values[value] if isinstance(value, str) else value

    spec = patch["spectrum"]
    frequency = values["$frequency"] * resolve(spec.get("tuning_ratio", 1))
    safe = frequency.clip(0.1, rate * 0.45)
    if spec["kind"] == "wavetable":
        level = ((safe * (128 / (0.45 * rate))).log2()).clip(0, 6)
        stride = len(spec["frames"]) + 1
        position = resolve(spec.get("position", 0)) * (len(spec["frames"]) - 1)
        # Fixed mip oscillators keep a changing integer mip index out of the
        # engine's buffer-position smoothing. All share frequency/initial phase;
        # only the two neighboring triangular weights are nonzero.
        signal = sum(
            ugens.VOsc.ar(
                buffer_id=builder["table_base"] + index * stride + position, frequency=safe, phase=0
            )
            * (1 - abs(level - index)).clip(0, 1)
            for index in range(len(MIP_LIMITS))
        )
    else:
        signal = 0
        for partial in spec["partials"]:
            hz = safe * partial["ratio"]
            weight = ((rate * 0.45 - hz) / (rate * 0.05)).clip(0, 1)
            signal += (
                ugens.SinOsc.ar(
                    frequency=hz.clip(0.1, rate * 0.45),
                    phase=partial.get("phase_cycles", 0) * 2 * math.pi,
                )
                * resolve(partial["level"])
                * weight
            )
    return signal * resolve(spec.get("gain", 1)) * (frequency <= rate * 0.45)


def processors(patch, signal, values, ugens, rate):
    def resolve(value):
        return values[value] if isinstance(value, str) else value

    for processor in patch.get("wave_processors", []):
        kind = processor["kind"]
        if kind == 'circuit_vca':
            from .circuit19 import amplifier
            signal = amplifier(patch, processor, signal, values, ugens)
            continue
        elif kind == 'circuit_ladder':
            from .circuit18 import lower
            signal = lower(patch, processor, signal, values, ugens, rate)
            continue
        elif kind == 'circuit_svf':
            from .circuit17 import lower
            signal = lower(patch, processor, signal, values, ugens, rate)
            continue
        if kind not in ('tanh', 'fold', 'lowpass', 'highpass'):
            raise BalagError('This voice processor has no enabled backend lowering; no stock-filter fallback is allowed.')
        gain = resolve(processor.get("gain", 1))
        wet = resolve(processor.get("wet", 1))
        if kind in ("tanh", "fold"):
            driven = signal * resolve(processor.get("drive", 1)) + resolve(processor.get("bias", 0))
            response = driven.tanh() if kind == "tanh" else driven.fold2(1)
            if processor.get("dc_block", True):
                response = ugens.LeakDC.ar(
                    source=response, coefficient=math.exp(-2 * math.pi * 20 / rate)
                )
        else:
            frequency = resolve(processor["frequency"])
            frequency = (
                min(frequency, rate * 0.45)
                if isinstance(frequency, (int, float))
                else frequency.clip(20, rate * 0.45)
            )
            cls = ugens.RLPF if kind == "lowpass" else ugens.RHPF
            response = cls.ar(
                source=signal, frequency=frequency, reciprocal_of_q=resolve(processor.get("rq", 1))
            )
        signal = (signal * (1 - wet) + response * wet) * gain
    return signal


def export_assets(project, receipts, output):
    """Portable actual canonical tables/buffers, with bounded deterministic bytes."""
    import gzip
    import io
    import json
    import tarfile
    import tempfile
    from ..authoring import _publish_new, _directory

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    _directory(output.parent)
    files = {}
    metadata = {}
    for track in receipts.values():
        for asset in track["assets"].values():
            manifest = asset["canonical"]
            aid = manifest["asset_id"]
            key = digest(
                {"recipe_id": manifest["recipe_id"], "construction": manifest["construction"]}
            )
            folder = project.root / ".balag-cache/wavetables" / key
            metadata[aid] = asset
            files["assets/" + aid + "/manifest.json"] = (folder / "manifest.json", None)
            for row in manifest["mips"]:
                files["assets/" + aid + "/" + row["path"]] = (folder / row["path"], row["sha256"])
            key = digest(
                {"asset_id": aid, "packing_implementation": asset["packing_implementation"]}
            )
            for row in asset["buffer_derivatives"]:
                path = (
                    project.root
                    / ".balag-cache/table-buffers"
                    / (key + "-" + str(row["harmonic_limit"]) + ".wav")
                )
                files["buffers/" + row["sha256"] + ".wav"] = (path, row["sha256"])
    raw = json.dumps(
        {"contract": "wavetable-asset-capsule-v1", "assets": metadata},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    if len(raw) > 4 * 1024 * 1024 or len(files) > 4096:
        raise BalagError("Wavetable asset capsule exceeds its metadata/file bound.")
    total = len(raw)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with (
            temporary.open("wb") as target,
            gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0) as compressed,
        ):
            with tarfile.open(fileobj=compressed, mode="w") as archive:
                for name, path, expected in [
                    ("manifest.json", None, None),
                    *[(n, *v) for n, v in sorted(files.items())],
                ]:
                    data = raw if path is None else read_regular(path, 32768)
                    total += len(data) if path is not None else 0
                    if total > 64 * 1024 * 1024:
                        raise BalagError("Wavetable capsule exceeds64MiB.")
                    if expected and hashlib.sha256(data).hexdigest() != expected:
                        raise BalagError("Wavetable capsule source changed after rendering.")
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    member.mode = 0o600
                    archive.addfile(member, io.BytesIO(data))
        with temporary.open("rb") as source:
            sha = hashlib.file_digest(source, "sha256").hexdigest()
        if output.exists() or output.is_symlink():
            from ..jobs import _hash_file

            if _hash_file(output, maximum=65 * 1024 * 1024)["sha256"] != sha:
                raise BalagError("Cached wavetable capsule changed; refuse the corrupt archive.")
        else:
            _publish_new(temporary, output)
        return {
            "contract": "wavetable-asset-capsule-v1",
            "path": str(output),
            "sha256": sha,
            "bytes": output.stat().st_size,
            "files": len(files) + 1,
            "assets": len(metadata),
        }
    finally:
        temporary.unlink(missing_ok=True)
