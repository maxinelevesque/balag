"""Catalog provenance and lightweight authoring behavior, without DSP."""

import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from balag import patch_catalog
from balag.cli import dispatch, parser
from balag.errors import BalagError

ROOT = Path(__file__).resolve().parents[1]


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.


class PatchCatalogTests(unittest.TestCase):
    def test_all_families_have_literal_provenance_and_explicit_bindings(self):
        rows = patch_catalog.summaries()["entries"]
        self.assertEqual(len(rows), 23)
        self.assertEqual({r["family"] for r in rows}, set(patch_catalog.FAMILIES))
        for row in rows:
            entry = patch_catalog.inspect(row["id"])
            self.assertTrue((ROOT / entry["source"]["path"]).is_file())
            self.assertEqual(
                hashlib.sha256((ROOT / entry["source"]["path"]).read_bytes()).hexdigest(),
                entry["source"]["sha256"],
            )
            if RESEARCH:  # Evidence records stay in the private research tree.
                self.assertTrue((ROOT / entry["verification"]["evidence"]).is_file())
            if row["family"] == "granular":
                self.assertEqual(entry["requires_binding"][0]["field"], "granular.sample")
        self.assertTrue(patch_catalog.inspect("fx-duck")["requires_binding"])
        self.assertFalse(patch_catalog.inspect("operator-bell")["requires_binding"])

    def test_cli_works_without_project_and_filters_without_audio_imports(self):
        args = parser().parse_args(
            ["--project", "/does-not-exist", "patches", "list", "--family", "operator", "--json"]
        )
        self.assertEqual(len(dispatch(args)["entries"]), 4)
        self.assertEqual(
            dispatch(parser().parse_args(["patches", "show", "fx-room"]))["kind"],
            "processing-chain",
        )
        script = "from balag.cli import dispatch,parser; import sys; dispatch(parser().parse_args(['patches','show','grains-cloud'])); assert not any(n in sys.modules for n in ('numpy','scipy','supriya','soundfile'))"
        subprocess.run([sys.executable, "-c", script], check=True, capture_output=True)
        with self.assertRaises(BalagError):
            patch_catalog.inspect("unknown-patch")

    def test_mutation_does_not_change_catalog_and_corruption_rejects(self):
        value = patch_catalog.inspect("operator-bell")
        value["declaration"].clear()
        self.assertTrue(patch_catalog.inspect("operator-bell")["declaration"])
        original = patch_catalog._catalog()
        broken = copy.deepcopy(original)
        broken["entries"][0]["declaration"].clear()

        class Fake:
            def joinpath(self, path):
                return self

            def read_bytes(self):
                return json.dumps(broken).encode()

        with patch.object(patch_catalog, "files", return_value=Fake()):
            with self.assertRaisesRegex(BalagError, "identity"):
                patch_catalog.summaries()

    def test_catalog_regenerates_from_pinned_source(self):
        # The remote compatibility worker receives a Git archive, without .git.
        # Exercise the generator's pinned-Git check in a tiny independent repo;
        # the preceding test checks actual bundled source bytes in either setup.
        from scripts import build_patch_catalog as generator

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for example in {row[2] for row in generator.SPECS}:
                shutil.copytree(
                    ROOT / "examples" / example,
                    root / "examples" / example,
                    ignore=shutil.ignore_patterns(".balag-cache"),
                )
            for args in (
                ["init", "-q"],
                ["add", "examples"],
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
                subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
            commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, text=True
            ).strip()
            gate = root / "experiments/synthesis-phase6-v1/acceptance-ci.json"
            gate.parent.mkdir(parents=True)
            gate.write_text(json.dumps({"status": "success", "accepted_source_commit": commit}))
            with patch.object(generator, "ACCEPTED", {i: commit for i in range(1, 6)}):
                value = generator.build(root)
                self.assertEqual(
                    {row["id"]: row["declaration_id"] for row in value["entries"]},
                    {
                        row["id"]: row["declaration_id"]
                        for row in patch_catalog._catalog()["entries"]
                    },
                )
                path = root / "examples/operator-palette-study/instruments/bell.toml"
                path.write_text(path.read_text() + "\n# edited after pinned commit\n")
                with self.assertRaisesRegex(ValueError, "differs from its exact"):
                    generator.build(root)
