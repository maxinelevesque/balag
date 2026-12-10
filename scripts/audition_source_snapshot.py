"""Bounded read-only intended-source recovery at an explicit Git commit."""

import hashlib
from pathlib import Path
import subprocess

from scripts.expanded_transport import MAX_SOURCE_BYTES, extract_source

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = {
    "integration": ("granular-own-piano-source", "synthesis-integration-study-v1"),
    "integration-revision": ("granular-own-piano-source", "synthesis-integration-study-v1", "synthesis-integration-study-v2"),
    "production": ("depth-palette-study", "ducking-harmony-study", "depth-lead-study", "depth-lead-dry-study"),
    "granular": ("granular-own-piano-source", "granular-palette-study", "granular-lead-study", "granular-filigree-study", "gold-the-distance", "gold-soft-entry"),
    "waveform": ("waveform-palette-study", "waveform-lead-study", "waveform-filigree-study", "gold-the-distance", "gold-soft-entry"),
    "expression": ("expression-controls-study", "expression-phrase-study", "gold-the-distance"),
    "operator": (
        "operator-palette-study",
        "operator-lead-study",
        "operator-filigree-study",
        "gold-the-distance",
        "gold-soft-entry",
    ),
    "resonance": (
        "resonant-palette-study",
        "resonant-rhythm-study",
        "resonant-filigree-study",
        "gold-soft-entry",
    ),
}


def materialize(commit, kind, output):
    if (
        kind not in PROJECTS
        or len(commit) != 40
        or any(c not in "abcdef0123456789" for c in commit)
    ):
        raise ValueError("Expected a known audition kind and exact source commit")
    command = [
        "git",
        "archive",
        "--format=tar.gz",
        commit,
        *["examples/" + p for p in PROJECTS[kind]],
        *(["experiments/synthesis-phase7-v1/targets-v1.json", "experiments/synthesis-phase7-v1/engineering-targets-v1.json"] if kind.startswith("integration") else []),
        *(["src/balag/resampling.py"] if kind == "granular" or kind.startswith("integration") else []),
        *(["src/balag/render14.py", "src/balag/depth14.py", "src/balag/production14.py"] if kind=="production" or kind.startswith("integration") else []),
    ]
    process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    data = bytearray()
    try:
        while block := process.stdout.read(1024 * 1024):
            data.extend(block)
            if len(data) > MAX_SOURCE_BYTES:
                raise ValueError("Intended audition source exceeds its bound")
        if process.wait(timeout=30) or not data:
            raise ValueError(
                "Exact intended Git source unavailable; fetch the commit, never fall back to HEAD"
            )
    finally:
        process.stdout.close()
        if process.poll() is None:
            process.kill()
            process.wait()
    output = Path(output)
    output.mkdir()
    extract_source(bytes(data), output)
    return {
        "commit": commit,
        "archive_sha256": hashlib.sha256(data).hexdigest(),
        "projects": list(PROJECTS[kind]),
        "scope": "Read-only pinned intended source; current working-tree edits are ignored",
    }
