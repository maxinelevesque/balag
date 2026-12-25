"""Bounded disk-based transport for expanded audition artifacts; standard library only."""
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_MEMBERS = 4096
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_PACK_BYTES = 512 * 1024 * 1024
MAX_PACK_FILES = 512
MAX_ARCHIVE_BYTES = 384 * 1024 * 1024
CHUNK_BYTES = 4 * 1024 * 1024
PREFIX = 'expanded-demo'
PRIVATE_PARTS = {'.git', '.balag-cache', 'refs-cache', '.venv', '__pycache__'}


def publish_directory(source, output):
    """No-clobber publication on the Linux workers, without project-package imports."""
    import ctypes

    source, output = Path(source).absolute(), Path(output).absolute()
    for parent in (source.parent, output.parent):
        current = Path(parent.anchor)
        for component in parent.parts[1:]:
            current /= component
            if not stat.S_ISDIR(current.lstat().st_mode):
                raise ValueError('Transport publication requires real directory parents')
    first = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        second = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            library = ctypes.CDLL(None, use_errno=True)
            rename = library.renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            rename.restype = ctypes.c_int
            if rename(first, os.fsencode(source.name), second, os.fsencode(output.name), 1):
                raise ValueError('Transport destination exists or cannot be published without overwrite')
        finally:
            os.close(second)
    finally:
        os.close(first)


def _relative(value):
    if not isinstance(value, str) or not value or len(value) > 1024 or '\\' in value or '\x00' in value:
        raise ValueError('Expected a bounded relative POSIX path')
    path = PurePosixPath(value)
    if path.is_absolute() or '..' in path.parts or path.as_posix() != value or value == '.':
        raise ValueError('Unsafe relative path')
    return path


def validate_commit(commit):
    if not isinstance(commit, str) or re.fullmatch('[0-9a-f]{40}', commit) is None:
        raise ValueError('Expected a full Git commit hash')


def validate_request(commit, project, preview_bars, mode):
    validate_commit(commit)
    _relative(project)
    if not isinstance(preview_bars, str):
        raise ValueError('Preview bars must be a FIRST-LAST string')
    match = re.fullmatch(r'([1-9][0-9]{0,2})-([1-9][0-9]{0,2})', preview_bars)
    if not match or not 1 <= int(match[1]) <= int(match[2]) <= 256:
        raise ValueError('Preview bars must be FIRST-LAST within 1..256')
    if mode not in ('draft', 'final'):
        raise ValueError('Expanded demo mode must be draft or final')


SOURCE_INVENTORY = 'balag-source-package.json'
# Runtime is deliberately independent of accumulated compositions and reports.
# All helper code is small and includes transitive script imports/build metadata.
RUNTIME_INPUTS = ('pyproject.toml', 'uv.lock', 'README.md', 'LICENSE', 'src', 'native', 'scripts')
MAX_INVENTORY_BYTES = 2 * 1024 * 1024
MAX_TREE_BYTES = 2 * 1024 * 1024


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _source_path(name):
    path = _relative(name)
    if (set(path.parts) & PRIVATE_PARTS
            or any(part == '.env' or part.startswith('.env.') for part in path.parts)
            or name == SOURCE_INVENTORY):
        raise ValueError('Private or reserved source path')
    return name


