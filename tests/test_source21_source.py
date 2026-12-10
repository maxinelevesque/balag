"""Preview source/inspection/cache contracts only; no local DSP."""
import copy
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from balag import source15
from balag.authoring import _dump_toml,read_source
from balag.backends.performance15 import validate_raw_plan
from balag.errors import BalagError
from balag.project import load
from balag.schemas import document,catalog

ROOT = Path(__file__).resolve().parents[1]
POLICY = {'mode':'mono','priority':'high','retrigger':'legato','repeat':'continue',
          'connect_touching':False,'portamento':'fingered','portamento_seconds':0.1,
          'release_limit_seconds':0.4}


class Source21Tests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)/'source'
        shutil.copytree(ROOT/'examples/performance-source15',self.root)
        self.data = read_source(self.root)
        self.data['config']['schema_version'] = 21
        for track in self.data['tracks']:
            track['phrases'] = []
        lead = self.data['tracks'][0]
        lead['voicing'] = dict(POLICY)
        lead['notes'] = [{'id':name,'pitch':pitch,'at_q':[at,1],'duration_q':[gate,1]}
            for name,pitch,at,gate in [('high','C5',0,4),('low','C4',1,2),('answer','D5',4,1)]]
        context = patch.dict(os.environ,{'BALAG_SOURCE21_PREVIEW':'1'})
        context.start()
        self.addCleanup(context.stop)

    def write(self):
        (self.root/'balag.toml').write_text(_dump_toml(self.data['config']))
        (self.root/'arrangement.toml').write_text(_dump_toml({'tracks':self.data['tracks']}))

    def test_public_source21_catalog_and_legacy_field_rejection(self):
        self.write()
        self.assertEqual(document('project-v21')['properties']['schema_version']['const'],21)
        with patch.dict(os.environ,{'BALAG_SOURCE21_PREVIEW':'0'}):
            load(self.root)
        self.assertTrue({'project-v21','arrangement-v21','instrument-v21'}<=set(catalog()))
        with patch('balag.source21.ENABLED',False),self.assertRaisesRegex(BalagError,'Unsupported'):
            load(self.root)
        self.data['config']['schema_version']=24
        self.write()
        with self.assertRaisesRegex(BalagError,'Unsupported'):
            load(self.root)
        self.data['config']['schema_version'] = 20
        self.write()
        with self.assertRaisesRegex(BalagError,'voicing'):
            load(self.root)

    def test_masked_written_notes_and_real_ownership_are_separate(self):
        self.write()
        project = load(self.root)
        events = {e.id:e for e in project.events() if e.track == 'lead'}
        masked = events['track:lead/note:low']
        self.assertEqual(masked.allocation,'masked')
        self.assertIsNone(masked.voice_id)
        self.assertEqual(masked.sounding_slices,())
        self.assertFalse(masked.attack_expected)
        rows = list(source15.context_rows(project,[1,4],['lead'],True))
        self.assertEqual(len(rows),3)
        row = next(r for r in rows if r['source_ref'] == masked.id)
        self.assertEqual(row['allocation'],'masked')
        self.assertIn('no sounding voice',row['estimate'])
        summary = source15.summary(project)['tracks']['lead']['connected']
        self.assertEqual(summary['fully_masked_notes'],1)
        self.assertEqual(summary['planned_maximum_nodes'],1)

    def test_policy_changes_cache_execution_but_preserves_notes(self):
        self.write()
        high = load(self.root).performed()['lead']
        self.data['tracks'][0]['voicing']['priority'] = 'low'
        self.write()
        low = load(self.root).performed()['lead']
        self.assertNotEqual(high.execution_identity,low.execution_identity)
        self.assertEqual(high.original.notes,low.original.notes)
        self.assertNotEqual(high.connected.sounding,low.connected.sounding)

    def test_plan_binding_and_node_lifetimes(self):
        self.write()
        project = load(self.root)
        track = project.tracks[0]
        plan = project.performed()['lead']
        self.assertGreaterEqual(validate_raw_plan(project,track,project.instruments['lead'],plan),0)
        for a,b in zip(plan.connected.voices,plan.connected.voices[1:]):
            self.assertLessEqual(a.stop_seconds,b.attack.onset_seconds)
        changed = copy.deepcopy(track)
        changed['voicing']['priority'] = 'low'
        with self.assertRaisesRegex(BalagError,'ownership'):
            validate_raw_plan(project,changed,project.instruments['lead'],plan)

    def test_unallocated_source21_retains_independent_performance(self):
        self.data['tracks'][0].pop('voicing')
        self.write()
        new = load(self.root).performed()
        self.data['config']['schema_version'] = 20
        self.write()
        old = load(self.root).performed()
        for key in new:
            self.assertEqual(new[key].execution_identity,old[key].execution_identity)

    def test_poly_source_exposes_budget_pedal_and_masked_keys(self):
        lead=self.data['tracks'][0]
        lead['voicing']={'mode':'poly','max_voices':2,'steal':'released-first-oldest',
            'release_limit_seconds':0.4,'damper':[{'at_q':[0,1],'down':True},
                {'at_q':[4,1],'down':False}]}
        lead['notes']=[{'id':name,'pitch':pitch,'at_q':[0,1],'duration_q':[1,1]}
            for name,pitch in [('a','C4'),('b','E4'),('c','G4')]]
        self.write()
        project=load(self.root)
        plan=project.performed()['lead']
        self.assertEqual(len(plan.original.notes),3)
        self.assertEqual(len(plan.attacks),2)
        self.assertTrue(all(a.end_seconds==project.musical_time.seconds_at(4)
                            for a in plan.attacks))
        validate_raw_plan(project,project.tracks[0],project.instruments['lead'],plan)
        events={e.id:e for e in project.events() if e.track=='lead'}
        self.assertEqual(events['track:lead/note:a'].allocation,'masked')
        self.assertEqual(events['track:lead/note:b'].connection,'connected_poly')
        self.assertEqual(source15.summary(project)['tracks']['lead']['connected'][
            'planned_maximum_nodes'],2)

    def test_explicit_silence_allocates_no_mono_or_poly_voices(self):
        for policy in (POLICY,{'mode':'poly','max_voices':2,'steal':'released-first-oldest',
                              'release_limit_seconds':0.4}):
            self.data['tracks'][0].update(notes=[],voicing=dict(policy))
            self.write()
            project=load(self.root)
            plan=project.performed()['lead']
            self.assertEqual((plan.notes,plan.attacks,plan.connected.sounding),((),(),()))
            validate_raw_plan(project,project.tracks[0],project.instruments['lead'],plan)


if __name__ == '__main__':
    unittest.main()
