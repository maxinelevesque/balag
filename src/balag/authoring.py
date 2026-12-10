"""Materialized source authoring and canonical formatting, without an audio backend.

Sections are authoring partitions. Their output is the existing ordinary TOML
source contract; the renderer never executes a generator or follows includes.
"""

import copy
import ctypes
import errno
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import tomllib

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest, identifier, load


VERSION = "authoring-v1"
MAX_SOURCE_FILES = 256
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_METADATA_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
MAX_CONTEXT_BYTES = 512 * 1024
MAX_DEPTH = 64
MAX_NODES = 500_000
_BASE_FILES = ("balag.toml", "patterns.toml", "arrangement.toml")
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_FIRST_KEYS = ("schema_version", "id", "title", "tempo", "bars", "beats_per_bar", "sample_rate",
               "seed", "instrument", "pattern", "frequency", "gain_db", "pan", "output")


def _json_bytes(value):
    try:
        return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2,
                           allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise BalagError("Authoring metadata needs finite, bounded JSON-compatible values.") from None


def _plain(value, *, allow_none=False):
    """Bound before recursively copying/encoding caller-supplied primitive data."""
    count = 0

    def visit(item, depth):
        nonlocal count
        count += 1
        if depth > MAX_DEPTH or count > MAX_NODES:
            raise BalagError("Authoring data exceeds bounded nesting/node limits; use a smaller source.")
        if item is None and allow_none:
            return
        if type(item) in (str, bool):
            return
        if type(item) is int and item.bit_length() <= 256:
            return
        if type(item) is float and math.isfinite(item):
            return
        if type(item) is list:
            for child in item:
                visit(child, depth + 1)
            return
        if type(item) is dict and all(type(key) is str for key in item):
            for child in item.values():
                visit(child, depth + 1)
            return
        raise BalagError("Authoring source accepts only finite strings, numbers, booleans, arrays and tables.")

    visit(value, 0)


def _directory(path):
    """Reject symlink path components before bounded regular-file reads."""
    path = Path(path).absolute()
    current = Path(path.anchor)
    try:
        for component in path.parts[1:]:
            current /= component
            mode = current.lstat().st_mode
            if not stat.S_ISDIR(mode):
                raise BalagError("Authoring needs real directory paths; symlink directories are refused.")
        return Path(os.path.abspath(path))
    except OSError:
        raise BalagError("Cannot read an authoring directory; check its path and permissions.") from None


def _relative(name):
    if (not isinstance(name, str) or not name or len(name) > 512 or "\\" in name
            or re.match(r"^[A-Za-z]:", name) or any(ord(char) < 32 for char in name)):
        raise BalagError("Authoring file names must be bounded safe relative paths.")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in name.split("/")):
        raise BalagError("Authoring refuses absolute paths and path traversal.")
    return path


def _renderer_file(name):
    path = _relative(name)
    return name in _BASE_FILES or (
        len(path.parts) == 2 and path.parts[0] == "instruments" and path.suffix == ".toml"
    )


def _source_bytes(directory):
    root = _directory(directory)
    patches = _directory(root / "instruments")
    names = list(_BASE_FILES)
    try:
        with os.scandir(patches) as entries:
            for entry in entries:
                if entry.name.endswith(".toml"):
                    names.append("instruments/" + entry.name)
                    if len(names) > MAX_SOURCE_FILES:
                        raise BalagError("Authoring source exceeds 256 renderer files.")
    except OSError:
        raise BalagError("Cannot list the project's instrument source directory.") from None
    result = {}
    remaining = MAX_SOURCE_BYTES
    for name in sorted(names):
        _relative(name)
        if remaining <= 0:
            raise BalagError("Authoring renderer source exceeds the 8 MiB total limit.")
        raw = read_regular(root / name, remaining)
        remaining -= len(raw)
        result[name] = raw
    return root, result


