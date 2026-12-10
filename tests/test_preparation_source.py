"""Receipt/file integrity and lightweight CLI inspection; synthetic metadata, no metering."""
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from balag.errors import BalagError
from balag.preparation import VERSION, _settings, inspect_preparation, pcm_info, prepare_audio
from balag.project import digest


def receipt_fixture(root):
    """A hand-built storage fixture, not a claim that these metadata are measured."""
    settings = _settings(-20, -1, -3)
    identity = {'source_sha256': '0' * 64, 'settings': settings,
                'processor': {'test_fixture': True}, 'provenance': {}}
    assets = {}
    for name, gain in [('nominal', 1), ('quiet', 10 ** (-3 / 20))]:
        path = root / (name + '.wav')
        samples = [round(3000 * gain * math.sin(2 * math.pi * 1000 * i / 24000))
                   for i in range(24000)]
        with wave.open(str(path), 'wb') as wav:
            wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            wav.writeframes(struct.pack('<' + 'h' * len(samples), *samples))
        assets[name] = {'path': path.name, 'pcm': pcm_info(path), 'metrics': {
            'sample_rate': 24000, 'channels': 1, 'frames': 24000,
            'integrated_lufs': -20 if name == 'nominal' else -23,
            'true_peak_dbtp': -20, 'sample_peak': 0.1}}
    receipt = {'schema_version': 1, 'version': VERSION, 'preparation_id': digest(identity),
               'identity': identity, 'status': 'numerically-prepared-human-unchecked',
               'source': {'file_sha256': '0' * 64}, 'canonical_frames': 24000, 'assets': assets}
    receipt['receipt_hash'] = digest(receipt)
    (root / 'preparation.json').write_text(json.dumps(receipt))
    return receipt


class PreparationSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_inspect_verifies_pcm_and_relocatable_files_without_heavy_imports(self):
        fixture = receipt_fixture(self.root)
        result = inspect_preparation(self.root)
        self.assertEqual(result['preparation_id'], fixture['preparation_id'])
        self.assertTrue(Path(result['audio']['nominal']).is_file())
        program = (
            'import json,sys; from balag.cli import parser,dispatch; '
            'r=dispatch(parser().parse_args(["audio","inspect",sys.argv[1],"--json"])); '
            'assert not ({"numpy","scipy","soundfile","matplotlib"}&set(sys.modules)); '
            'print(json.dumps({"id":r["preparation_id"]}))')
        run = subprocess.run([sys.executable, '-c', program, str(self.root)],
                             check=True, capture_output=True, text=True, timeout=15)
        self.assertEqual(json.loads(run.stdout)['id'], fixture['preparation_id'])

    def test_changed_pcm_or_receipt_and_path_escape_refused(self):
        fixture = receipt_fixture(self.root)
        path = self.root / 'nominal.wav'
        original = path.read_bytes()
        path.write_bytes(original[:-2] + b'\x00\x01')
        with self.assertRaises(BalagError):
            inspect_preparation(self.root)
        path.write_bytes(original)
        fixture['assets']['nominal']['path'] = '../nominal.wav'
        fixture['receipt_hash'] = digest({k: v for k, v in fixture.items() if k != 'receipt_hash'})
        (self.root / 'preparation.json').write_text(json.dumps(fixture))
        with self.assertRaises(BalagError):
            inspect_preparation(self.root)

    def test_invalid_options_fail_before_audio_imports_or_output(self):
        for settings in ({'target_lufs': float('nan')}, {'target_lufs': True}, {'target_lufs': 10 ** 1000},
                         {'quiet_gain_db': 0}, {'peak_ceiling_dbtp': 1}):
            with self.subTest(settings=settings), self.assertRaises(BalagError):
                prepare_audio(self.root / 'absent.wav', self.root / 'out', **settings)
        self.assertFalse((self.root / 'out').exists())

    def test_noncanonical_pcm_and_symlink_refused(self):
        path = self.root / 'stereo.wav'
        with wave.open(str(path), 'wb') as wav:
            wav.setparams((2, 2, 24000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\x00' * 96000)
        with self.assertRaises(BalagError):
            pcm_info(path)
        path.unlink()
        receipt_fixture(self.root)
        alias = self.root / 'alias.wav'
        alias.symlink_to('nominal.wav')
        with self.assertRaises(BalagError):
            pcm_info(alias)

    def test_known_reference_input_rejected_before_transform_or_output(self):
        from balag.assets import add_reference
        receipt_fixture(self.root)
        add_reference(self.root, self.root / 'nominal.wav')
        with self.assertRaisesRegex(BalagError, 'reference'):
            prepare_audio(self.root / 'nominal.wav', self.root / 'out', project_root=self.root)
        self.assertFalse((self.root / 'out').exists())

    def test_corrupt_manifest_never_claims_numerical_or_human_success(self):
        receipt_fixture(self.root)
        path = self.root / 'preparation.json'
        data = json.loads(path.read_text())
        data['status'] = 'human-approved'
        data['receipt_hash'] = digest({k: v for k, v in data.items() if k != 'receipt_hash'})
        path.write_text(json.dumps(data))
        with self.assertRaises(BalagError):
            inspect_preparation(self.root)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'requires FIFO support')
    def test_fifo_receipt_refused_without_blocking(self):
        os.mkfifo(self.root / 'preparation.json')
        program = ('import sys; from balag.preparation import inspect_preparation; '
                   'from balag.errors import BalagError; '
                   '\ntry: inspect_preparation(sys.argv[1])'
                   '\nexcept BalagError: sys.exit(0)'
                   '\nraise AssertionError("FIFO was accepted")')
        subprocess.run([sys.executable, '-c', program, str(self.root)],
                       check=True, capture_output=True, timeout=5)
