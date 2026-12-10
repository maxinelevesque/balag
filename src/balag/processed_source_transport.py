"""Explicit processed-source capsules with a typed empty-pattern source role.

Ordinary source jobs and their renderer fingerprints are unchanged. The legacy
checkpoint reader continues to refuse this distinct family. All audio/native/
cache artifacts remain nonempty; only source/patterns.toml may have zero bytes,
and the complete immutable source/request must validate before publication.
"""
import gzip
import hashlib
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .context import _read, MAX_SOURCE_FILE
from .errors import BalagError
from .job_transport import _allowed, _publish_new, MAX_BYTES, MAX_MEMBERS
from .processed_source import _plan as _source_plan
from .project import load

CONTRACT = 'processed-source-checkpoint-v1'
EMPTY_SOURCE = 'source/patterns.toml'


def _file(root, name, *, copy_to=None):
    if name != EMPTY_SOURCE:
        return jobs._hash_file(root / name, copy_to=copy_to)
    raw = _read(root / name, MAX_SOURCE_FILE)
    if copy_to is not None:
        copy_to.write(raw)
    return {'bytes':len(raw), 'sha256':hashlib.sha256(raw).hexdigest()}


def export_job(directory, output, *, retain_raw=False, max_bytes=MAX_BYTES):
    if type(retain_raw) is not bool:
        raise BalagError('retain_raw must be an explicit boolean.')
    if type(max_bytes) is not int or not 1024**2 <= max_bytes <= MAX_BYTES:
        raise BalagError('Processed source export byte bound must be1..512MiB.')
    output = Path(output).absolute()
    _directory(output.parent)
    with jobs._locked(directory) as root:
        request = jobs._request(root)
        _source_plan(root, request, load(root / 'source'))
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
                    inventory[name] = _file(root, name, copy_to=destination)
                total += inventory[name]['bytes']
                if total > max_bytes:
                    raise BalagError('Job checkpoint exceeds 512 MiB.')
            # Complete stages are enough for resuming the same audition. Optional
            # raw retention enables later cross-variant reuse after listening.
            if retain_raw or 'render' not in current['verified_stages']:
                from .job_cache import freeze
                cache_names = freeze(root, request, frozen,
                                     maximum=max(0, max_bytes - total - jobs.MAX_METADATA),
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
                    maximum=max(0, max_bytes - total - jobs.MAX_METADATA),
                    max_files=max(0, MAX_MEMBERS - 1 - len(names)))
                for name in cache_names:
                    inventory[name] = jobs._hash_file(frozen / name)
                    total += inventory[name]['bytes']
                names += cache_names
            bundle = jobs._seal({'contract': CONTRACT, 'job_id': request['job_id'],
                'files': inventory, 'omitted_invalid': current['invalid']}, 'bundle_id')
            metadata = jobs._json(bundle)
            if total + len(metadata) > max_bytes:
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
            if packed.stat().st_size > max_bytes:
                raise BalagError('Compressed checkpoint exceeds 512 MiB.')
            value = jobs._hash_file(packed, maximum=max_bytes)
            # Exclusive create preserves existing outputs, including racing files.
            with output.open('xb') as destination, packed.open('rb') as source:
                try:
                    shutil.copyfileobj(source, destination, 1024 * 1024)
                    destination.flush()
                    os.fsync(destination.fileno())
                except BaseException:
                    output.unlink(missing_ok=True)
                    raise
            return {'contract': CONTRACT, 'job_id': request['job_id'], 'bundle_id': bundle['bundle_id'], 'maximum_bytes':max_bytes, **value}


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
                        or not 0 <= member.size <= jobs.MAX_FILE
                        or (member.size == 0 and member.name != EMPTY_SOURCE)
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
                or bundle['contract'] != CONTRACT or bundle['job_id'] != expected_job_id
                or set(bundle['files']) != names - {'bundle.json'}):
            raise BalagError('Checkpoint manifest does not bind this job/inventory.')
        for name, expected in bundle['files'].items():
            if _file(job, name) != expected:
                raise BalagError('Checkpoint file fails its inventory hash.')
        for child in ('stages', 'objects'):
            (job / child).mkdir(exist_ok=True)
        (job / 'job.lock').touch(mode=0o600)
        request = jobs._request(job)
        _source_plan(job, request, load(job / 'source'))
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


