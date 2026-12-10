"""Local, content-addressed samples and analysis-only references.

Paths in records are relative to the explicit project root. Relative input
paths are also interpreted against that root, never the process working dir.
This module uses only the standard library; external tools are opt-in calls.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import uuid
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from . import runtime


class AssetError(ValueError):
    """An asset could not be imported, verified, or processed."""


class ReferenceAudioError(AssetError):
    """Reference audio cannot be used as sample material."""


class UnsupportedProviderError(NotImplementedError):
    """No working generation provider has been configured."""


@dataclass(frozen=True)
class GeneratedCandidate:
    path: Path
    provenance: Mapping[str, Any]


class SampleGenerationProvider(Protocol):
    """Explicitly configured providers return local, short audio candidates.

    Calling a provider may cost money. Callers own consent, credentials, and
    request privacy; asset imports and processing never invoke a provider.
    """

    name: str

    def generate(
        self, prompt: str, *, duration_seconds: float, count: int,
        seed: int | None, output_dir: Path,
    ) -> Sequence[GeneratedCandidate]: ...


class UnsupportedSampleGenerationProvider:
    name = "unsupported"

    def generate(
        self, prompt: str, *, duration_seconds: float, count: int,
        seed: int | None, output_dir: Path,
    ) -> Sequence[GeneratedCandidate]:
        raise UnsupportedProviderError(
            "Sample generation is not configured. Import local candidates, or "
            "configure a real provider after obtaining consent for API costs."
        )


def _root(project_root: Path) -> Path:
    root = Path(project_root).resolve(strict=True)
    if not root.is_dir():
        raise AssetError("project_root must be an existing directory")
    return root


def _source(root: Path, source: Path) -> Path:
    path = Path(source)
    path = path if path.is_absolute() else root / path
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise AssetError("Audio source does not exist or cannot be read") from exc
    if not path.is_file() or path.stat().st_size == 0:
        raise AssetError("Audio source must be a nonempty regular file")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_copy(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise AssetError("Provenance and operations must be finite JSON values") from exc


def _directory(root: Path, relative: str) -> Path:
    path = root
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            raise AssetError("Cache directories must not be symbolic links")
        path.mkdir(exist_ok=True)
    return path


def _store(root: Path, kind: str) -> Path:
    store = _directory(root, "refs-cache" if kind == "reference" else ".balag-cache")
    try:
        with (store / ".gitignore").open("x", encoding="utf-8") as stream:
            stream.write("*\n!.gitignore\n")
    except FileExistsError:
        pass
    return store


def _read_manifest(store: Path) -> dict[str, Any]:
    path = store / "manifest.json"
    if not path.exists():
        return {"version": 1, "assets": {}}
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest["version"] != 1 or not isinstance(manifest["assets"], dict):
            raise ValueError("invalid manifest schema")
        for record in manifest["assets"].values():
            if (record["kind"] not in {"sample", "candidate", "reference"}
                    or not isinstance(record["path"], str)
                    or re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) is None
                    or not isinstance(record["provenance"], dict)
                    or not isinstance(record["processing_chain"], list)):
                raise ValueError("invalid asset record")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AssetError(f"Invalid asset manifest: {path}") from exc
    return manifest


def _write_record(store: Path, record: dict[str, Any]) -> None:
    # Atomic readers and a lock for concurrent imports into the same project.
    with (store / ".manifest.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        manifest = _read_manifest(store)
        manifest["assets"][record["id"]] = record
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=store,
                prefix=".manifest-", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump(manifest, stream, indent=2, sort_keys=True, allow_nan=False)
                stream.write("\n")
            temporary.replace(store / "manifest.json")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def _reference_stores(root: Path) -> list[Path]:
    # Include containing projects: copying a parent's reference into a nested
    # project's sample pool must not turn it into sample material.
    return list(dict.fromkeys(
        (ancestor / "refs-cache").resolve()
        for ancestor in (root, *root.parents)
        if (ancestor / "refs-cache").is_dir()
    ))


def verify_sample_source(project_root: Path, source: Path) -> str:
    """Return SHA256, rejecting reference locations AND copied reference bytes.

    Call this at sample load time as well as import time: adding a reference
    later also disqualifies an already-imported sample with identical bytes.
    """
    root = _root(project_root)
    path = _source(root, source)
    if any(parent.name == "refs-cache" for parent in path.parents):
        raise ReferenceAudioError("Files inside refs-cache are analysis-only references")
    digest = _sha256(path)
    for store in _reference_stores(root):
        manifest = _read_manifest(store)
        if any(record["sha256"] == digest for record in manifest["assets"].values()):
            raise ReferenceAudioError("Audio SHA256 matches an analysis-only reference")
        # Inspect unregistered files too, including manually populated caches.
        for reference in store.rglob("*"):
            if (reference.is_file()
                    and reference.name not in {".gitignore", ".manifest.lock", "manifest.json"}
                    and _sha256(reference) == digest):
                raise ReferenceAudioError("Audio SHA256 matches an analysis-only reference")
    return digest


def _immutable_copy(source: Path, directory: Path, digest: str) -> Path:
    suffix = source.suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix) is None:
        suffix = ".audio"
    destination = directory / (digest + suffix)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".copy-", delete=False) as stream:
            temporary = Path(stream.name)
            copied = hashlib.sha256()
            with source.open("rb") as original:
                for chunk in iter(lambda: original.read(1024 * 1024), b""):
                    stream.write(chunk)
                    copied.update(chunk)
        if copied.hexdigest() != digest:
            raise AssetError("Source changed while being copied; retry the import")
        temporary.chmod(0o444)
        try:
            os.link(temporary, destination)  # Never overwrite an existing blob.
        except FileExistsError:
            if destination.is_symlink() or _sha256(destination) != digest:
                raise AssetError("An immutable cache file is corrupt; restore the cache")
        return destination
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _import(
    root: Path, source: Path, kind: str, provenance: Mapping[str, Any],
    processing_chain: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    provenance_copy = _json_copy(dict(provenance))
    chain_copy = _json_copy(list(processing_chain))
    digest = (_sha256(source) if kind == "reference"
              else verify_sample_source(root, source))
    store = _store(root, kind)
    subdir = {"sample": "samples", "candidate": "candidates", "reference": "audio"}[kind]
    directory = _directory(root, str(store.relative_to(root) / subdir))
    destination = _immutable_copy(source, directory, digest)
    record = {
        "id": f"{kind}-{uuid.uuid4().hex}",
        "kind": kind,
        "sha256": digest,
        "path": destination.relative_to(root).as_posix(),
        "size_bytes": destination.stat().st_size,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "provenance": provenance_copy,
        "processing_chain": chain_copy,
    }
    _write_record(store, record)
    return record


def import_sample(
    project_root: Path, source: Path, *, provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy a local source into the immutable sample cache and record its origin."""
    root = _root(project_root)
    path = _source(root, source)
    return _import(root, path, "sample", {
        "kind": "local", "source": str(path), "details": dict(provenance or {}),
    })