def committed_source(inputs=(), *, root=None, commit=None):
    """Package runtime plus explicit committed inputs, ignoring export attributes.

    Inventory and all contents come from one captured commit, never working files.
    An explicit full commit hash supports pinned-engine recovery without changing
    the caller's checkout. Omitted commit captures HEAD as before.
    Inspect tree sizes BEFORE reading blobs or launching a provider. The manifest
    records SHA256, Git blob identities and commit; it is integrity metadata, not
    an independent signature or an attestation of remote execution.
    """
    cwd = Path(root) if root is not None else Path.cwd()
    if not isinstance(inputs, (tuple, list)) or len(inputs) > 128:
        raise ValueError('Declare a bounded list of source inputs')
    selectors = tuple(dict.fromkeys((*RUNTIME_INPUTS, *inputs)))
    for name in selectors:
        _source_path(name)
    if commit is None:
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=cwd,
                                         text=True, timeout=60).strip()
    else:
        validate_commit(commit)
        resolved = subprocess.check_output(['git', 'rev-parse', '--verify', commit + '^{commit}'],
                                            cwd=cwd, text=True, timeout=60).strip()
        if resolved != commit:
            raise ValueError('Pinned source must name the exact full commit')
    validate_commit(commit)
    tree = subprocess.Popen(['git', 'ls-tree', '-rlz', commit, '--',
                             *[':(literal)' + name for name in selectors]],
                            cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        listing = tree.stdout.read(MAX_TREE_BYTES + 1)
        if len(listing) > MAX_TREE_BYTES:
            raise ValueError('Selected source tree listing exceeds bounds')
        if tree.wait(timeout=60):
            raise ValueError('Cannot inspect committed source inputs')
    finally:
        tree.stdout.close()
        if tree.poll() is None:
            tree.kill()
            tree.wait()
    entries, found, total = [], set(), 0
    for record in listing.split(b'\0'):
        if not record:
            continue
        head, raw_name = record.split(b'\t', 1)
        mode, kind, oid, size = head.split()
        name = _source_path(raw_name.decode('utf-8'))
        if mode not in (b'100644', b'100755') or kind != b'blob':
            raise ValueError('Source inputs must be committed regular files: ' + name)
        size = int(size)
        total += size
        if len(entries) >= MAX_SOURCE_MEMBERS - 1 or total > MAX_SOURCE_BYTES:
            raise ValueError('Selected source exceeds transport bounds; reduce declared inputs')
        entries.append((name, oid.decode(), size, int(mode, 8) & 0o777))
        found.update(key for key in selectors if name == key or name.startswith(key + '/'))
    missing = set(selectors) - found
    if missing:
        raise ValueError('Missing committed source inputs: ' + ', '.join(sorted(missing)))
    files = []
    buffer = io.BytesIO()
    with gzip.GzipFile(filename='', fileobj=buffer, mode='wb', mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w|', format=tarfile.PAX_FORMAT) as packed:
            # One Git process, one bounded blob at a time; no per-file subprocess storm.
            process = subprocess.Popen(['git', 'cat-file', '--batch'], cwd=cwd,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)
            try:
                for name, oid, size, mode in sorted(entries):
                    process.stdin.write((oid + '\n').encode())
                    process.stdin.flush()
                    expected = f'{oid} blob {size}\n'.encode()
                    if process.stdout.readline(256) != expected:
                        raise ValueError('Unexpected committed blob header')
                    raw = process.stdout.read(size)
                    if len(raw) != size or process.stdout.read(1) != b'\n':
                        raise ValueError('Incomplete committed source blob')
                    files.append({'path': name, 'bytes': size, 'git_blob': oid,
                                  'sha256': hashlib.sha256(raw).hexdigest(), 'mode': mode})
                    member = tarfile.TarInfo(name)
                    member.size, member.mode = size, mode
                    packed.addfile(member, io.BytesIO(raw))
                process.stdin.close()
                if process.wait(timeout=60):
                    raise ValueError('Cannot read committed source')
            finally:
                if not process.stdin.closed:
                    process.stdin.close()
                process.stdout.close()
                if process.poll() is None:
                    process.kill()
                    process.wait()
            inventory = {'contract': 'render-source-package-v1', 'commit': commit,
                         'inputs': list(selectors), 'files': files, 'bytes': total}
            inventory['id'] = hashlib.sha256(_canonical(inventory)).hexdigest()
            raw = _canonical(inventory)
            if len(raw) > MAX_INVENTORY_BYTES or total + len(raw) > MAX_SOURCE_BYTES:
                raise ValueError('Source inventory exceeds transport bounds')
            member = tarfile.TarInfo(SOURCE_INVENTORY)
            member.size, member.mode = len(raw), 0o600
            packed.addfile(member, io.BytesIO(raw))
    archive = buffer.getvalue()
    if len(archive) > MAX_SOURCE_BYTES:
        raise ValueError('Compressed source package exceeds transport bounds')
    return archive, commit


def _verify_inventory(source, members, expected_commit):
    inventories = [member for member in members if member.name == SOURCE_INVENTORY]
    if not inventories:
        if expected_commit is not None:
            raise ValueError('Expected a manifested source package')
        return  # Historical pinned Git archives remain readable explicitly.
    member, = inventories
    if not member.isfile() or member.size > MAX_INVENTORY_BYTES:
        raise ValueError('Invalid source inventory')
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('Duplicate source inventory field')
            value[key] = item
        return value
    inventory = json.loads(source.extractfile(member).read(), object_pairs_hook=unique)
    if (not isinstance(inventory, dict)
            or set(inventory) != {'contract', 'commit', 'inputs', 'files', 'bytes', 'id'}
            or inventory['contract'] != 'render-source-package-v1'):
        raise ValueError('Unknown source inventory contract')
    validate_commit(inventory['commit'])
    if expected_commit is not None and inventory['commit'] != expected_commit:
        raise ValueError('Source package commit differs from dispatch')
    selectors = inventory['inputs']
    if (not isinstance(selectors, list) or not 1 <= len(selectors) <= 134
            or any(not isinstance(name, str) for name in selectors)
            or len(set(selectors)) != len(selectors)):
        raise ValueError('Invalid source input declaration')
    for name in selectors:
        _source_path(name)
    if inventory['id'] != hashlib.sha256(_canonical(
            {key: value for key, value in inventory.items() if key != 'id'})).hexdigest():
        raise ValueError('Source inventory identity mismatch')
    actual = {m.name: m for m in members if m.name != SOURCE_INVENTORY}
    rows = inventory['files']
    if not isinstance(rows, list) or len(rows) != len(actual):
        raise ValueError('Source inventory file count mismatch')
    seen, total = set(), 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'path', 'bytes', 'git_blob', 'sha256', 'mode'}:
            raise ValueError('Invalid source inventory file')
        name = _source_path(row['path'])
        if not any(name == key or name.startswith(key + '/') for key in selectors):
            raise ValueError('Source file outside declared inputs')
        m = actual.get(name)
        if (name in seen or m is None or not m.isfile() or type(row['bytes']) is not int
                or row['bytes'] != m.size or type(row['mode']) is not int
                or row['mode'] not in (0o644, 0o755) or row['mode'] != m.mode):
            raise ValueError('Source inventory membership mismatch')
        seen.add(name)
        total += m.size
        h = hashlib.sha256()
        git_hash = hashlib.sha1(f'blob {m.size}\0'.encode())
        with source.extractfile(m) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                h.update(chunk)
                git_hash.update(chunk)
        if h.hexdigest() != row['sha256'] or git_hash.hexdigest() != row['git_blob']:
            raise ValueError('Source file differs from inventory: ' + name)
    if type(inventory['bytes']) is not int or inventory['bytes'] != total:
        raise ValueError('Source inventory size mismatch')


def extract_source(archive, root, *, expected_commit=None):
    """Only bounded committed regular files; no traversal, links or local cache input."""
    root = Path(root).resolve()
    if expected_commit is not None:
        validate_commit(expected_commit)
    if not isinstance(archive, bytes) or not archive or len(archive) > MAX_SOURCE_BYTES:
        raise ValueError('Source archive size is outside the allowed bounds')
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as source:
        members, names, total = [], set(), 0
        for index, member in enumerate(source, start=1):
            if index > MAX_SOURCE_MEMBERS:
                raise ValueError('Too many source archive members')
            name = member.name.rstrip('/')
            _relative(name)
            if name in names or not (root / name).resolve().is_relative_to(root):
                raise ValueError('Duplicate or unsafe source archive path')
            names.add(name)
            if member.issym() and name == 'CLAUDE.md' and member.linkname == 'AGENTS.md':
                continue
            if not (member.isfile() or member.isdir()) or not 0 <= member.size <= MAX_SOURCE_BYTES:
                raise ValueError('Only bounded regular source files/directories are allowed')
            total += member.size
            if total > MAX_SOURCE_BYTES:
                raise ValueError('Expanded source archive exceeds the allowed bounds')
            members.append(member)
        _verify_inventory(source, members, expected_commit)
        source.extractall(root, members=members, filter='data')


def _public_pack_name(name):
    path = _relative(name)
    if (set(path.parts) & PRIVATE_PARTS
            or any(part == '.env' or part.startswith('.env.') for part in path.parts)):
        raise ValueError('Private caches or environment files cannot enter the artifact')
    return path


class _BoundedWriter:
    def __init__(self, stream):
        self.stream, self.size, self.digest = stream, 0, hashlib.sha256()

    def write(self, data):
        if self.size + len(data) > MAX_ARCHIVE_BYTES:
            raise ValueError('Compressed pack exceeds the allowed size')
        written = self.stream.write(data)
        if written != len(data):
            raise OSError('Short archive write')
        self.size += written
        self.digest.update(data)
        return written

    def flush(self):
        self.stream.flush()

    def tell(self):
        return self.size


def pack_output(output, archive_path, commit):
    """Write deterministic gzip/tar directly to disk, without buffering artifact bytes."""
    validate_commit(commit)
    output, archive_path = Path(output), Path(archive_path)
    if output.is_symlink() or not output.is_dir():
        raise ValueError('Builder did not produce a regular output directory')
    files, total = [], 0
    for index, path in enumerate(output.rglob('*'), start=1):
        if index > MAX_SOURCE_MEMBERS:
            raise ValueError('Too many output directory entries')
        name = path.relative_to(output).as_posix()
        _public_pack_name(name)
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Only regular, unlinked pack files are allowed')
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError('Pack file exceeds the allowed size')
        total += info.st_size
        if len(files) >= MAX_PACK_FILES or total > MAX_PACK_BYTES:
            raise ValueError('Pack exceeds the allowed file count or total size')
        files.append((name, path, info))
    if not files:
        raise ValueError('Builder produced an empty pack')
    created = False
    try:
        with archive_path.open('xb') as stream:
            created = True
            writer = _BoundedWriter(stream)
            with gzip.GzipFile(filename='', fileobj=writer, mode='wb', mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode='w|', format=tarfile.PAX_FORMAT) as packed:
                    for name, path, original in sorted(files):
                        member = tarfile.TarInfo(PREFIX + '/' + name)
                        member.size, member.mode = original.st_size, 0o600
                        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                        with os.fdopen(descriptor, 'rb') as source:
                            current = os.fstat(source.fileno())
                            if ((current.st_dev, current.st_ino, current.st_size, current.st_nlink)
                                    != (original.st_dev, original.st_ino, original.st_size, 1)):
                                raise ValueError('Pack file changed during preparation')
                            packed.addfile(member, source)
                            final = os.fstat(source.fileno())
                            if (final.st_size, final.st_mtime_ns) != (current.st_size, current.st_mtime_ns):
                                raise ValueError('Pack file changed while being archived')
            writer.flush()
        return {'commit': commit, 'files': len(files), 'bytes': writer.size,
                'sha256': writer.digest.hexdigest()}
    except BaseException:
        if created:
            archive_path.unlink(missing_ok=True)
        raise


def inspect_pack(path):
    """Check the downloaded inventory in streaming mode before publishing it."""
    if not 0 < Path(path).stat().st_size <= MAX_ARCHIVE_BYTES:
        raise ValueError('Compressed pack size is outside the allowed bounds')
    total, count, names = 0, 0, set()
    with tarfile.open(path, mode='r|gz') as packed:
        for member in packed:
            if not member.isfile() or not member.name.startswith(PREFIX + '/'):
                raise ValueError('Artifact must contain only prefixed regular files')
            name = member.name.removeprefix(PREFIX + '/')
            _public_pack_name(name)
            if name in names or not 0 <= member.size <= MAX_FILE_BYTES:
                raise ValueError('Duplicate or oversized artifact member')
            if (member.uid, member.gid, member.uname, member.gname, member.mtime, member.mode) != (0, 0, '', '', 0, 0o600):
                raise ValueError('Unexpected artifact owner or timestamp metadata')
            names.add(name)
            count += 1
            total += member.size
            if count > MAX_PACK_FILES or total > MAX_PACK_BYTES:
                raise ValueError('Artifact inventory exceeds the allowed bounds')
    if count < 1:
        raise ValueError('Empty artifact inventory')
    return count


def _receipt(receipt, expected_commit):
    if not isinstance(receipt, dict) or set(receipt) != {'commit', 'files', 'bytes', 'sha256'}:
        raise ValueError('Expected the final artifact receipt')
    if receipt['commit'] != expected_commit:
        raise ValueError('Remote artifact commit does not match the requested source')
    if type(receipt['files']) is not int or not 1 <= receipt['files'] <= MAX_PACK_FILES:
        raise ValueError('Invalid artifact file count')
    if type(receipt['bytes']) is not int or not 0 < receipt['bytes'] <= MAX_ARCHIVE_BYTES:
        raise ValueError('Invalid artifact byte count')
    if not isinstance(receipt['sha256'], str) or re.fullmatch('[0-9a-f]{64}', receipt['sha256']) is None:
        raise ValueError('Invalid artifact SHA256')


def stream_pack(path, receipt):
    if not isinstance(receipt, dict):
        raise ValueError('Expected the final artifact receipt')
    validate_commit(receipt.get('commit'))
    _receipt(receipt, receipt['commit'])
    digest, total = hashlib.sha256(), 0
    with Path(path).open('rb') as source:
        while chunk := source.read(CHUNK_BYTES):
            total += len(chunk)
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError('Artifact stream exceeds the allowed bounds')
            digest.update(chunk)
            yield chunk
    if total != receipt['bytes'] or digest.hexdigest() != receipt['sha256']:
        raise ValueError('Artifact changed before transport completed')
    yield receipt


def receive_pack(items, destination, expected_commit):
    """Hash bounded chunks as they arrive, validate the final receipt, atomically publish."""
    validate_commit(expected_commit)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary, receipt, total, previous, chunks = None, None, 0, CHUNK_BYTES, 0
    digest = hashlib.sha256()
    iterator = iter(items)
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            for item in iterator:
                if receipt is not None:
                    raise ValueError('Remote stream continued after its final receipt')
                if isinstance(item, bytes):
                    chunks += 1
                    if not item or len(item) > CHUNK_BYTES or previous != CHUNK_BYTES:
                        raise ValueError('Invalid artifact chunk boundary')
                    if chunks > (MAX_ARCHIVE_BYTES + CHUNK_BYTES - 1) // CHUNK_BYTES:
                        raise ValueError('Too many artifact chunks')
                    total += len(item)
                    if total > MAX_ARCHIVE_BYTES:
                        raise ValueError('Artifact stream exceeds the allowed bounds')
                    stream.write(item)
                    digest.update(item)
                    previous = len(item)
                else:
                    _receipt(item, expected_commit)
                    receipt = item
            stream.flush()
            os.fsync(stream.fileno())
        if receipt is None or total != receipt['bytes'] or digest.hexdigest() != receipt['sha256']:
            raise ValueError('Artifact stream is incomplete or fails its receipt')
        if inspect_pack(temporary) != receipt['files']:
            raise ValueError('Artifact inventory does not match its receipt')
        os.replace(temporary, destination)
        return receipt
    finally:
        close = getattr(iterator, 'close', None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)
