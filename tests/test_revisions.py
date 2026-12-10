"""Local Git snapshots: no checkout, backend execution or numeric imports."""

import json
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

from balag.assets import add_reference, import_sample
from balag.comparison import compare_sources
from balag.errors import BalagError
from balag.revisions import materialize


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True, timeout=15
    ).stdout.strip()


def commit(root, message):
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=balag test",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        message,
    )
    return git(root, "rev-parse", "HEAD")


def project_fixture(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "balag.toml").write_text(
        "schema_version=1\ntempo=120\nbars=2\nseed=1\nsample_rate=16000\nmaster_gain_db=-6\n"
    )
    (root / "patterns.toml").write_text('beat="x ~ x ~"\n')
    (root / "arrangement.toml").write_text(
        '[[tracks]]\nid="bass"\ninstrument="tone"\n'
        'frequency=110\ngain_db=-12\n[[tracks.regions]]\nbars=[1,2]\npattern="beat"\n'
    )
    (root / "instruments").mkdir()
    (root / "instruments/tone.toml").write_text(
        'id="tone"\noutput="osc"\n'
        "[envelope]\nattack=0.002\ndecay=0.15\n"
        '[[nodes]]\nid="osc"\nop="sine"\nfrequency="$frequency"\n'
    )
    (root / ".gitignore").write_text(".balag-cache/\nrefs-cache/\n")


@unittest.skipUnless(shutil.which("git"), "needs local Git")
class RevisionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        git(self.root, "init", "-q")
        project_fixture(self.root)
        self.first = commit(self.root, "first")

    def test_history_and_dirty_worktree_compare_without_checkout_or_code_execution(self):
        (self.root / "patterns.toml").write_text('beat="x x x x"\n')
        (self.root / "untrusted.py").write_text('raise RuntimeError("must not execute history")')
        second = commit(self.root, "denser")
        (self.root / "balag.toml").write_text(
            (self.root / "balag.toml").read_text().replace("-6", "-3")
        )
        before = git(self.root, "status", "--porcelain")
        report = compare_sources(self.root, self.first, "WORKTREE")
        self.assertEqual(before, git(self.root, "status", "--porcelain"))
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), second)
        self.assertEqual(report["source_changes"]["patterns"]["modified"], ["beat"])
        self.assertEqual(report["source_changes"]["events"]["added"]["count"], 4)
        self.assertEqual(
            report["source_changes"]["config"]["master_gain_db"], {"before": -6, "after": -3}
        )
        self.assertEqual(report["sources"]["before"]["commit"], self.first)
        with materialize(self.root, self.first) as (project, source):
            temporary = project.root
            self.assertFalse((temporary / "untrusted.py").exists())
            self.assertNotEqual(
                source["snapshot_hash"], report["sources"]["after"]["snapshot_hash"]
            )
        self.assertFalse(temporary.exists())
        json.dumps(report, allow_nan=False)

    def test_nested_project_prefix_and_option_like_revision(self):
        nested = self.root / "songs/one"
        project_fixture(nested)
        current = commit(self.root, "nested")
        with materialize(nested, current) as (project, source):
            self.assertEqual(project.config["tempo"], 120)
            self.assertEqual(source["project_prefix"], "songs/one/")
            self.assertEqual(len(source["source_files"]), 4)
        with self.assertRaises(BalagError):
            with materialize(self.root, "--help"):
                self.fail("option was accepted as a revision")

    def test_symlink_sources_rejected_in_worktree_and_history(self):
        original = self.root / "patterns.toml"
        data = original.read_text()
        original.unlink()
        (self.root / "elsewhere.toml").write_text(data)
        original.symlink_to("elsewhere.toml")
        for revision in ("WORKTREE", commit(self.root, "symlink")):
            with self.subTest(revision=revision), self.assertRaisesRegex(BalagError, "regular"):
                with materialize(self.root, revision):
                    self.fail("symlink was accepted")

    def test_samples_restore_from_verified_pool_and_reference_cannot_substitute(self):
        source = self.root / "own.wav"
        with wave.open(str(source), "wb") as handle:
            handle.setparams((1, 2, 8000, 0, "NONE", "uncompressed"))
            handle.writeframes(struct.pack("<h", 1000) * 80)
        sample = import_sample(self.root, source)
        (self.root / "instruments/tone.toml").write_text(
            f'id="tone"\nsample="{sample["id"]}"\n[envelope]\nattack=0.001\ndecay=0.1\n'
        )
        revision = commit(self.root, "sample")
        with materialize(self.root, revision) as (project, provenance):
            self.assertEqual((project.root / sample["path"]).read_bytes(), source.read_bytes())
            self.assertEqual(provenance["samples"], {sample["id"]: sample["sha256"]})
        add_reference(self.root, source)
        with self.assertRaisesRegex(BalagError, "disqualified"):
            with materialize(self.root, revision):
                self.fail("a reference became sample material")

    def test_invalid_revision_and_missing_source_fail_actionably(self):
        for revision in ("does-not-exist", "HEAD~10"):
            with self.subTest(revision=revision), self.assertRaisesRegex(BalagError, "local Git"):
                compare_sources(self.root, revision, "WORKTREE")
        (self.root / "patterns.toml").unlink()
        with self.assertRaisesRegex(BalagError, "Missing source"):
            compare_sources(self.root, self.first, "WORKTREE")