def _text_sources(source_files):
    if (not isinstance(source_files, dict) or not 3 <= len(source_files) <= MAX_SOURCE_FILES + 8
            or any(not isinstance(name, str) for name in source_files)):
        raise BalagError("Authoring needs a complete bounded renderer source mapping.")
    result = {}
    size = 0
    for name, value in sorted(source_files.items()):
        if not _renderer_file(name):
            continue
        if isinstance(value, str):
            try:
                value = value.encode("utf-8")
            except UnicodeError:
                raise BalagError("Authoring source strings must be valid UTF-8 text.") from None
        if not isinstance(value, bytes):
            raise BalagError("Renderer source mappings need text or bytes values.")
        size += len(value)
        if size > MAX_SOURCE_BYTES:
            raise BalagError("Authoring renderer source exceeds the 8 MiB total limit.")
        result[name] = value
        if len(result) > MAX_SOURCE_FILES:
            raise BalagError("Authoring source exceeds 256 renderer files.")
    if not all(name in result for name in _BASE_FILES):
        raise BalagError("Authoring needs balag.toml, patterns.toml and arrangement.toml.")
    return result


def _toml(raw):
    try:
        data = tomllib.loads(raw.decode("utf-8"))
        _plain(data)
        return data
    except (tomllib.TOMLDecodeError, UnicodeError, ValueError, RecursionError):
        raise BalagError("Cannot read bounded source TOML; use valid finite primitive source values.") from None


def _write_files(directory, files):
    for name, value in sorted(files.items()):
        _relative(name)
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = value.encode("utf-8") if isinstance(value, str) else value
        with path.open("xb") as output:
            output.write(raw)


def _validated_project(files):
    with tempfile.TemporaryDirectory(prefix="balag-authoring-check-") as temporary:
        root = Path(temporary)
        _write_files(root, files)
        return load(root)


def _snapshot(files):
    config = _toml(files["balag.toml"])
    patterns = _toml(files["patterns.toml"])
    arrangement = _toml(files["arrangement.toml"])
    if set(arrangement) != {"tracks"}:
        raise BalagError("Arrangement source needs the ordinary tracks table only.")
    instruments = {}
    for name, raw in files.items():
        if name.startswith("instruments/"):
            patch = _toml(raw)
            patch_id = patch.get("id")
            identifier(patch_id, "instrument ID")
            if patch_id in instruments:
                raise BalagError("Authoring found duplicate instrument IDs.")
            instruments[patch_id] = patch
    return {"config": config, "instruments": instruments, "patterns": patterns,
            "tracks": arrangement["tracks"]}


def read_source(directory):
    """Return independent mutable config/instruments/patterns/tracks dictionaries.

    Values come directly from validated materialized TOMLs, retaining explicit
    defaults and exact pattern text. No composition metadata or generator runs.
    Instrument mappings are keyed by their declared ID; tracks include regions.
    """
    _root, files = _source_bytes(directory)
    snapshot = _snapshot(files)
    _validated_project(files)
    return snapshot


def _key(name):
    return name if _BARE_KEY.fullmatch(name) else json.dumps(name, ensure_ascii=False)


def _items(data):
    return [(key, data[key]) for key in sorted(
        data, key=lambda key: (_FIRST_KEYS.index(key) if key in _FIRST_KEYS else len(_FIRST_KEYS), key))]


def _inline(value, *, compact=False):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) in (int, float):
        return repr(value)
    if isinstance(value, list):
        return "[" + ("," if compact else ", ").join(
            _inline(child, compact=compact) for child in value) + "]"
    if isinstance(value, dict):
        equal, separator = ("=", ",") if compact else (" = ", ", ")
        body = separator.join(_key(key) + equal + _inline(child, compact=compact)
                              for key, child in _items(value))
        return ("{" + body + "}") if compact else ("{ " + body + " }")
    raise BalagError("Cannot encode this nonprimitive TOML source value.")