def add_candidate(
    project_root: Path, source: Path, *, provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Import local/provider output into scratch, with no generation API call."""
    root = _root(project_root)
    path = _source(root, source)
    return _import(root, path, "candidate", {
        "kind": "candidate", "source": str(path), "details": dict(provenance or {}),
    })


def load_asset(project_root: Path, asset_id: str) -> dict[str, Any]:
    """Read a manifest record, checking containment, content, and reference rules."""
    root = _root(project_root)
    for base in (".balag-cache", "refs-cache"):
        manifest = _read_manifest(root / base)
        if asset_id not in manifest["assets"]:
            continue
        record = manifest["assets"][asset_id]
        kind = record["kind"]
        subdir = {"sample": ".balag-cache/samples", "candidate": ".balag-cache/candidates",
                  "reference": "refs-cache/audio"}[kind]
        path = _source(root, Path(record["path"]))
        if not path.is_relative_to(root / subdir):
            raise AssetError("Asset manifest path escapes its cache directory")
        digest = (_sha256(path) if kind == "reference" else verify_sample_source(root, path))
        if digest != record["sha256"]:
            raise AssetError("Immutable asset content does not match its SHA256")
        return record
    raise AssetError(f"Unknown asset ID: {asset_id}")


def promote_candidate(project_root: Path, candidate_id: str) -> dict[str, Any]:
    """Copy a verified scratch candidate into samples; keep its processing history."""
    root = _root(project_root)
    candidate = load_asset(root, candidate_id)
    if candidate["kind"] != "candidate":
        raise AssetError("Only a scratch candidate can be promoted")
    return _import(root, root / candidate["path"], "sample", {
        "kind": "promotion", "candidate_id": candidate_id,
        "candidate_provenance": candidate["provenance"],
    }, candidate["processing_chain"])


def _number(value: Any, name: str, *, minimum: float, maximum: float) -> float:
    try:
        valid = (not isinstance(value, bool) and isinstance(value, (int, float))
                 and math.isfinite(value) and minimum <= value <= maximum)
    except OverflowError:
        valid = False
    if not valid:
        raise AssetError(f"{name} must be a finite number in [{minimum}, {maximum}]")
    return float(value)


def _atempo(factor: float) -> list[str]:
    filters = []
    while factor < 0.5:
        filters.append("atempo=0.5")
        factor /= 0.5
    while factor > 2:
        filters.append("atempo=2")
        factor /= 2
    filters.append(f"atempo={factor:.12g}")
    return filters


def _filters(
    operations: Sequence[Mapping[str, Any]], sample_rate: int,
) -> tuple[list[str], list[dict[str, Any]]]:
    filters = [f"aresample={sample_rate}"]
    normalized = []
    for operation in operations:
        if not isinstance(operation, Mapping):
            raise AssetError("Each operation must be an object with an op field")
        op = operation.get("op")
        allowed = {"reverse": {"op"}, "rate": {"op", "factor"},
                   "pitch": {"op", "semitones"}, "trim": {"op", "start", "end"},
                   "filter": {"op", "kind", "hz"}}
        if not isinstance(op, str) or op not in allowed or set(operation) - allowed[op]:
            raise AssetError("Unknown operation or operation fields; see docs/ASSETS.md")
        result: dict[str, Any] = {"op": op}
        if op == "reverse":
            filters.append("areverse")
        elif op in {"rate", "pitch"}:
            key = "factor" if op == "rate" else "semitones"
            lower, upper = (0.25, 4.0) if op == "rate" else (-24.0, 24.0)
            value = _number(operation.get(key), key, minimum=lower, maximum=upper)
            factor = value if op == "rate" else 2 ** (value / 12)
            changed_rate = round(sample_rate * factor)
            filters.extend([f"asetrate={changed_rate}", f"aresample={sample_rate}"])
            if op == "pitch":
                filters.extend(_atempo(sample_rate / changed_rate))
            result[key] = value
        elif op == "trim":
            start = _number(operation.get("start", 0), "start", minimum=0, maximum=86400)
            end = _number(operation.get("end"), "end", minimum=0, maximum=86400)
            if end <= start:
                raise AssetError("trim end must be greater than start")
            filters.extend([f"atrim=start={start:.12g}:end={end:.12g}", "asetpts=PTS-STARTPTS"])
            result.update(start=start, end=end)
        elif op == "filter":
            kind = operation.get("kind")
            if kind not in ("lowpass", "highpass"):
                raise AssetError("filter kind must be lowpass or highpass")
            hz = _number(operation.get("hz"), "hz", minimum=0, maximum=sample_rate / 2)
            if not 0 < hz < sample_rate / 2:
                raise AssetError("filter hz must be above zero and below the Nyquist frequency")
            filters.append(f"{kind}=f={hz:.12g}:p=2")
            result.update(kind=kind, hz=hz)
        normalized.append(result)
    return filters, normalized


def _run(argv: list[str], timeout: float, *, env: Mapping[str, str] | None = None) -> None:
    _number(timeout, "timeout", minimum=0.001, maximum=86400)
    try:
        subprocess.run(argv, check=True, timeout=timeout, shell=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
    except FileNotFoundError as exc:
        raise AssetError(f"Required executable is not installed: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AssetError("Asset tool timed out; no asset was registered") from exc
    except subprocess.CalledProcessError as exc:
        raise AssetError(
            f"Asset tool failed (exit {exc.returncode}); check the input and tool installation."
        ) from exc


def process_sample(
    project_root: Path, source: Path, operations: Sequence[Mapping[str, Any]], *,
    ffmpeg: str = "ffmpeg", timeout: float = 120.0, sample_rate: int = 48000,
    candidate: bool = False,
) -> dict[str, Any]:
    """Apply ordered, validated operations using single-threaded ffmpeg.

    Output is mono PCM16 WAV at sample_rate. Pitch preserves duration; rate is
    varispeed. See docs/ASSETS.md for the deliberately small operation schema.
    """
    root = _root(project_root)
    path = _source(root, source)
    digest = verify_sample_source(root, path)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or not 8000 <= sample_rate <= 192000:
        raise AssetError("sample_rate must be an integer from 8000 to 192000")
    filters, normalized = _filters(operations, sample_rate)
    _number(timeout, "timeout", minimum=0.001, maximum=86400)
    # Manifest keys are sorted on disk, so UUID iteration order does not tell
    # us which provenance is newest when processing leaves bytes unchanged.
    parents = (record for record in _read_manifest(root / ".balag-cache")["assets"].values()
               if record["sha256"] == digest and (root / record["path"]).resolve() == path)
    parent = max(parents, key=lambda record: record["created_at"], default=None)
    chain = [] if parent is None else parent["processing_chain"]
    chain = [*chain, {"tool": "ffmpeg", "operations": normalized,
                      "output": {"format": "wav", "codec": "pcm_s16le",
                                 "sample_rate": sample_rate, "channels": 1}}]
    with tempfile.TemporaryDirectory(prefix="balag-process-") as scratch:
        output = Path(scratch) / "processed.wav"
        argv = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1",
                "-protocol_whitelist", "file", "-i", str(path), "-map", "0:a:0", "-vn",
                "-af", ",".join(filters), "-ar", str(sample_rate), "-ac", "1", "-c:a", "pcm_s16le",
                "-threads", "1", "-map_metadata", "-1", "-fflags", "+bitexact",
                "-flags:a", "+bitexact", "-y", str(output)]
        # Shared runtime checks available memory, limits numeric threads, and
        # prefixes nice -n 10 before invoking ffmpeg. Never bypass for assets.
        runtime.run_audio(argv, timeout=timeout)
        output = _source(root, output)
        try:
            with wave.open(str(output), "rb") as audio:
                if (audio.getnchannels() != 1 or audio.getsampwidth() != 2
                        or audio.getframerate() != sample_rate or audio.getnframes() == 0):
                    raise AssetError("ffmpeg must produce nonempty mono PCM16 WAV audio")
        except (wave.Error, EOFError) as exc:
            raise AssetError("ffmpeg did not produce a supported PCM WAV file") from exc
        return _import(root, output, "candidate" if candidate else "sample", {
            "kind": "processed", "source": str(path), "source_sha256": digest,
            "source_asset_id": None if parent is None else parent["id"],
            "source_provenance": None if parent is None else parent["provenance"],
        }, chain)


def add_reference(project_root: Path, source: Path | str) -> dict[str, Any]:
    """Cache a local audio file as an analysis-only reference.

    References are general local audio files. balag does not fetch audio from
    URLs; obtain it with any tool you are entitled to use, then pass its path.
    """
    root = _root(project_root)
    if isinstance(source, str) and "://" in source:
        raise AssetError("References are local audio files; download it yourself, then pass its path")
    path = _source(root, Path(source))
    return _import(root, path, "reference", {"kind": "local", "source": str(path)})
