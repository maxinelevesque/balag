"""Replay intended sources from the receipt commit, even after working-tree edits."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import audition_source_snapshot as snapshots

ROOT = Path(__file__).resolve().parents[1]


class AuditionSnapshotSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repository = self.root / "repo"
        self.repository.mkdir()
        for name in snapshots.PROJECTS["resonance"]:
            shutil.copytree(
                ROOT / "examples/resonant-controls-study", self.repository / "examples" / name
            )
        for args in (
            ["init", "-q"],
            ["add", "."],
            [
                "-c",
                "user.name=fixture",
                "-c",
                "user.email=fixture@localhost",
                "commit",
                "-qm",
                "fixture",
            ],
        ):
            subprocess.run(["git", *args], cwd=self.repository, check=True, capture_output=True)
        self.commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.repository, text=True
        ).strip()

    def test_exact_commit_ignores_later_source_edits_and_repeats_archive_identity(self):
        path = self.repository / "examples/resonant-rhythm-study/patterns.toml"
        original = path.read_bytes()
        path.write_bytes(original.replace(b"A4", b"G4"))
        self.assertNotEqual(path.read_bytes(), original)
        with patch.object(snapshots, "ROOT", self.repository):
            first = snapshots.materialize(self.commit, "resonance", self.root / "first")
            second = snapshots.materialize(self.commit, "resonance", self.root / "second")
        self.assertEqual(
            (self.root / "first/examples/resonant-rhythm-study/patterns.toml").read_bytes(),
            original,
        )
        self.assertEqual(first, second)

    def test_missing_commit_never_silently_uses_head(self):
        with patch.object(snapshots, "ROOT", self.repository):
            with self.assertRaisesRegex(ValueError, "never fall back"):
                snapshots.materialize("0" * 40, "resonance", self.root / "missing")
            with self.assertRaisesRegex(ValueError, "exact source commit"):
                snapshots.materialize("HEAD", "resonance", self.root / "head")
        self.assertFalse((self.root / "missing").exists())
