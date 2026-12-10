import shutil
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from balag.errors import BalagError
from balag.notation import midi, parse
from balag.project import load

ROOT = Path(__file__).resolve().parents[1]


class SourceTests(unittest.TestCase):
    def test_nested_subdivision(self):
        events = parse("x ~ [C2 D2] x*2")
        self.assertEqual([x.offset for x in events],
                         [Fraction(0), Fraction(1, 2), Fraction(5, 8), Fraction(3, 4), Fraction(7, 8)])
        self.assertEqual(midi("C2"), 36)
        self.assertEqual(midi("Eb3"), 51)

    def test_bad_notation(self):
        for pattern in ("", "[]", "[x", "x]", "x*0", "C20", "x*99", "x , x"):
            with self.subTest(pattern=pattern), self.assertRaises(BalagError):
                parse(pattern)

    def test_seeded_score_and_addresses(self):
        p = load(ROOT / "examples/techno")
        self.assertEqual(p.config["bars"], 32)
        self.assertEqual(len(p.events()), 996)
        self.assertEqual(p.score(), load(ROOT / "examples/techno").score())
        self.assertEqual(len({e.id for e in p.events()}), len(p.events()))
        self.assertEqual([e.beat for e in p.events() if e.track == "kick"][:4], [0, 1, 2, 3])

    def test_overlap_and_graph_references_fail_before_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / "examples/techno", root, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".balag-cache", "refs-cache"))
            path = root / "arrangement.toml"
            path.write_text(path.read_text().replace('bars = [1, 32], pattern = "four"',
                            'bars = [1, 32], pattern = "four"}, {bars = [2, 3], pattern = "four"'))
            with self.assertRaises(BalagError):
                load(root)
            shutil.copyfile(ROOT / "examples/techno/arrangement.toml", path)
            path = root / "instruments/bass.toml"
            path.write_text(path.read_text().replace('input = "osc"', 'input = "missing"'))
            with self.assertRaises(BalagError):
                load(root)

    def test_template_matches_example(self):
        for path in (ROOT / "examples/techno").rglob("*.toml"):
            if '.balag-cache' in path.parts or 'refs-cache' in path.parts:
                continue
            self.assertEqual(path.read_bytes(),
                             (ROOT / "src/balag/template" / path.relative_to(ROOT / "examples/techno")).read_bytes())
