"""Render committed musical source without checking out or executing repository code."""

import hashlib
import json
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .errors import BalagError
from .project import digest, load

MAX_SOURCE_FILES = 256
MAX_SOURCE_BYTES = 8 * 1024 * 1024


def _git(root, *args, binary=False):
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BalagError(
            "Cannot read local Git history; install git and use a repository project."
        ) from exc
    if result.returncode:
        raise BalagError(
            "Cannot resolve the local Git revision/project. Use an existing commit or WORKTREE; "
            "no checkout or network fetch is performed."
        )
    return result.stdout if binary else result.stdout.decode().strip()


def _musical_file(path):
    path = PurePosixPath(path)
    return path.as_posix() in ("balag.toml", "patterns.toml", "arrangement.toml") or (
        len(path.parts) == 2 and path.parts[0] == "instruments" and path.suffix == ".toml"
    )


def _read_sources(root, revision):
    root = Path(root).resolve()
    if revision == "WORKTREE":
        paths = [root / name for name in ("balag.toml", "patterns.toml", "arrangement.toml")]
        paths += sorted((root / "instruments").glob("*.toml"))
        sources = {}
        total = 0
        for path in paths:
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise BalagError(
                    "Revision snapshots require regular source files inside the project."
                )
            if not path.is_file():
                raise BalagError(
                    f"Missing source {path.name}; use a valid balag project directory."
                )
            total += path.stat().st_size
            if len(sources) >= MAX_SOURCE_FILES or total > MAX_SOURCE_BYTES:
                raise BalagError("Revision musical source exceeds 256 files or 8 MiB.")
            sources[path.relative_to(root).as_posix()] = path.read_bytes()
        return sources, {"revision": "WORKTREE", "commit": None}
    commit = _git(root, "rev-parse", "--verify", "--end-of-options", str(revision) + "^{commit}")
    prefix = _git(root, "rev-parse", "--show-prefix")
    raw = _git(root, "ls-tree", "-r", "-z", "--full-tree", commit, "--", prefix or ".", binary=True)
    sources, total = {}, 0
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        meta, raw_name = entry.split(b"\t", 1)
        mode, kind, object_id = meta.decode().split()
        name = raw_name.decode()
        if not name.startswith(prefix):
            continue
        relative = name[len(prefix) :]
        if not _musical_file(relative):
            continue
        if kind != "blob" or mode not in ("100644", "100755"):
            raise BalagError(
                f"Revision source {relative} is not a regular file; symlinks are not followed."
            )
        size = int(_git(root, "cat-file", "-s", object_id))
        total += size
        if len(sources) >= MAX_SOURCE_FILES or total > MAX_SOURCE_BYTES:
            raise BalagError("Revision musical source exceeds 256 files or 8 MiB.")
        sources[relative] = _git(root, "cat-file", "blob", object_id, binary=True)
    if not all(name in sources for name in ("balag.toml", "patterns.toml", "arrangement.toml")):
        raise BalagError(
            "Revision has no complete balag source at this project path. "
            "Use --project for its directory within the repository."
        )
    return sources, {"revision": revision, "commit": commit, "project_prefix": prefix}


@contextmanager
def materialize(root, revision):
    """Musical source only; sample bytes come from the verified local sample pool."""
    from .assets import load_asset

    root = Path(root).resolve()
    sources, provenance = _read_sources(root, revision)
    source_hashes = {name: hashlib.sha256(data).hexdigest() for name, data in sources.items()}
    with tempfile.TemporaryDirectory(prefix="balag-revision-") as tmp:
        target = Path(tmp)
        for name, data in sources.items():
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        project = load(target)
        samples, records = {}, {}
        for patch in project.instruments.values():
            if "sample" not in patch:
                continue
            try:
                record = load_asset(root, patch["sample"])
            except (OSError, ValueError) as exc:
                raise BalagError(
                    "Revision sample is unavailable or disqualified. Restore its original "
                    "sample cache and manifest; reference audio cannot substitute for it."
                ) from exc
            if record["kind"] != "sample":
                raise BalagError(
                    "Revision instrument must use a promoted sample, not a candidate/reference."
                )
            source = root / record["path"]
            destination = target / record["path"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            samples[record["id"]], records[record["id"]] = record["sha256"], record
        if records:
            (target / ".balag-cache/manifest.json").write_text(
                json.dumps({"version": 1, "assets": records})
            )
        provenance.update(
            {
                "project_hash": project.identity,
                "source_files": source_hashes,
                "samples": samples,
                "snapshot_hash": digest({"files": source_hashes, "samples": samples}),
            }
        )
        yield project, provenance


def source_changes(before, after, maximum_addresses=256):
    """Stable ID and score-event differences; no audio or numerical imports."""
    configs = {
        k: {"before": before.config.get(k), "after": after.config.get(k)}
        for k in sorted(before.config.keys() | after.config.keys())
        if before.config.get(k) != after.config.get(k)
    }
    objects = {}
    for category, left, right in (
        ("tracks", {t["id"]: t for t in before.tracks}, {t["id"]: t for t in after.tracks}),
        ("patterns", before.patterns, after.patterns),
        ("instruments", before.instruments, after.instruments),
    ):
        objects[category] = {
            "added": sorted(right.keys() - left.keys()),
            "removed": sorted(left.keys() - right.keys()),
            "modified": sorted(k for k in left.keys() & right.keys() if left[k] != right[k]),
        }
    if max(before.config.get('schema_version', 1), after.config.get('schema_version', 1)) >= 6:
        left = {bus['id']: bus for bus in before.config.get('buses', [])}
        right = {bus['id']: bus for bus in after.config.get('buses', [])}
        objects['buses'] = {
            'added': sorted(right.keys() - left.keys()),
            'removed': sorted(left.keys() - right.keys()),
            'modified': sorted(k for k in left.keys() & right.keys() if left[k] != right[k]),
        }
    old, new = ({e.id: e for e in p.events()} for p in (before, after))
    ids = {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "modified": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
    }
    return {
        "config": configs,
        **objects,
        "events": {
            k: {
                "count": len(value),
                "addresses": value[:maximum_addresses],
                "truncated": len(value) > maximum_addresses,
            }
            for k, value in ids.items()
        },
    }