def _dump_toml(data, *, compact_notes=False):
    """Readable tables/array tables, retaining ordered DSP arrays exactly."""
    _plain(data)
    lines = []

    def table(item, path=(), header=None):
        if header is not None:
            if lines and lines[-1] != "":
                lines.append("")
            joined = ".".join(_key(key) for key in path)
            lines.append(f"[[{joined}]]" if header == "array" else f"[{joined}]")
        nested = []
        for key, value in _items(item):
            compact = compact_notes and key == 'notes'
            if isinstance(value, dict):
                nested.append((key, value, "table"))
            elif (isinstance(value, list) and value and all(isinstance(v, dict) for v in value)
                  and key != "regions" and not (compact_notes and key == 'notes')):
                nested.append((key, value, "array"))
            elif isinstance(value, list) and (key == "regions" or len(_inline(value, compact=compact)) > 100):
                lines.append(f"{_key(key)} = [")
                indent = '' if compact else '  '
                lines.extend(indent + _inline(child, compact=compact) + "," for child in value)
                lines.append("]")
            else:
                lines.append(f"{_key(key)} = {_inline(value, compact=compact)}")
        for key, value, kind in nested:
            if kind == "table":
                table(value, (*path, key), "table")
            else:
                for child in value:
                    table(child, (*path, key), "array")

    table(data)
    text = "\n".join(lines).rstrip() + "\n"
    try:
        if tomllib.loads(text) != data:
            raise BalagError("Canonical TOML did not round-trip the source values; output was refused.")
        text.encode("utf-8")
    except (tomllib.TOMLDecodeError, UnicodeError, ValueError, RecursionError):
        raise BalagError("Cannot canonically encode these source values as finite TOML.") from None
    return text


def _hashes(files):
    return {name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(files.items())}


def _same_project(before, after):
    return (before.identity == after.identity and before.config == after.config
            and before.instruments == after.instruments and before.patterns == after.patterns
            and before.tracks == after.tracks)


def make_manifest(source_files, *, form=None, windows=None, targets=None,
                  study_context_bindings=None, generator=None, provenance=None, metadata=None):
    """Bind literal renderer bytes and small descriptive metadata, without events.

    Friendly windows/targets/study_context_bindings arguments become the legacy
    technical_windows/technical_targets/study_context_files_sha256 keys. Extra
    expanded legacy metadata is accepted but not copied into this small manifest.
    """
    files = _text_sources(source_files)
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        raise BalagError("Composition metadata must be an object.")
    _plain(metadata, allow_none=True)
    config = _toml(files["balag.toml"])
    manifest = {"schema_version": 1, "version": "composition-manifest-v1"}
    defaults = {"title": "Untitled", "beats_per_bar": 4, "sample_rate": 48000}
    for key in ("title", "bars", "tempo", "beats_per_bar", "sample_rate", "seed"):
        if key in metadata or key in config or key in defaults:
            manifest[key] = copy.deepcopy(config.get(key, metadata.get(key, defaults.get(key))))
    manifest["form"] = copy.deepcopy(metadata.get("form", []) if form is None else form)
    manifest["technical_windows"] = copy.deepcopy(
        metadata.get("technical_windows", metadata.get("windows", {})) if windows is None else windows)
    manifest["technical_targets"] = copy.deepcopy(
        metadata.get("technical_targets", metadata.get("targets", {})) if targets is None else targets)
    bindings = (metadata.get("study_context_files_sha256", metadata.get("study_context_bindings", {}))
                if study_context_bindings is None else study_context_bindings)
    if not isinstance(bindings, dict):
        raise BalagError("Study context bindings must map safe relative paths to SHA256 hashes.")
    for name, sha in bindings.items():
        _relative(name)
        if not isinstance(sha, str) or not _HASH.fullmatch(sha):
            raise BalagError("Study context bindings require exact lowercase SHA256 hashes.")
    manifest["study_context_files_sha256"] = copy.deepcopy(bindings)
    manifest["generator"] = copy.deepcopy(metadata.get("generator", {}) if generator is None else generator)
    manifest["provenance"] = copy.deepcopy(metadata.get("provenance", {}) if provenance is None else provenance)
    for key in ("status", "intent", "limitations", "study_bindings", "baseline_composition_id",
                "original_composition_id", "headroom_reserve", "approved_reference"):
        if key in metadata:
            manifest[key] = copy.deepcopy(metadata[key])
    hashes = _hashes(files)
    manifest["renderer_source_files_sha256"] = hashes
    manifest["renderer_source_inventory_sha256"] = digest(hashes)
    if "context.json" in source_files:
        context = source_files["context.json"]
        if isinstance(context, str):
            context = context.encode("utf-8")
        if not isinstance(context, bytes) or len(context) > MAX_CONTEXT_BYTES:
            raise BalagError("Context sidecars must be bounded UTF-8 JSON text.")
        manifest["context_annotations_sha256"] = hashlib.sha256(context).hexdigest()
    _plain(manifest, allow_none=True)
    manifest["composition_id"] = digest(manifest)
    if len(_json_bytes(manifest)) > MAX_MANIFEST_BYTES:
        raise BalagError("Composition manifest exceeds 256 KiB; export expanded data separately.")
    return manifest


