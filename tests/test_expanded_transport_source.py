"""Expanded artifact transport contracts with tiny fixtures; no Modal or audio imports."""
import ast
import gzip
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import expanded_transport as transport

COMMIT = 'a' * 40
ROOT = Path(__file__).resolve().parents[1]


def source_archive(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        for name, content, kind in entries:
            member = tarfile.TarInfo(name)
            if kind == 'directory':
                member.type = tarfile.DIRTYPE
            elif kind == 'symlink':
                member.type, member.linkname = tarfile.SYMTYPE, content.decode()
            elif kind == 'hardlink':
                member.type, member.linkname = tarfile.LNKTYPE, content.decode()
            else:
                member.size = len(content)
            archive.addfile(member, io.BytesIO(content) if member.isfile() else None)
    return buffer.getvalue()


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class ExpandedTransportSourceTests(unittest.TestCase):
    def test_worker_capture_includes_wheel_licenses_and_packaged_inputs(self):
        import tomllib

        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        required = project["project"]["license-files"]
        includes = project["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
        for filename in [*required, *includes]:
            with self.subTest(filename=filename):
                self.assertTrue((ROOT / filename).exists())
                self.assertIn(Path(filename).parts[0], transport.RUNTIME_INPUTS)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root / 'builder-output'
        self.output.mkdir()
        (self.output / 'sources').mkdir()
        (self.output / 'sources/balag.toml').write_text('schema_version = 8\n')
        (self.output / 'full.wav').write_bytes(b'synthetic storage fixture, not rendered audio')
        self.archive = self.root / 'pack.tar.gz'

    def pack(self):
        return transport.pack_output(self.output, self.archive, COMMIT)

    def test_disk_archive_is_deterministic_regular_prefixed_and_has_no_owner_metadata(self):
        receipt = self.pack()
        expected = self.archive.read_bytes()
        self.assertEqual(receipt, {'commit': COMMIT, 'files': 2, 'bytes': len(expected),
                                   'sha256': hashlib.sha256(expected).hexdigest()})
        self.assertEqual(transport.inspect_pack(self.archive), 2)
        self.assertEqual(expected[4:8], bytes(4))  # gzip mtime zero
        self.assertEqual(expected[3] & 8, 0)  # no gzip filename header
        with tarfile.open(self.archive, 'r:gz') as archive:
            members = archive.getmembers()
            self.assertEqual([member.name for member in members],
                             ['expanded-demo/full.wav', 'expanded-demo/sources/balag.toml'])
            for member in members:
                self.assertTrue(member.isfile())
                self.assertEqual((member.uid, member.gid, member.uname, member.gname,
                                  member.mtime, member.mode), (0, 0, '', '', 0, 0o600))
        os.utime(self.output / 'full.wav', (1000, 1000))
        os.chmod(self.output / 'full.wav', 0o644)
        second = self.root / 'other-name.tar.gz'
        self.assertEqual(transport.pack_output(self.output, second, COMMIT), receipt)
        self.assertEqual(second.read_bytes(), expected)
        with self.assertRaises(FileExistsError):
            self.pack()
        self.assertEqual(self.archive.read_bytes(), expected)

    def test_pack_bounds_links_and_private_cache_exclusion_leave_no_partial_archive(self):
        for constant, value in (('MAX_FILE_BYTES', 2), ('MAX_PACK_BYTES', 2),
                                ('MAX_PACK_FILES', 1), ('MAX_ARCHIVE_BYTES', 20)):
            with self.subTest(bound=constant), patch.object(transport, constant, value):
                with self.assertRaises(ValueError):
                    self.pack()
                self.assertFalse(self.archive.exists())
        target = self.output / 'linked.wav'
        target.symlink_to(self.output / 'full.wav')
        with self.assertRaises(ValueError):
            self.pack()
        target.unlink()
        os.link(self.output / 'full.wav', target)
        with self.assertRaises(ValueError):
            self.pack()
        target.unlink()
        for name in ('.balag-cache', 'refs-cache', '.env', '.env.private'):
            private = self.output / name
            private.mkdir()
            with self.subTest(private=name), self.assertRaises(ValueError):
                self.pack()
            private.rmdir()
        self.assertFalse(self.archive.exists())

    def test_source_extraction_binds_bounded_regular_paths_and_ignores_only_instruction_alias(self):
        source = source_archive([('examples', b'', 'directory'),
                                 ('examples/song', b'', 'directory'),
                                 ('examples/song/balag.toml', b'bars=4\n', 'file'),
                                 ('CLAUDE.md', b'AGENTS.md', 'symlink')])
        target = self.root / 'checkout'
        target.mkdir()
        transport.extract_source(source, target)
        self.assertEqual((target / 'examples/song/balag.toml').read_bytes(), b'bars=4\n')
        self.assertFalse((target / 'CLAUDE.md').exists())
        for name, kind, content in (('../outside', 'file', b'x'), ('/outside', 'file', b'x'),
                                     ('a/../outside', 'file', b'x'), ('./inside', 'file', b'x'),
                                     ('link', 'symlink', b'outside'), ('hard', 'hardlink', b'inside')):
            with self.subTest(name=name, kind=kind), self.assertRaises(ValueError):
                transport.extract_source(source_archive([(name, content, kind)]), target)
        with self.assertRaises(ValueError):
            transport.extract_source(source_archive([('same', b'x', 'file'), ('same', b'y', 'file')]), target)
        with patch.object(transport, 'MAX_SOURCE_MEMBERS', 1), self.assertRaises(ValueError):
            transport.extract_source(source, target)
        with patch.object(transport, 'MAX_SOURCE_BYTES', 1024), self.assertRaises(ValueError):
            transport.extract_source(source_archive([('large', b'x' * 2048, 'file')]), target)
        with patch.object(transport, 'MAX_SOURCE_BYTES', 1), self.assertRaises(ValueError):
            transport.extract_source(source, target)
        self.assertFalse((self.root / 'outside').exists())

    def test_request_validation_and_committed_archive_uses_exact_captured_head(self):
        transport.validate_request(COMMIT, 'examples/song', '173-188', 'final')
        transport.validate_request(COMMIT, 'examples/song', '1-1', 'draft')
        for commit, project, bars, mode in ((COMMIT[:-1], 'examples/song', '1-4', 'final'),
                                             (COMMIT.upper(), 'examples/song', '1-4', 'final'),
                                             (COMMIT, '../song', '1-4', 'final'),
                                             (COMMIT, '/song', '1-4', 'final'),
                                             (COMMIT, 'examples\\song', '1-4', 'final'),
                                             (COMMIT, 'song', '0-4', 'final'),
                                             (COMMIT, 'song', '4-2', 'final'),
                                             (COMMIT, 'song', '1-257', 'final'),
                                             (COMMIT, 'song', '1-4', 'live')):
            with self.subTest(commit=commit, project=project, bars=bars, mode=mode), self.assertRaises(ValueError):
                transport.validate_request(commit, project, bars, mode)

    def test_chunk_stream_final_receipt_hash_inventory_and_atomic_publication(self):
        receipt = self.pack()
        target = self.root / 'downloaded.tar.gz'
        with patch.object(transport, 'CHUNK_BYTES', 16):
            items = list(transport.stream_pack(self.archive, receipt))
            self.assertTrue(all(isinstance(item, bytes) and len(item) == 16 for item in items[:-2]))
            self.assertLessEqual(len(items[-2]), 16)
            self.assertEqual(items[-1], receipt)
            self.assertEqual(transport.receive_pack(iter(items), target, COMMIT), receipt)
        self.assertEqual(target.read_bytes(), self.archive.read_bytes())
        self.assertEqual(sorted(path.name for path in self.root.iterdir()),
                         ['builder-output', 'downloaded.tar.gz', 'pack.tar.gz'])
        expected = target.read_bytes()
        data = self.archive.read_bytes()
        failures = ([data], [receipt], [data, {**receipt, 'bytes': receipt['bytes'] + 1}],
                    [data, {**receipt, 'sha256': '0' * 64}], [data, {**receipt, 'commit': 'b' * 40}],
                    [data, {**receipt, 'files': 1}], [data, receipt, b'after'],
                    [data, receipt, receipt], [b'', receipt], ['unexpected'],
                    [data, {**receipt, 'files': True}], [data, {**receipt, 'bytes': True}])
        for items in failures:
            with self.subTest(items=items[-1]), self.assertRaises(ValueError):
                transport.receive_pack(iter(items), target, COMMIT)
            self.assertEqual(target.read_bytes(), expected)
        def interrupted():
            yield data
            raise RuntimeError('transport interrupted')
        with self.assertRaisesRegex(RuntimeError, 'transport interrupted'):
            transport.receive_pack(interrupted(), target, COMMIT)
        self.assertEqual(target.read_bytes(), expected)
        with patch.object(transport, 'CHUNK_BYTES', 16), self.assertRaises(ValueError):
            transport.receive_pack([b'a', b'b', receipt], target, COMMIT)
        with patch.object(transport, 'MAX_ARCHIVE_BYTES', len(data) - 1), self.assertRaises(ValueError):
            transport.receive_pack([data, receipt], target, COMMIT)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()),
                         ['builder-output', 'downloaded.tar.gz', 'pack.tar.gz'])

    def test_inventory_rejects_unprefixed_link_traversal_and_owner_metadata(self):
        for name, kind in (('wrong/file', 'file'), ('expanded-demo/../outside', 'file'),
                           ('expanded-demo/.env', 'file'), ('expanded-demo/link', 'symlink')):
            self.archive.write_bytes(source_archive([(name, b'x', kind)]))
            with self.subTest(name=name), self.assertRaises(ValueError):
                transport.inspect_pack(self.archive)
        # Otherwise valid owner metadata must also be normalized.
        buffer = io.BytesIO()
        with gzip.GzipFile(filename='', fileobj=buffer, mode='wb', mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode='w') as archive:
                member = tarfile.TarInfo('expanded-demo/file')
                member.uid, member.uname, member.mode = 1000, 'personal-user', 0o600
                archive.addfile(member)
        self.archive.write_bytes(buffer.getvalue())
        with self.assertRaisesRegex(ValueError, 'metadata'):
            transport.inspect_pack(self.archive)

    @research_only
    def test_modal_entrypoint_is_generator_with_serial_bounds_and_remote_gen_client(self):
        source = (ROOT / 'scripts/modal_expanded_demo.py').read_text()
        tree = ast.parse(source)
        functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.assertTrue(any(isinstance(node, ast.YieldFrom) for node in ast.walk(functions['prepare'])))
        decorator = functions['prepare'].decorator_list[0]
        bounds = {keyword.arg: ast.literal_eval(keyword.value) for keyword in decorator.keywords
                  if keyword.arg != 'image'}
        self.assertEqual(bounds, {'memory': 3072, 'cpu': 2, 'timeout': 1800,
                                  'max_containers': 1})
        self.assertNotIn('retries', bounds)  # Modal rejects this option even when zero for generators.
        calls = [node for node in ast.walk(functions['main']) if isinstance(node, ast.Call)]
        self.assertTrue(any(isinstance(call.func, ast.Attribute) and call.func.attr == 'remote_gen'
                            for call in calls))
        self.assertFalse(any(isinstance(call.func, ast.Attribute) and call.func.attr == 'remote'
                             for call in calls))
        self.assertIn("'uv', 'sync', '--locked'", source)
        self.assertIn("'nice', '-n', '10'", source)
        self.assertNotIn('secrets=', source)
        self.assertNotIn('os.environ.copy()', source)

    def test_helpers_import_no_numerical_audio_or_modal_modules(self):
        script = '''
import sys
from scripts import expanded_transport
assert not ({'numpy','scipy','soundfile','supriya','matplotlib','modal'} & sys.modules.keys())
assert expanded_transport.CHUNK_BYTES == 4*1024*1024
assert expanded_transport.MAX_PACK_BYTES == 512*1024*1024
assert expanded_transport.MAX_ARCHIVE_BYTES == 384*1024*1024
'''
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
