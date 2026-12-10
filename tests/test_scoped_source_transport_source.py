"""Real Git fixtures and corrupted packages; stdlib only, no provider or DSP."""
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import expanded_transport as transport


class ScopedSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'fixture')
        self.git('config', 'user.email', 'fixture@localhost')
        for name, raw in {'runtime.py': b'print(1)\n',
                          'examples/chosen/arrangement.toml': b'notes = [1, 2]\n',
                          'examples/unrelated/huge.json': b'x' * 10000,
                          '.gitattributes': b'examples/chosen/* export-ignore\n',
                          '.env': b'fixture only, must never ship'}.items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture')
        binding = patch.object(transport, 'RUNTIME_INPUTS', ('runtime.py',))
        binding.start()
        self.addCleanup(binding.stop)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.PIPE)

    def package(self, inputs=('examples/chosen',)):
        return transport.committed_source(inputs=inputs, root=self.root)

    def contents(self, raw):
        with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
            return {m.name: (m, archive.extractfile(m).read()) for m in archive}

    def corrupt(self, raw, edit):
        files = self.contents(raw)
        edit(files)
        result = io.BytesIO()
        with tarfile.open(fileobj=result, mode='w:gz') as archive:
            for member, data in files.values():
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        return result.getvalue()

    def test_selects_committed_bytes_not_working_tree_and_ignores_export_attributes(self):
        raw, commit = self.package()
        p = self.root / 'examples/chosen/arrangement.toml'
        p.write_bytes(b'working change')
        (self.root / 'examples/chosen/untracked').write_bytes(b'not committed')
        self.assertEqual(self.package(), (raw, commit))
        files = self.contents(raw)
        self.assertEqual(set(files), {'runtime.py', 'examples/chosen/arrangement.toml',
                                      transport.SOURCE_INVENTORY})
        target = self.root / 'out'
        target.mkdir()
        transport.extract_source(raw, target, expected_commit=commit)
        self.assertEqual((target / p.relative_to(self.root)).read_bytes(), b'notes = [1, 2]\n')
        inventory = json.loads((target / transport.SOURCE_INVENTORY).read_text())
        self.assertEqual(inventory['commit'], commit)
        self.assertEqual(inventory['bytes'], len(b'notes = [1, 2]\nprint(1)\n'))

    def test_unrelated_growth_does_not_consume_selected_budget(self):
        with patch.object(transport, 'MAX_SOURCE_BYTES', 4096):
            raw, _ = self.package()
            self.assertLess(len(raw), 4096)
            with self.assertRaisesRegex(ValueError, 'exceeds transport bounds'):
                self.package(('examples/unrelated',))
        (self.root / 'examples/unrelated/huge.json').write_bytes(b'y' * 20000)
        self.git('add', '.')
        self.git('commit', '-qm', 'grow unrelated input')
        with patch.object(transport, 'MAX_SOURCE_BYTES', 4096):
            raw, _ = self.package()
            files = self.contents(raw)
            self.assertNotIn('examples/unrelated/huge.json', files)

    def test_pinned_commit_keeps_original_bytes_and_checkout_while_head_moves(self):
        original, commit = self.package()
        (self.root / 'runtime.py').write_bytes(b'print(2)\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'new engine')
        head = self.git('rev-parse', 'HEAD')
        current, current_commit = self.package()
        self.assertNotEqual(current_commit, commit)
        self.assertNotEqual(current, original)
        pinned = transport.committed_source(inputs=('examples/chosen',), root=self.root, commit=commit)
        self.assertEqual(pinned, (original, commit))
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual((self.root / 'runtime.py').read_bytes(), b'print(2)\n')
        for invalid in ('HEAD', commit[:12], '../outside', commit + '^{tree}'):
            with self.subTest(commit=invalid), self.assertRaisesRegex(ValueError, 'full Git commit'):
                transport.committed_source(root=self.root, commit=invalid)

    def test_bad_selection_missing_files_private_paths_and_symlinks_refuse(self):
        for inputs in (('missing',), ('../outside',), ('.env',), ('examples/*',), ('',)):
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                self.package(inputs)
        p = self.root / 'examples/chosen/link'
        p.symlink_to('/etc/passwd')
        self.git('add', '.')
        self.git('commit', '-qm', 'add unsafe link')
        with self.assertRaisesRegex(ValueError, 'regular files'):
            self.package()

    def test_tamper_omission_extra_file_wrong_commit_refuse_before_extracting(self):
        raw, commit = self.package()
        def alter(files):
            name = 'examples/chosen/arrangement.toml'
            member, data = files[name]
            files[name] = (member, b'X' + data[1:])
        def omit(files):
            del files['runtime.py']
        def extra(files):
            member = tarfile.TarInfo('unexpected.py')
            files[member.name] = (member, b'unexpected')
        for edit in (alter, omit, extra):
            target = self.root / edit.__name__
            target.mkdir()
            with self.assertRaises(ValueError):
                transport.extract_source(self.corrupt(raw, edit), target, expected_commit=commit)
            self.assertEqual(list(target.iterdir()), [])
        with self.assertRaisesRegex(ValueError, 'commit differs'):
            transport.extract_source(raw, self.root, expected_commit='b' * 40)

    def test_inventory_and_count_bounds_and_legacy_archives_are_explicit(self):
        with patch.object(transport, 'MAX_SOURCE_MEMBERS', 2), self.assertRaises(ValueError):
            self.package()
        with patch.object(transport, 'MAX_INVENTORY_BYTES', 10), self.assertRaises(ValueError):
            self.package()
        raw, commit = self.package()
        no_inventory = self.corrupt(raw, lambda files: files.pop(transport.SOURCE_INVENTORY))
        with self.assertRaisesRegex(ValueError, 'manifested'):
            transport.extract_source(no_inventory, self.root, expected_commit=commit)


if __name__ == '__main__':
    unittest.main()