def _bar_range(value, last, label):
    if (not isinstance(value, list) or len(value) != 2
            or any(type(bar) is not int for bar in value)
            or not 1 <= value[0] <= value[1] <= last):
        raise BalagError(f"{label} needs inclusive [first, last] integer bars inside the project.")
    return value


def assemble_sections(config, instruments, track_settings, sections, *, metadata=None):
    """Assemble independent sections into a validated standard source text mapping.

    Region bars are absolute, sections may have gaps, and section ranges cannot
    overlap. Identical named patterns may be shared; conflicting definitions fail.
    Inputs are not mutated. A version-1 context sidecar records stable section IDs.
    Providing metadata also emits a compact composition.json, never an events array.
    """
    for value in (config, instruments, track_settings, sections):
        _plain(value)
    if not isinstance(config, dict) or type(config.get("bars")) is not int:
        raise BalagError("Section authoring requires a project config with integer bars.")
    if not isinstance(track_settings, list) or not 1 <= len(track_settings) <= 32:
        raise BalagError("Section authoring requires 1–32 ordinary track settings.")
    if not isinstance(sections, list) or not 1 <= len(sections) <= 256:
        raise BalagError("Section authoring requires 1–256 bounded authoring sections.")
    if metadata is not None and not isinstance(metadata, dict):
        raise BalagError("Section metadata must be an object.")
    metadata = copy.deepcopy(metadata) if metadata is not None else None
    tracks = copy.deepcopy(track_settings)
    by_track = {}
    for track in tracks:
        if not isinstance(track, dict) or "regions" in track:
            raise BalagError("Track settings must be ordinary track objects without regions.")
        track_id = identifier(track.get("id"), "track ID")
        if track_id in by_track:
            raise BalagError("Section authoring found duplicate track settings.")
        track["regions"] = []
        by_track[track_id] = track
    patches = {}
    if isinstance(instruments, dict):
        values = instruments.items()
    elif isinstance(instruments, list):
        values = [(patch.get("id") if isinstance(patch, dict) else None, patch) for patch in instruments]
    else:
        raise BalagError("Instruments must be an ID mapping or a list of ordinary instrument tables.")
    for patch_id, patch in values:
        identifier(patch_id, "instrument ID")
        if not isinstance(patch, dict) or patch.get("id") != patch_id or patch_id in patches:
            raise BalagError("Instrument mapping keys must match unique declared instrument IDs.")
        patches[patch_id] = copy.deepcopy(patch)
    section_ids = set()
    occupied_sections = set()
    patterns = {}
    annotations = {"version": 1, "sections": [], "aliases": {}, "relationships": [], "claims": []}
    ordered = []
    for section in sections:
        if (not isinstance(section, dict)
                or section.keys() - {"id", "bars", "patterns", "regions", "name", "intent"}
                or not {"id", "bars", "patterns", "regions"} <= section.keys()):
            raise BalagError("Each section needs id, bars, patterns and regions; optional name and intent are text.")
        section_id = identifier(section["id"], "section ID")
        if section_id in section_ids:
            raise BalagError("Authoring section IDs must be unique.")
        section_ids.add(section_id)
        bars = _bar_range(section["bars"], config["bars"], "Section")
        occupied = set(range(bars[0], bars[1] + 1))
        if occupied & occupied_sections:
            raise BalagError("Authoring section ranges overlap; partition sections or merge their data.")
        occupied_sections |= occupied
        if not isinstance(section["patterns"], dict) or not isinstance(section["regions"], dict):
            raise BalagError("Section patterns and track regions must be mappings.")
        for name, pattern in section["patterns"].items():
            identifier(name, "pattern ID")
            if not isinstance(pattern, str):
                raise BalagError("Section patterns must contain ordinary notation strings.")
            if name in patterns and patterns[name] != pattern:
                raise BalagError("Section pattern IDs conflict; rename the distinct pattern explicitly.")
            patterns[name] = pattern
        row = {"id": section_id, "name": section.get("name", section_id), "bars": list(bars)}
        if "intent" in section:
            row["intent"] = section["intent"]
        annotations["sections"].append(row)
        ordered.append(section)
    for section in sorted(ordered, key=lambda section: section["bars"]):
        for track_id, regions in section["regions"].items():
            if track_id not in by_track:
                raise BalagError("Section regions reference an unknown track; add its settings explicitly.")
            if not isinstance(regions, list):
                raise BalagError("Section track regions must be lists of ordinary region objects.")
            for region in regions:
                if not isinstance(region, dict):
                    raise BalagError("Section regions must be ordinary region objects.")
                bars = _bar_range(region.get("bars"), config["bars"], "Region")
                if not section["bars"][0] <= bars[0] <= bars[1] <= section["bars"][1]:
                    raise BalagError("Region bars fall outside their authoring section.")
                if region.get("pattern") not in patterns:
                    raise BalagError("Section region references an unknown pattern.")
                by_track[track_id]["regions"].append(copy.deepcopy(region))
    annotations["sections"].sort(key=lambda section: section["bars"])
    if metadata is not None:
        for key in ("aliases", "relationships", "claims"):
            if key in metadata:
                annotations[key] = copy.deepcopy(metadata[key])
    files = {"balag.toml": _dump_toml(copy.deepcopy(config)),
             "patterns.toml": _dump_toml({key: patterns[key] for key in sorted(patterns)}),
             "arrangement.toml": _dump_toml({"tracks": tracks})}
    files.update({f"instruments/{name}.toml": _dump_toml(patch) for name, patch in sorted(patches.items())})
    source = _text_sources(files)
    project = _validated_project(source)
    from .context import validate_annotations
    annotations = validate_annotations(annotations, project)
    context = _json_bytes(annotations)
    if len(context) > MAX_CONTEXT_BYTES:
        raise BalagError("Authoring context exceeds 512 KiB; keep expanded commentary separate.")
    files["context.json"] = context.decode("utf-8")
    if metadata is not None:
        manifest = make_manifest(files, form=metadata.get("form", annotations["sections"]), metadata=metadata)
        files["composition.json"] = _json_bytes(manifest).decode("utf-8")
    return files


