"""Web contract parity and portability without rendering or a browser."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from balag import assets, schemas
from balag.authoring import assemble_sections
from balag.errors import BalagError
from balag.project import load
from balag.web_bundle import export_web

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class WebTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def cli(self, *args, status=0):
        run = subprocess.run(
            [sys.executable, "-m", "balag.cli", *args, "--json"], capture_output=True, text=True
        )
        self.assertEqual(run.returncode, status, run.stderr or run.stdout[:500])
        return json.loads(run.stdout)

    def test_all_public_scores_and_goldens(self):
        directory = ROOT / "web/golden"
        projects = {p.parent.relative_to(EXAMPLES) for p in EXAMPLES.rglob("balag.toml")}
        self.assertEqual(
            projects, {p.relative_to(directory).with_suffix("") for p in directory.rglob("*.json")}
        )
        for name in sorted(projects):
            with self.subTest(name=name):
                project = load(EXAMPLES / name)
                score = json.loads(json.dumps(project.score()))
                bundle = export_web(project, score_only=True)
                self.assertEqual(
                    bundle, json.loads((directory / name.with_suffix(".json")).read_text())
                )
                self.assertEqual(bundle["content_hash"], score["project_hash"])
                for event, expected in zip(bundle["events"], score["events"], strict=True):
                    self.assertEqual({k: event[k] for k in expected}, expected)
                    at = Fraction(*event["at_q"]) + Fraction(*event["timing_offset_q"])
                    self.assertAlmostEqual(float(Fraction(*event["at_q"])), event["beat"])
                    self.assertAlmostEqual(
                        float(Fraction(*event["duration_q"])), event["duration_beats"]
                    )
                    if "onset_seconds" in expected:
                        self.assertEqual(
                            project.musical_time.seconds_at(at), expected["onset_seconds"]
                        )
                        self.assertEqual(event["gate"], expected["performed_gate_q"])

    def test_cli_schema_and_tempo(self):
        path = EXAMPLES / "performance-source15"
        schema = self.cli("schema", "web-bundle")
        self.assertEqual(schema, schemas.document("web-bundle"))
        self.assertEqual(schema, json.loads((ROOT / "web/bundle.schema.json").read_text()))
        bundle = self.cli("--project", path, "export", "web")
        score = self.cli("--project", path, "score")
        self.assertEqual([e["id"] for e in bundle["events"]], [e["id"] for e in score["events"]])
        self.assertEqual(
            bundle["time"]["knots"][1], {"at_q": [8, 1], "seconds_per_quarter": 1, "seconds": 6}
        )
        self.assertEqual(bundle["time"]["bar_start_q"][-1], [16, 1])
        lead = bundle["tracks"][0]
        self.assertTrue(any(len(v["attack"]["note_ids"]) > 1 for v in lead["voices"]))
        bundle["events"][0]["at_q"] = [0, 0]
        with self.assertRaises(BalagError):
            schemas.validate(bundle, "web-bundle")

    def test_sections_and_exact_legacy_thirds(self):
        config = dict(schema_version=1, bars=2, tempo=90, seed=1)
        patch = dict(
            id="tone",
            envelope={"attack": 0.01, "decay": 0.1},
            output="osc",
            nodes=[{"id": "osc", "op": "sine", "frequency": "$frequency"}],
        )
        section = dict(
            id="intro",
            name="Opening",
            bars=[1, 2],
            intent="Soft",
            patterns={"three": "x x x"},
            regions={"lead": [{"pattern": "three", "bars": [1, 2]}]},
        )
        files = assemble_sections(
            config, [patch], [{"id": "lead", "instrument": "tone"}], [section], metadata={}
        )
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        project = load(self.root)
        bundle = export_web(project)
        self.assertEqual(bundle["events"][4]["at_q"], [16, 3])
        self.assertEqual(bundle["events"][4]["duration_q"], [4, 3])
        expected = [{"id": "intro", "name": "Opening", "bars": [1, 2], "intent": "Soft"}]
        self.assertEqual(bundle["sections"], expected)
        (self.root / "context.json").unlink()
        self.assertEqual(export_web(project)["sections"], expected)
        (self.root / "context.json").write_text(
            json.dumps({"version": 1, "sections": expected * 2})
        )
        with self.assertRaises(BalagError):
            export_web(project)

    def test_assets_are_verified_and_publication_is_exclusive(self):
        shutil.copytree(EXAMPLES / "granular-controls-study", self.root, dirs_exist_ok=True)
        args = ("--project", self.root, "export", "web")
        self.assertFalse(self.cli(*args, status=2)["ok"])
        self.assertEqual(
            self.cli(*args, "--score-only")["assets"], {"owned-source": {"status": "unbound"}}
        )
        source = self.root / "private-name.wav"
        source.write_bytes(b"test sample bytes")
        record = assets.import_sample(self.root, source)
        path = next((self.root / "instruments").glob("*.toml"))
        path.write_text(path.read_text().replace("owned-source", record["id"]))
        project = load(self.root)
        output = self.root / "assets"
        bundle = export_web(project, asset_dir=output)
        self.assertNotIn(str(self.root), json.dumps(bundle))
        item = bundle["assets"][record["id"]]
        self.assertEqual(item["sha256"], record["sha256"])
        self.assertEqual((self.root / item["url"]).read_bytes(), source.read_bytes())
        with self.assertRaises(BalagError):
            export_web(project, asset_dir=output)
        assets.add_reference(self.root, source)
        with self.assertRaises(assets.ReferenceAudioError):
            export_web(project)

    def test_web_cli_guards_before_launch(self):
        args = ("--project", EXAMPLES / "techno", "render", "--backend", "web")
        for extra in (("--native-id", "bad"), ("--solo", "track:kick"), ("--bars", "4-1")):
            self.assertFalse(self.cli(*args, *extra, status=2)["ok"])
        self.assertFalse(self.cli("compare", "--backends", "unknown", status=2)["ok"])
