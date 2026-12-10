"""Synthetic typed-byte contracts only; no rendered audio/native/DSP claims."""

from copy import deepcopy
import json
import math
import os
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch

from balag import jobs
from balag.errors import BalagError
from balag.project import digest
from balag.spatial_field_export import WAVS, write_json
from balag.spatial_field_stream import plan, profile, control_sample, _clock, KERNEL_FRAMES
from balag.spatial_field_stream_export import FILES, read_export, inspect_export
from balag.spatial_field_stream_media import context_header, kernel_header, context_info, kernel_info
from balag.spatial_field_stream_render import identity, render
from balag.spatial_field_wave import header, inspect as wave_info
from balag.spatial_media import mp3_info
from balag.spatial_production_scene import control_intervals
from test_spatial_job_source import SpatialJobSourceTests as Fixture

_setup = Fixture.setUp
del Fixture


class FieldStreamExportSourceTests(unittest.TestCase):
    def setUp(self):
        _setup(self)

    def fixture(self):
        value = plan(self.job, profile(65025, 95999))
        output = self.root/'field-stream'
        output.mkdir()
        write_json(output/'plan.json', value)
        work = value['work']
        first, last = work['output_frames']
        count = last-first
        rows = []
        coefficients = [[.125]+[0.0]*(KERNEL_FRAMES-1), [-.0625]+[0.0]*(KERNEL_FRAMES-1)]
        directions = control_sample(value['scene'], value['profile'], 0)['measured_decode_directions']
        for speaker in directions:
            row = {'contract': 'sofa-filter-lookup-v1', 'dataset_sha256': self.descriptor['sha256'],
                   'sample_rate': 48000, 'frames': KERNEL_FRAMES,
                   'query_head_direction_unit': speaker['head_direction_unit'],
                   'query_position_m': [1.4*v for v in speaker['head_direction_unit']],
                   'interpolate': True, 'normalization': False, 'minimum_phase': False,
                   'coefficients': coefficients, 'delays_seconds': [0.0, 0.0]}
            row['id'] = digest(row)
            rows.append({k: v for k, v in row.items() if k != 'coefficients'})
        frames = sorted({f for i in control_intervals(_clock(value['scene'], work['source_frames']),
                        first_frame=first, last_frame=last) for f in i['control_frames']})
        filters = {'contract': 'spatial-field-stream-kernel-bank-v1', 'plan_id': value['id'],
                   'runtime': {'fixture': 'Synthetic coefficient bytes; no native extraction.'},
                   'kernels': rows, 'controls': [{'frame': f, 'kernel_indices': list(range(8))} for f in frames]}
        write_json(output/'filters.json', filters)
        bank = kernel_header(8)+struct.pack('<'+str(2*KERNEL_FRAMES)+'f', *(coefficients[0]+coefficients[1]))*8
        (output/'kernels.f32').write_bytes(bank)
        history, end = work['source_support_frames']
        (output/'speaker-context.bin').write_bytes(context_header(work, 8)+bytes((first-history+end-last)*8*4))
        labels = {'field': ['W', 'Y', 'Z', 'X'], 'speakers': [s['id'] for s in value['decoder']['speakers']],
                  'stereo': ['left', 'right'], 'stereo-gain': ['left', 'right'],
                  'binaural': ['left-ear', 'right-ear'], 'binaural-gain': ['left-ear', 'right-ear']}
        artifacts, observed = {}, {}
        for role in WAVS:
            channels = len(labels[role])
            mask = 0 if role in ('field', 'speakers') else 3
            path = output/(role+'.wav')
            path.write_bytes(header(count, channels, channel_mask=mask)+bytes(count*channels*4))
            artifacts[role] = {'file': path.name, 'channel_labels': labels[role],
                               'geometry': wave_info(path, count, channels, channel_mask=mask)}
            observed[role] = {'frames': count, 'channel_rms': [0]*channels, 'channel_sample_peak': [0]*channels,
                              'mean_channel_products': [[0]*channels for _ in range(channels)]}
        for role in ('stereo', 'binaural'):
            path = output/(role+'.mp3')
            path.write_bytes((bytes.fromhex('fffbb440')+bytes(572))*(math.ceil(count/1152)+1))
            gain = value['audition_gain_db']['stereo_diagnostic' if role == 'stereo' else role]
            artifacts[role+'-mp3'] = {'file': path.name, 'source_role': role+'-gain',
                                      'gain_db': gain, 'codec': mp3_info(path, frames=count)}
            analysis = {'contract': 'spatial-field-stereo-analysis-v1', 'plan_id': value['id'],
                        'gain_db': gain, 'source_wav_sha256': jobs._hash_file(output/(role+'-gain.wav'))['sha256'],
                        'metrics': {'fixture': 'No decoded audio or loudness claim.'}}
            write_json(output/(role+'-analysis.json'), {**analysis, 'id': digest(analysis)})
        artifacts['speaker-context'] = {'file': 'speaker-context.bin', 'geometry': context_info(output/'speaker-context.bin', work, 8)}
        artifacts['kernel-bank'] = {'file': 'kernels.f32', 'geometry': kernel_info(
            output/'kernels.f32', rows, work, dataset_sha256=self.descriptor['sha256'])}
        (output/'ATTRIBUTION.txt').write_text('Synthetic control fixture; no HRTF input was used for rendering.\n')
        record = {'schema_version': 2, 'contract': 'spatial-field-stream-export-v1', 'plan_id': value['id'],
                  'implementation': identity(), 'geometry': {'sample_rate': 48000, 'frames': count, 'source_output_frames': [first, last]},
                  'artifacts': artifacts, 'files': {n: jobs._hash_file(output/n) for n in sorted(FILES)},
                  'filter_runtime': filters['runtime'], 'tail': {'kind': 'explicit-crop-with-retained-speaker-context', 'sample_peak': None},
                  'observed': observed, 'runtime': {'fixture': True}, 'processing': work['policy'],
                  'scope': 'Pure synthetic typed-byte fixture, not rendered music.'}
        write_json(output/'receipt.json', {**record, 'id': digest(record)})
        return output, value

    def reseal(self, output, name):
        record = json.loads((output/'receipt.json').read_text())
        record['files'][name] = jobs._hash_file(output/name)
        record.pop('id')
        record['id'] = digest(record)
        (output/'receipt.json').write_text(json.dumps(record))

    def test_exact_binary_bank_coefficients_and_empty_context_geometry_are_passive(self):
        output, value = self.fixture()
        record, actual = read_export(output)
        self.assertEqual(actual, value)
        self.assertEqual(record['artifacts']['kernel-bank']['geometry']['taps'], 558)
        full = deepcopy(value['work'])
        full.update(output_frames=[0, 96000], source_support_frames=[0, 96000])
        path = self.root/'empty-context'
        path.write_bytes(context_header(full, 8))
        self.assertEqual(context_info(path, full, 8)['bytes'], 64)
        self.assertEqual(inspect_export(output)['execution'], 'not_started')
        with self.assertRaisesRegex(BalagError, 'max-bytes'):
            inspect_export(output, max_bytes=1024)
        code = """import sys
from balag.cli import main
sys.argv=['balag','spatial','field-stream-inspect',sys.argv[1],'--max-bytes','131072','--json']
assert main()==0
assert not {'numpy','scipy','soundfile','supriya','modal'}&sys.modules.keys()
"""
        result = subprocess.run([sys.executable, '-c', code, str(output)], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr+result.stdout)
        self.assertIn(record['id'], result.stdout)


    def test_resealed_wrong_actual_coefficients_are_rejected_by_kernel_identity(self):
        output, value = self.fixture()
        path = output/'kernels.f32'
        raw = bytearray(path.read_bytes())
        struct.pack_into('<f', raw, 64, .25)
        path.write_bytes(raw)
        self.reseal(output, 'kernels.f32')
        with self.assertRaisesRegex(BalagError, 'native kernel identity'):
            read_export(output)

    def test_resealed_nonfinite_and_wrong_context_interval_are_rejected(self):
        output, value = self.fixture()
        path = output/'speaker-context.bin'
        original = path.read_bytes()
        raw = bytearray(original)
        struct.pack_into('<f', raw, 64, float('nan'))
        path.write_bytes(raw)
        self.reseal(output, 'speaker-context.bin')
        with self.assertRaisesRegex(BalagError, 'Nonfinite'):
            read_export(output)
        raw = bytearray(original)
        struct.pack_into('<Q', raw, 16, 65026)
        path.write_bytes(raw)
        self.reseal(output, 'speaker-context.bin')
        with self.assertRaisesRegex(BalagError, 'header differs'):
            read_export(output)

    def test_resealed_wrong_endpoint_mapping_and_extra_files_are_rejected(self):
        output, value = self.fixture()
        filters = json.loads((output/'filters.json').read_text())
        filters['controls'][0]['kernel_indices'][0] = 1
        (output/'filters.json').write_text(json.dumps(filters))
        self.reseal(output, 'filters.json')
        with self.assertRaisesRegex(BalagError, 'kernel direction'):
            read_export(output)
        (output/'extra').write_text('unexpected')
        with self.assertRaisesRegex(BalagError, 'nonclosed'):
            read_export(output)

    def test_resealed_incorrect_clock_processing_claim_is_rejected(self):
        output, value = self.fixture()
        record = json.loads((output/'receipt.json').read_text())
        record['processing']['clock'] = 'restart-at-crop'
        record.pop('id')
        record['id'] = digest(record)
        (output/'receipt.json').write_text(json.dumps(record))
        with self.assertRaisesRegex(BalagError, 'clock/decoder/budget'):
            read_export(output)

    def test_closed_capsule_relocation_and_wrong_profile_inventory_refusal(self):
        from balag.spatial_field_transport import export_capsule, import_capsule
        output, value = self.fixture()
        cap = export_capsule(output, self.root/'stream.tar.gz', profile_version=2)
        original = read_export(output)
        imported = self.root/'relocated-stream'
        import_capsule(self.root/'stream.tar.gz', imported, expected_export_id=cap['export_id'],
                       expected_sha256=cap['sha256'], profile_version=2)
        self.assertEqual(read_export(imported), original)
        for version in (1, True, 3):
            destination = self.root/('refuse-'+str(version))
            with self.assertRaises(BalagError):
                import_capsule(self.root/'stream.tar.gz', destination, expected_export_id=cap['export_id'],
                               expected_sha256=cap['sha256'], profile_version=version)
            self.assertFalse(destination.exists())

    def test_guard_precedes_paths_and_complete_noop_performs_no_dsp(self):
        code = """import os,sys
os.environ.pop('BALAG_AUDIO_WORKER',None)
from balag.errors import BalagError
from balag.spatial_field_stream_render import render
try:
    render('missing-source','missing-profile','missing-parent/output')
except BalagError as error:
    assert 'remote' in str(error)
else:
    raise AssertionError('guard did not refuse')
assert not {'numpy','scipy','soundfile','supriya','modal'}&sys.modules.keys()
"""
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        output, value = self.fixture()
        with patch('balag.spatial_binaural._guard'), patch.dict(os.environ, {'BALAG_AUDIO_WORKER': '0'}):
            forbidden = patch('balag.spatial_field_stream_render._source_files', side_effect=AssertionError('DSP attempted'))
            with forbidden:
                result = render(self.job, value['profile'], output)
            self.assertEqual(result['execution'], 'not_started_complete_export')
            nested = self.root/'field-stream'/ '..'/'job'/'nested'
            with self.assertRaisesRegex(BalagError, 'outside the immutable'):
                render(self.job, value['profile'], nested)
            self.assertFalse((self.job/'nested').exists())


if __name__ == '__main__':
    unittest.main()
