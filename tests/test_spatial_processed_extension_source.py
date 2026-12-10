"""Actual long-plan admission, exact prefix and source-producer preservation; no DSP."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from balag import jobs,spatial_processed_extension as extension,spatial_processed_sequence as sequence
from balag import spatial_master,spatial_processed_session as session
from balag.errors import BalagError
from balag.project import load
from test_spatial_processed_sequence_source import ProcessedSequenceTests as Fixture

_setup,_make=Fixture.setUp,Fixture.make_job
del Fixture


class ExtensionTests(unittest.TestCase):
    setUp,make_job=_setup,_make

    def basis(self,paths=None):
        return sequence.plan(paths or [self.first],self.scene,bars='1-2',checkpoint_frames=96000,
            master_profile=spatial_master.immersive_profile(),consumer_profile=sequence.SURROUND_CONSUMER)

    def execution_session(self, value, name):
        output, snapshot, studio = self.root/(name+'-intent'), self.root/(name+'-receiver'), self.root/name
        extension.save(value, output)
        snapshot.mkdir()
        with patch.object(session,'receiver_inputs',return_value={}), \
                patch.object(session.receiver,'normalize',side_effect=lambda p,f:p):
            created=session.create(output,snapshot,studio,expected_intent_id=value['id'])
        return studio,created['session_id']

    def test_extended_work_reproduces_inputs_and_reaches_execution(self):
        value=extension.extend(self.basis(),[self.first,self.last],bars='1-4')
        studio,identity=self.execution_session(value,'executing')
        before=(studio/'progress.json').read_bytes()
        with patch.object(session,'receiver_inputs',return_value={}), \
                patch.object(session.receiver,'normalize',side_effect=lambda p,f:p), \
                patch('balag.processed_window_worker._guard'),patch.object(session,'_admit'), \
                patch.object(session,'_inputs',wraps=session._inputs) as inputs, \
                patch.object(sequence,'plan',side_effect=AssertionError('Ordinary planner used')), \
                patch.object(session,'_render',side_effect=RuntimeError('Execution reached')) as render:
            with self.assertRaisesRegex(RuntimeError,'Execution reached'):
                session.work(studio,expected_id=identity,pool=self.root/'pool',source_jobs=[self.first,self.last])
        inputs.assert_called_once_with(studio,value,[self.first,self.last])
        self.assertEqual(render.call_args.args[3:5],('source',value['chunks'][0]['source_job_id']))
        self.assertEqual((studio/'progress.json').read_bytes(),before)
        attempt=json.loads(next((studio/'attempts').iterdir()).read_text())
        self.assertEqual((attempt['outcome'],attempt['stages_completed']),('failed',[]))

    def test_changed_extension_or_original_planner_refuses_before_inputs_and_execution(self):
        original=extension.extend(self.basis(),[self.first,self.last],bars='1-4')
        for field in ('extension_sha256','original_planner'):
            with self.subTest(field=field):
                value=deepcopy(original)
                value['implementation'][field]='0'*64
                value['implementation'].pop('id')
                value['implementation']['id']=session.digest(value['implementation'])
                value=jobs._seal({k:v for k,v in value.items() if k!='id'},'id')
                studio,identity=self.execution_session(value,'stale-'+field)
                before=(studio/'progress.json').read_bytes()
                with patch.object(session,'receiver_inputs',return_value={}), \
                        patch.object(session.receiver,'normalize',side_effect=lambda p,f:p), \
                        patch('balag.processed_window_worker._guard'), \
                        patch.object(session,'_inputs') as inputs,patch.object(session,'_render') as render:
                    with self.assertRaisesRegex(BalagError,'pinned session/planner'):
                        session.work(studio,expected_id=identity,pool=self.root/'pool')
                inputs.assert_not_called()
                render.assert_not_called()
                self.assertEqual((studio/'progress.json').read_bytes(),before)
                self.assertEqual(list((studio/'attempts').iterdir()),[])

    def test_extension_matches_all_original_planner_work_and_preserves_basis(self):
        basis=self.basis()
        before=jobs._json(basis)
        value=extension.extend(basis,[self.first,self.last],bars='1-4')
        ordinary=sequence.plan([self.first,self.last],self.scene,bars='1-4',checkpoint_frames=96000,
            master_profile=basis['master_profile'],consumer_profile=sequence.SURROUND_CONSUMER)
        self.assertEqual({k:v for k,v in value.items() if k not in ('id','implementation','extension')},
                         {k:v for k,v in ordinary.items() if k not in ('id','implementation')})
        self.assertEqual(jobs._json(basis),before)
        self.assertEqual(value['extension']['basis'],basis)
        self.assertEqual(extension.reproduce(value,[self.last,self.first]),value)
        output=self.root/'extension'
        extension.save(value,output)
        self.assertEqual(sequence.inspect(output,expected_id=value['id']),sequence.summary(value))
        # The production session uses the same full-plan encoder; no new renderer.
        from unittest.mock import patch
        with patch.object(session,'receiver_inputs',return_value={}),patch.object(session.receiver,'normalize',side_effect=lambda p,f:p):
            snapshot=self.root/'receiver'
            snapshot.mkdir()
            created=session.create(output,snapshot,self.root/'session',expected_intent_id=value['id'])
        self.assertEqual(created['intent_id'],value['id'])
        self.assertEqual(json.loads((self.root/'session/intent/intent.json').read_text()),value)
        with patch.object(sequence,'plan',side_effect=AssertionError('Do not use the small-intent planner')):
            session._inputs(self.root/'session',value,[self.first,self.last])
        self.assertEqual({p.name for p in (self.root/'session/sources').iterdir()},
                         {w['job_id'] for w in value['source_windows']})

    def test_long_intent_exceeds_job_json_but_stays_within_existing_sequence_bound(self):
        config=self.source/'balag.toml'
        config.write_text(config.read_text().replace('bars = 4','bars = 80'))
        self.project=load(self.source)
        self.scene['duration_seconds']=160
        for source in self.scene['sources']:
            source['signal']['source_id']=self.project.identity
        for item in self.scene['sources']+self.scene['poses']:
            if 'trajectory' in item:
                item['trajectory'][-1]['frame']=160*48000-1
        entire=self.make_job('entire','1-80')
        basis=self.basis([entire])
        before=jobs._json(basis)
        value=extension.extend(basis,[entire],bars='1-80')
        self.assertEqual(len(value['chunks']),80)
        self.assertGreater(len(extension.encoded(value)),jobs.MAX_METADATA)
        self.assertLess(len(extension.encoded(value)),sequence.MAX_METADATA)
        with self.assertRaisesRegex(BalagError,'256 KiB'):
            jobs._json(value)
        extension.save(value,self.root/'long-extension')
        self.assertEqual(sequence.inspect(self.root/'long-extension',expected_id=value['id']),sequence.summary(value))
        self.assertEqual(jobs._json(basis),before)
        with self.assertRaisesRegex(BalagError,'requested metadata'):
            extension.extend(basis,[entire],bars='1-80',max_bytes=65536)

    def test_changed_prefix_work_foreign_gain_nested_and_nonextension_refuse(self):
        basis=self.basis()
        changed=deepcopy(basis)
        changed['chunks'][0]['work']['budget']['maximum_derivative_bytes']+=1
        changed=jobs._seal({k:v for k,v in changed.items() if k!='id'},'id')
        with self.assertRaisesRegex(BalagError,'original prefix'):
            extension.extend(changed,[self.first,self.last],bars='1-4')
        foreign=self.make_job('foreign','2-4',gain_backend='ffmpeg')
        with self.assertRaisesRegex(BalagError,'gain policy'):
            extension.extend(basis,[self.first,foreign],bars='1-4')
        with self.assertRaisesRegex(BalagError,'strictly longer'):
            extension.extend(basis,[self.first,self.last],bars='1-2')
        extended=extension.extend(basis,[self.first,self.last],bars='1-4')
        with self.assertRaisesRegex(BalagError,'pinned original'):
            extension.extend(extended,[self.first,self.last],bars='1-4')
        with self.assertRaisesRegex(BalagError,'Unknown'):
            extension.reproduce(basis,[self.first,self.last])


if __name__=='__main__':
    unittest.main()
