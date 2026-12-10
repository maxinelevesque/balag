"""Bounded immutable job checkpoint transfer; no provider, DSP or cloud storage."""
import gzip
import ctypes
import errno
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .render_journal import _atomic_json

MAX_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 512


def _publish_new(source, output):
    """Atomic no-overwrite publication across two explicitly bound parents."""
    source_parent, target_parent = _directory(source.parent), _directory(output.parent)
    first = os.open(source_parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        second = os.open(target_parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            library = ctypes.CDLL(None, use_errno=True)
            rename = library.renameat2
            rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            rename.restype = ctypes.c_int
            if rename(first, os.fsencode(source.name), second, os.fsencode(output.name), 1):
                code = ctypes.get_errno()
                if code in (errno.EEXIST, errno.ENOTEMPTY):
                    raise BalagError('Checkpoint destination exists; nothing was overwritten.')
                raise BalagError('Cannot atomically publish the checkpoint.')
        finally:
            os.close(second)
    finally:
        os.close(first)


def _allowed(name):
    p = PurePosixPath(name)
    if (not isinstance(name, str) or len(name) > 256 or '\\' in name
            or p.is_absolute() or p.as_posix() != name or '..' in p.parts):
        return False
    if name in ('request.json', 'bundle.json', 'worker-result.json'):
        return True
    from .job_native import allowed as native_allowed
    if native_allowed(name):
        return True
    from .job_cache import allowed as cache_allowed
    if cache_allowed(name):
        return True
    from .job_spatial import allowed_input
    from .spatial_job_cache import allowed as spatial_cache_allowed
    if allowed_input(name) or spatial_cache_allowed(name):
        return True
    from .job_assets import allowed
    if name.startswith('source/') and allowed(name.removeprefix('source/')):
        return True
    if len(p.parts) == 2 and p.parts[0] == 'stages':
        return p.name in {stage + '.json' for stage in jobs.STAGES}
    if len(p.parts) == 3 and p.parts[0] == 'objects':
        return bool(re.fullmatch(r'[a-f0-9]{32}', p.parts[1])
                    and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', p.parts[2]))
    return (p.parts[0] == 'source' and (name in {'source/' + n for n in
        ('balag.toml', 'patterns.toml', 'arrangement.toml')}
        or len(p.parts) == 3 and p.parts[1] == 'instruments' and p.suffix == '.toml'
        and bool(re.fullmatch(r'[a-z][a-z0-9_-]{0,47}\.toml', p.name))))


def export_job(directory, output, *, retain_raw=False):
    if type(retain_raw) is not bool:
        raise BalagError('retain_raw must be an explicit boolean.')
    output = Path(output).absolute()
    _directory(output.parent)
    with jobs._locked(directory) as root:
        request = jobs._request(root)
        current = jobs._inspect(root, request)
        names = ['request.json'] + ['source/' + n for n in request['source_files_sha256']]
        names += ['source/' + n for n in request.get('asset_files_sha256', {})]
        names += ['native/' + n for n in (request.get('native_dependency') or {}).get('files_sha256', {})]
        names += list(request.get('spatial', {}).get('input_files', {}))
        previous = None
        for stage in current['verified_stages']:
            receipt = jobs._stage(root, stage, request, previous)
            previous = receipt['receipt_id']
            names += ['stages/' + stage + '.json']
            names += ['objects/' + receipt['object'] + '/' + name for name in receipt['files']]
        if (root / 'worker-result.json').exists() or (root / 'worker-result.json').is_symlink():
            read_json(root / 'worker-result.json', jobs.MAX_METADATA)
            names.append('worker-result.json')
        if len(names) > MAX_MEMBERS - 1:
            raise BalagError('Job checkpoint has too many files.')
        with tempfile.TemporaryDirectory(prefix='.job-export-', dir=output.parent) as temporary:
            frozen = Path(temporary)
            inventory, total = {}, 0
            for name in names:
                if not _allowed(name):
                    raise BalagError('Unsafe checkpoint source path.')
                path = frozen / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('xb') as destination:
                    inventory[name] = jobs._hash_file(root / name, copy_to=destination)
                total += inventory[name]['bytes']
                if total > MAX_BYTES:
                    raise BalagError('Job checkpoint exceeds 512 MiB.')
            # Complete stages are enough for resuming the same audition. Optional
            # raw retention enables later cross-variant reuse after listening.
            if retain_raw or 'render' not in current['verified_stages']:
                from .job_cache import freeze
                cache_names = freeze(root, request, frozen,
                                     maximum=max(0, MAX_BYTES - total - jobs.MAX_METADATA),
                                     max_files=max(0, MAX_MEMBERS - 1 - len(names)))
                if len(names) + len(cache_names) > MAX_MEMBERS - 1:
                    raise BalagError('Raw checkpoint has too many files.')
                for name in cache_names:
                    inventory[name] = jobs._hash_file(frozen / name)
                    total += inventory[name]['bytes']
                names += cache_names
            if 'spatial' in request and 'audition' not in current['verified_stages']:
                from .spatial_job_cache import freeze as freeze_spatial
                cache_names = freeze_spatial(root, request, frozen,
                    maximum=max(0, MAX_BYTES - total - jobs.MAX_METADATA),
                    max_files=max(0, MAX_MEMBERS - 1 - len(names)))
                for name in cache_names:
                    inventory[name] = jobs._hash_file(frozen / name)
                    total += inventory[name]['bytes']
                names += cache_names
            bundle = jobs._seal({'contract': 'audition-checkpoint-v1', 'job_id': request['job_id'],
                'files': inventory, 'omitted_invalid': current['invalid']}, 'bundle_id')
            metadata = jobs._json(bundle)
            if total + len(metadata) > MAX_BYTES:
                raise BalagError('Job checkpoint plus metadata exceeds its bound.')
            (frozen / 'bundle.json').write_bytes(metadata)
            packed = frozen / 'checkpoint.tar.gz'
            with packed.open('xb') as raw:
                with gzip.GzipFile(filename='', fileobj=raw, mode='wb', mtime=0) as zipped:
                    with tarfile.open(fileobj=zipped, mode='w|', format=tarfile.USTAR_FORMAT) as archive:
                        for name in sorted([*names, 'bundle.json']):
                            info = tarfile.TarInfo(name)
                            info.size, info.mode = (frozen / name).stat().st_size, 0o600
                            with (frozen / name).open('rb') as source:
                                archive.addfile(info, source)
            if packed.stat().st_size > MAX_BYTES:
                raise BalagError('Compressed checkpoint exceeds 512 MiB.')
            value = jobs._hash_file(packed, maximum=MAX_BYTES)
            # Exclusive create preserves existing outputs, including racing files.
            with output.open('xb') as destination, packed.open('rb') as source:
                try:
                    shutil.copyfileobj(source, destination, 1024 * 1024)
                    destination.flush()
                    os.fsync(destination.fileno())
                except BaseException:
                    output.unlink(missing_ok=True)
                    raise
            return {'job_id': request['job_id'], 'bundle_id': bundle['bundle_id'], **value}


def import_job(archive_path, output, *, expected_job_id, expected_sha256):
    """Verify an externally bound checkpoint and publish a new job directory."""
    if not all(isinstance(v, str) and re.fullmatch(r'[a-f0-9]{64}', v)
               for v in (expected_job_id, expected_sha256)):
        raise BalagError('Checkpoint transfer requires exact job and archive SHA256 identities.')
    output = Path(output).absolute()
    parent = _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise BalagError('Checkpoint import requires a new destination.')
    stage = Path(tempfile.mkdtemp(prefix='.job-import-', dir=parent))
    try:
        # Freeze the exact inspected bytes before extraction; never reread an unbound source.
        packed = stage / 'incoming.tar.gz'
        with packed.open('xb') as destination:
            row = jobs._hash_file(Path(archive_path), copy_to=destination, maximum=MAX_BYTES)
        if row['sha256'] != expected_sha256 or row['bytes'] > MAX_BYTES:
            raise BalagError('Checkpoint archive does not match its transfer receipt.')
        job = stage / 'job'
        job.mkdir()
        names, total = set(), 0
        with gzip.open(packed, 'rb') as archive:
            while True:
                header = archive.read(512)
                if header == bytes(512):
                    # Consume only bounded zero padding; refuse concatenated hidden data.
                    padding = 512
                    while block := archive.read(8192):
                        padding += len(block)
                        # tarfile writes two end blocks, then rounds its record
                        # to 10 KiB. With one preceding block in a record the
                        # valid zero trailer is 10.5 KiB, not at most 10 KiB.
                        if padding > 10752 or any(block):
                            raise BalagError('Invalid checkpoint archive trailer.')
                    break
                if len(header) != 512:
                    raise BalagError('Truncated checkpoint archive header.')
                member = tarfile.TarInfo.frombuf(header, encoding='utf-8', errors='strict')
                if (len(names) >= MAX_MEMBERS or member.type != tarfile.REGTYPE
                        or not _allowed(member.name) or member.name in names
                        or not 0 < member.size <= jobs.MAX_FILE
                        or (member.uid, member.gid, member.uname, member.gname, member.mtime, member.mode)
                           != (0, 0, '', '', 0, 0o600)):
                    raise BalagError('Invalid checkpoint archive inventory.')
                names.add(member.name)
                total += member.size
                if total > MAX_BYTES:
                    raise BalagError('Checkpoint expansion exceeds its bound.')
                target = job / member.name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as destination:
                    remaining = member.size
                    while remaining:
                        block = archive.read(min(remaining, 1024 * 1024))
                        if not block:
                            raise BalagError('Truncated checkpoint file.')
                        destination.write(block)
                        remaining -= len(block)
                padding = archive.read((-member.size) % 512)
                if len(padding) != (-member.size) % 512 or any(padding):
                    raise BalagError('Invalid checkpoint file padding.')
        bundle = jobs._unseal(read_json(job / 'bundle.json', jobs.MAX_METADATA), 'bundle_id')
        if (set(bundle) != {'contract', 'job_id', 'files', 'omitted_invalid', 'bundle_id'}
                or bundle['contract'] != 'audition-checkpoint-v1' or bundle['job_id'] != expected_job_id
                or set(bundle['files']) != names - {'bundle.json'}):
            raise BalagError('Checkpoint manifest does not bind this job/inventory.')
        for name, expected in bundle['files'].items():
            if jobs._hash_file(job / name) != expected:
                raise BalagError('Checkpoint file fails its inventory hash.')
        for child in ('stages', 'objects'):
            (job / child).mkdir(exist_ok=True)
        (job / 'job.lock').touch(mode=0o600)
        request = jobs._request(job)
        if request['job_id'] != expected_job_id:
            raise BalagError('Checkpoint source does not match the requested job.')
        state = jobs._inspect(job, request)
        if state['state'] == 'invalid':
            raise BalagError('Imported checkpoint stage validation failed.')
        from .job_spatial import allowed_input
        from .spatial_job_cache import verify_inventory
        if {n for n in names if allowed_input(n)} != set(request.get('spatial', {}).get('input_files', {})):
            raise BalagError('Spatial input inventory differs from the requested dedicated assets.')
        verify_inventory(job, request, names)
        (job / 'bundle.json').unlink()
        _publish_new(job, output)
        return state
    except (EOFError, tarfile.TarError, UnicodeError) as error:
        raise BalagError('Invalid checkpoint encoding or tar header.') from error
    finally:
        shutil.rmtree(stage)


def adopt_checkpoint(directory, archive_path, *, expected_sha256, dispatched_receipts, dispatched_cache=None,
                     dispatched_spatial_cache=None):
    """Merge a worker return only if the local verified prefix has not advanced."""
    with jobs._locked(directory, write=True) as root:
        request = jobs._request(root)
        state = jobs._inspect(root, request)
        current = {name: row['receipt_id'] for name, row in state['verified_stages'].items()}
        if current != dispatched_receipts:
            raise BalagError('Local job advanced since dispatch; preserve this worker return separately.')
        from .job_cache import dispatch_identity
        if dispatch_identity(root) != dispatched_cache:
            raise BalagError('Local raw cache advanced since dispatch; preserve this return separately.')
        from .spatial_job_cache import dispatch_identity as spatial_dispatch_identity
        if spatial_dispatch_identity(root) != dispatched_spatial_cache:
            raise BalagError('Local receiver cache advanced since dispatch; preserve this return separately.')
        with tempfile.TemporaryDirectory(prefix='.job-return-', dir=root) as folder:
            imported = Path(folder) / 'imported'
            imported_state = import_job(archive_path, imported, expected_job_id=request['job_id'],
                                       expected_sha256=expected_sha256)
            incoming = {name: row['receipt_id'] for name, row in imported_state['verified_stages'].items()}
            if any(incoming.get(name) != value for name, value in current.items()):
                raise BalagError('Worker return changed an already verified stage.')
            # Cache validation and spatial audition receipts depend on the
            # imported canonical objects. Freeze/verify everything before moving
            # any of those objects into the destination job.
            raw_names, spatial_names = [], []
            raw_frozen = Path(folder) / 'cache-return'
            spatial_frozen = Path(folder) / 'spatial-return'
            if (imported / 'cache-binding.json').exists():
                from .job_cache import freeze
                raw_frozen.mkdir()
                raw_names = freeze(imported, request, raw_frozen, maximum=MAX_BYTES)
            if (imported / 'spatial-cache').exists():
                from .spatial_job_cache import freeze as freeze_spatial
                spatial_frozen.mkdir()
                spatial_names = freeze_spatial(imported, request, spatial_frozen, maximum=MAX_BYTES)
            receipts = []
            previous = None
            for name in imported_state['verified_stages']:
                receipt = jobs._stage(imported, name, request, previous)
                previous = receipt['receipt_id']
                receipts.append((name, receipt))
            for name, receipt in receipts:
                if name in current:
                    continue
                source = imported / 'objects' / receipt['object']
                target = root / 'objects' / receipt['object']
                _publish_new(source, target)
                descriptor = os.open(root / 'stages', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    _atomic_json(descriptor, name + '.json', receipt, jobs.MAX_METADATA)
                finally:
                    os.close(descriptor)
            for relative in raw_names:
                target = root / relative
                target.parent.mkdir(exist_ok=True)
                _directory(target.parent)
                os.replace(raw_frozen / relative, target)
            if spatial_names:
                # Publish the generation index before selecting its pointer.
                spatial_names.sort(key=lambda n: (n.endswith('/current.json'), n.endswith('/index.json')))
                for relative in spatial_names:
                    target = root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _directory(target.parent)
                    if target.exists() and not relative.endswith(('/index.json', '/current.json')):
                        if jobs._hash_file(target) != jobs._hash_file(spatial_frozen / relative):
                            raise BalagError('Immutable receiver cache member conflicts; original bytes were preserved.')
                        continue
                    os.replace(spatial_frozen / relative, target)
            if (imported / 'worker-result.json').exists():
                value = read_json(imported / 'worker-result.json', jobs.MAX_METADATA)
                descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    _atomic_json(descriptor, 'worker-result.json', value, jobs.MAX_METADATA)
                finally:
                    os.close(descriptor)
            return jobs._inspect(root, request)