def _publish_new(stage, output):
    """Linux atomic directory publication with RENAME_NOREPLACE, including races."""
    parent = _directory(output.parent)
    descriptor = None
    try:
        library = ctypes.CDLL(None, use_errno=True)
        rename = library.renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if rename(descriptor, os.fsencode(stage.name), descriptor, os.fsencode(output.name), 1):
            failure = ctypes.get_errno()
            if failure in (errno.EEXIST, errno.ENOTEMPTY):
                raise BalagError("Output already exists; choose a new directory. Nothing was overwritten.")
            raise BalagError("Cannot atomically publish source; choose a writable new directory on a supported filesystem.")
    except (AttributeError, OSError):
        raise BalagError("Atomic no-overwrite source publication requires Linux renameat2 support.") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def format_project(directory, output, *, compact_notes=False):
    """Canonically format into a NEW directory after verifying compiled equality.

    Existing composition metadata/notes are preserved under history/. A new small
    manifest binds the new TOML bytes; history never masquerades as current audio
    evidence. A separately hashed source-format.json records both text identities.
    """
    root, original = _source_bytes(directory)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output == root or output.is_relative_to(root):
        raise BalagError("Formatting needs a separate new destination outside the input project.")
    if os.path.lexists(output):
        raise BalagError("Output already exists; choose a new directory. Nothing was overwritten.")
    _snapshot(original)
    before = _validated_project(original)
    if type(compact_notes) is not bool:
        raise BalagError('compact_notes must be an explicit boolean.')
    formatted = {name: _dump_toml(_toml(raw), compact_notes=compact_notes)
                 for name, raw in original.items()}
    encoded = _text_sources(formatted)
    after = _validated_project(encoded)
    if not _same_project(before, after):
        raise BalagError("Formatting changed compiled Project data or identity; output was refused.")
    old_hashes, new_hashes = _hashes(original), _hashes(encoded)
    history = {}
    old_metadata = {}
    historical = {}
    for name in ("composition.json", "COMPOSITION.md"):
        path = root / name
        if not os.path.lexists(path):
            continue
        raw = read_regular(path, MAX_METADATA_BYTES)
        history["history/" + name] = raw
        historical[name] = {"path": "history/" + name, "sha256": hashlib.sha256(raw).hexdigest(),
                            "status": "historical; original text/source binding only"}
        if name == "composition.json":
            # Validate exactly the preserved bytes rather than rereading a mutable path.
            with tempfile.TemporaryDirectory(prefix="balag-authoring-metadata-") as temporary:
                copy_path = Path(temporary) / "composition.json"
                copy_path.write_bytes(raw)
                old_metadata = read_json(copy_path, MAX_METADATA_BYTES)
            old_cid = old_metadata.get("composition_id")
            historical[name]["composition_id"] = old_cid
            historical[name]["self_digest_status"] = (
                "matched" if old_cid == digest({key: value for key, value in old_metadata.items()
                                              if key != "composition_id"}) else "missing-or-stale")
            historical[name]["source_binding_status"] = (
                "matched" if old_metadata.get("renderer_source_files_sha256") == old_hashes else "missing-or-stale")
    annotations = root / "context.json"
    if os.path.lexists(annotations):
        context_raw = read_regular(annotations, MAX_CONTEXT_BYTES)
        with tempfile.TemporaryDirectory(prefix="balag-authoring-context-") as temporary:
            context_path = Path(temporary) / "context.json"
            context_path.write_bytes(context_raw)
            from .context import validate_annotations
            validate_annotations(read_json(context_path, MAX_CONTEXT_BYTES), after)
        formatted["context.json"] = context_raw
    provenance = {"operation": "canonical source formatting", "semantic_change": False,
                  "original_renderer_source_files_sha256": old_hashes,
                  "original_renderer_source_inventory_sha256": digest(old_hashes),
                  "historical_artifacts": historical}
    if old_metadata.get("generator"):
        provenance["historical_generator"] = old_metadata["generator"]
    manifest = make_manifest(formatted, metadata=old_metadata, provenance=provenance,
                             generator={"module": "balag.authoring", "operation": "format_project", "version": VERSION})
    formatted["composition.json"] = _json_bytes(manifest)
    formatted.update(history)
    notes = ["# Canonically formatted source", "",
             f"Current composition ID: `{manifest['composition_id']}`.", "",
             "The renderer TOML text has a new exact-byte binding. Compiled Project",
             "data and the existing Project identity are equal to the input; no audio",
             "was rendered or measured during formatting.", "",
             "Unchanged original metadata and author notes, when present, are preserved",
             "under history/. Their composition IDs and audio statements concern their",
             "original source bytes and are historical here.", ""]
    formatted["COMPOSITION.md"] = "\n".join(notes)
    from .context import music_identity
    receipt = {"schema_version": 1, "version": "source-format-v1", "status": "semantics-preserved",
               "project_hash_before": before.identity, "project_hash_after": after.identity,
               "music_id": music_identity(after), "semantic_change": False,
               "source_files_before_sha256": old_hashes, "source_files_after_sha256": new_hashes,
               "source_inventory_before_sha256": digest(old_hashes),
               "source_inventory_after_sha256": digest(new_hashes),
               "composition_id": manifest["composition_id"], "historical_artifacts": historical,
               "limitations": ["Formatting verifies source semantics, not an audio render or acoustic equivalence.",
                               "Sample caches and unrelated files are not copied."]}
    if compact_notes:
        receipt['note_table_style'] = 'compact-inline'
    receipt["format_id"] = digest(receipt)
    formatted["source-format.json"] = _json_bytes(receipt)
    stage = None
    try:
        stage = Path(tempfile.mkdtemp(prefix=".balag-format-", dir=output.parent))
        _write_files(stage, formatted)
        # Recheck actual staged bytes before the single atomic publication.
        if not _same_project(before, load(stage)):
            raise BalagError("Staged formatted source failed semantic verification; output was refused.")
        _publish_new(stage, output)
        stage = None
        return receipt
    except OSError:
        raise BalagError("Cannot write the new formatted project; check destination permissions.") from None
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
