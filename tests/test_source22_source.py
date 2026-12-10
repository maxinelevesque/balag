"""Physical source/plan/refusal/CLI checks. No audio or numerical stack."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from balag.authoring import _dump_toml
from balag.errors import BalagError
from balag.project import load
from balag.source22 import default_instrument


@contextmanager
def source():
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'BALAG_SOURCE22_PREVIEW':'1'}):
        root = Path(folder)
        (root/'instruments').mkdir()
        (root/'balag.toml').write_text(_dump_toml({'schema_version':22,'tempo':120,'bars':4,'seed':1,'sample_rate':24000}))
        (root/'patterns.toml').write_text('rest = "~"\n')
        (root/'instruments/keys.toml').write_text(_dump_toml(default_instrument('keys')))
        track = {'id':'keys','instrument':'keys','gain_db':-12,'notes':[
            {'id':'a','pitch':'C4','at_q':[0,1],'duration_q':[2,1]},
            {'id':'b','pitch':'C4','at_q':[1,1],'duration_q':[2,1]},
            {'id':'c','pitch':'E4','at_q':[4,1],'duration_q':[1,1]}],
            'voicing':{'mode':'mechanical_keys','sympathetic_keys':[67],
                      'damper':[{'at_q':[0,1],'down':True},{'at_q':[6,1],'down':False}]}}
        (root/'arrangement.toml').write_text(_dump_toml({'tracks':[track]}))
        yield root, track


class PhysicalSourceTests(unittest.TestCase):
    def test_zero_touch_has_no_expected_force_attack_but_retains_key_counter(self):
        with source() as (root,track):
            candidate = deepcopy(track)
            candidate['notes'][0]['touch'] = 0
            (root/'arrangement.toml').write_text(_dump_toml({'tracks':[candidate]}))
            p = load(root)
            from balag.source22 import expected_attacks
            plan = p.performed()['keys'].mechanical
            self.assertEqual(expected_attacks(plan,24000,1),(.5013333333333333,2.))
            self.assertEqual(plan.updates[0].strike,1)
            self.assertFalse(p.events()[0].attack_expected)

    def test_public_default_schema_and_explicit_disable_refusal(self):
        with source() as (root,_):
            from balag.schemas import catalog
            self.assertIn('instrument-v22',catalog())
            p = load(root)
            self.assertEqual(p.performed()['keys'].mechanical.keys,(60,64,67))
            self.assertEqual(p.score()['performance']['tracks']['keys']['mechanical']['planned_server_nodes'],1)
            with patch.dict(os.environ, {'BALAG_SOURCE22_PREVIEW':'0'}):
                self.assertIn('project-v22',catalog())
                load(root)
            with patch('balag.source22.ENABLED',False):
                self.assertNotIn('project-v22',catalog())
                with self.assertRaises(BalagError):
                    load(root)

    def test_events_distinguish_key_gates_from_bank_lifetime_and_context(self):
        with source() as (root,_):
            p = load(root)
            events = p.events()
            self.assertEqual({e.voice_id for e in events},{'bank:keys'})
            self.assertTrue(all(e.voice_onset_seconds == 0 and e.connection == 'mechanical_key' for e in events))
            self.assertEqual(events[0].voice_gate_off_seconds,1.)
            from balag.source22 import note_rows
            rows = list(note_rows(p,[2,2],{'keys'},include_derived=True))
            self.assertEqual(len(rows),3)
            self.assertTrue(all(r['bank_stop_seconds']==8 and r['estimated_end_seconds']==8 for r in rows))
            self.assertEqual(rows[0]['overlap'],'shared_bank_history')

    def test_typed_geometry_rate_and_lifetime_refusals(self):
        with source() as (root,track):
            original = default_instrument('keys')
            for key,value in [('pickup_gap_m',0),('tine_mass_kg',-1),('released_t60_seconds',20),('output_volts_per_fs',0)]:
                candidate = deepcopy(original)
                candidate['mechanical'][key] = value
                (root/'instruments/keys.toml').write_text(_dump_toml(candidate))
                with self.subTest(key=key),self.assertRaises(BalagError):
                    load(root)
            (root/'instruments/keys.toml').write_text(_dump_toml(original))
            for kind,value in [('voicing',{'mode':'mono'}),('continuous_parameters',{'bogus':[[1,0],[2,1]]})]:
                candidate = deepcopy(track)
                candidate[kind] = value
                (root/'arrangement.toml').write_text(_dump_toml({'tracks':[candidate]}))
                with self.subTest(kind=kind),self.assertRaises(BalagError):
                    load(root)

    def test_block_collisions_and_per_note_gain_refuse_before_dispatch(self):
        with source() as (root,track):
            for mutate in ('gain','collision'):
                candidate = deepcopy(track)
                if mutate == 'gain':
                    candidate['notes'][0]['gain_db'] = 1
                else:
                    candidate['notes'][1]['at_q'] = [1,1000]
                (root/'arrangement.toml').write_text(_dump_toml({'tracks':[candidate]}))
                with self.subTest(mutate=mutate),self.assertRaises(BalagError):
                    load(root)

    def test_actual_cli_context_and_score_are_pure_and_require_exact_native_model(self):
        with source() as (root,_):
            from balag.job_native import models
            self.assertEqual(models(load(root)),['tine_bank_v1'])
            script = """import json,sys
from balag.project import load
p=load(sys.argv[1]);p.score()
assert not any(n in sys.modules for n in ('numpy','scipy','soundfile','supriya','modal'))
print(json.dumps({'keys':list(p.performed()['keys'].mechanical.keys)}))
"""
            r = subprocess.run([sys.executable,'-c',script,str(root)],capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(r.stdout),{'keys':[60,64,67]})
            cli = subprocess.run([sys.executable,'-m','balag.cli','--project',str(root),
                                  'context','--bars','1-2','--detail','notes','--json'],
                                  capture_output=True,text=True,check=True)
            self.assertIn('mechanical_key',cli.stdout)
