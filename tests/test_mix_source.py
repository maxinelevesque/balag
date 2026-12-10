"""Source v2 and effect validation without numerical/audio imports."""
import copy
import tempfile
import unittest
from pathlib import Path

from balag.errors import BalagError
from balag.mix import validate_master_effects
from balag.project import load
from balag.schemas import document, validate
from test_revisions import project_fixture


class MixSourceTests(unittest.TestCase):
    def test_v1_identity_is_unchanged_and_v2_is_explicit(self):
        root = Path(__file__).resolve().parents[1] / 'examples/techno'
        project = load(root)
        self.assertEqual(project.identity, '4ca42fffe7abf64adef40aa79c3c610c7564967e25f8068cbe5a2b8fc27cec50')
        self.assertNotIn('master_effects', project.config)
        config = copy.deepcopy(project.config)
        config['master_effects'] = []
        with self.assertRaises(BalagError):
            validate(config, 'project')
        config['schema_version'] = 2
        validate(config, 'project-v2')
        self.assertEqual(document('project-v2')['$id'], 'urn:balag:schema:project:2')

    def test_v2_compiles_canonical_effects_without_changing_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_fixture(root)
            before = load(root)
            path = root / 'balag.toml'
            path.write_text(path.read_text().replace('schema_version=1', 'schema_version=2') +
                '\n[[master_effects]]\nid="rumble"\nop="highpass"\nfrequency=25\n'
                '\n[[master_effects]]\nid="body"\nop="saturate"\ndrive_db=6\n')
            after = load(root)
            self.assertEqual(after.events(), before.events())
            self.assertEqual(after.config['master_effects'][1],
                             {'id':'body','op':'saturate','drive_db':6.0,'output_gain_db':0.0})
            self.assertNotEqual(after.identity, before.identity)

    def test_effect_structure_and_numeric_bounds(self):
        valid = [{'id':'cut','op':'lowpass','frequency':3000},
                 {'id':'shape','op':'saturate','drive_db':12,'output_gain_db':-3}]
        self.assertEqual(validate_master_effects(valid, 16000), valid)
        invalid = [None, {}, valid * 5, [{'id':'x','op':'raw','body':'anything'}],
                   [{'id':'x','op':'lowpass','frequency':8000}],
                   [{'id':'x','op':'highpass','frequency':True}],
                   [{'id':'x','op':'lowpass','frequency':float('nan')}],
                   [{'id':'x','op':'saturate','drive_db':-1}],
                   [{'id':'x','op':'saturate','output_gain_db':float('inf')}],
                   [{'id':'x','op':'saturate','unknown':0}],
                   [{'id':'x','op':'saturate'}] * 2,
                   [{'id':'not valid','op':'saturate'}]]
        for effects in invalid:
            with self.subTest(effects=effects), self.assertRaises(BalagError):
                validate_master_effects(effects, 16000)
        for rate in (True, 16000.0, 0):
            with self.subTest(rate=rate), self.assertRaises(BalagError):
                validate_master_effects([], rate)

    def test_v2_schema_rejects_unknown_fields_and_semantic_nyquist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_fixture(root)
            path = root/'balag.toml'
            path.write_text(path.read_text().replace('schema_version=1','schema_version=2') +
                            '\n[[master_effects]]\nid="cut"\nop="lowpass"\nfrequency=9000\n')
            with self.assertRaisesRegex(BalagError,'Nyquist'):
                load(root)
            path.write_text(path.read_text().replace('frequency=9000','frequency=3000\nraw_filter="no"'))
            with self.assertRaises(BalagError):
                load(root)
