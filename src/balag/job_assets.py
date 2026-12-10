"""Portable promoted sample snapshots; private provenance never leaves the controller."""
from pathlib import Path
import re

from . import assets
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .instrument_assets import sample_ids

POLICY = 'promoted-samples-reference-excluded-at-snapshot-v1'


def consumed_ids(project):
    """One portable closure for existing instrument samples plus explicit IRs."""
    from .ir_assets23 import ir_ids
    return set().union(*(sample_ids(patch) for patch in project.instruments.values())) | ir_ids(project)


def snapshot(project, destination):
    # Import lazily to keep jobs -> job_assets free of an initialization cycle.
    from .jobs import MAX_METADATA, MAX_TOTAL, _hash_file, _json
    ids = sorted(consumed_ids(project))
    from .ir_assets23 import project_bindings
    project_bindings(project)
    if not ids:
        return {}
    # Bound the original registry before the existing asset policy reads it.
    read_json(project.root / '.balag-cache/manifest.json', MAX_METADATA)
    cache = destination / 'source/.balag-cache'
    (cache / 'samples').mkdir(parents=True)
    portable, private, inventory, total = {}, {}, {}, 0
    for sample_id in ids:
        record = assets.load_asset(project.root, sample_id)
        if record['kind'] != 'sample':
            raise BalagError('Only promoted samples may enter a durable audition job.')
        source = project.root / record['path']
        suffix = source.suffix.lower()
        if not re.fullmatch(r'\.[a-z0-9]{1,10}', suffix):
            suffix = '.audio'
        path = '.balag-cache/samples/' + record['sha256'] + suffix
        target = destination / 'source' / path
        if not target.exists():
            with target.open('xb') as output:
                value = _hash_file(source, copy_to=output)
            if value['sha256'] != record['sha256']:
                raise BalagError('Sample changed while snapshotting; no job was published.')
            inventory[path] = value['sha256']
            total += value['bytes']
            if total > MAX_TOTAL:
                raise BalagError('Sample snapshot exceeds its byte bound.')
        private[sample_id] = record
        lineage = {'kind': POLICY, 'original_record_sha256': digest(record),
            'provenance_sha256': digest(record['provenance']),
            'processing_chain_sha256': digest(record['processing_chain'])}
        if record['provenance'].get('kind') == POLICY:
            existing = record['provenance']
            if (set(existing) != set(lineage) or record['processing_chain'] != []
                    or any(not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v)
                           for k, v in existing.items() if k != 'kind')):
                raise BalagError('Portable sample lineage has an unknown shape.')
            # A new job/variant of an authenticated portable source preserves
            # the original hashes, rather than wrapping that provenance again.
            lineage = dict(existing)
        portable[sample_id] = {'id': sample_id, 'kind': 'sample', 'path': path,
            'sha256': record['sha256'], 'size_bytes': target.stat().st_size,
            'provenance': lineage,
            'processing_chain': []}
    raw = _json({'version': 1, 'assets': portable})
    (cache / 'manifest.json').write_bytes(raw)
    import hashlib
    inventory['.balag-cache/manifest.json'] = hashlib.sha256(raw).hexdigest()
    # This record is intentionally not on the transfer allowlist. Hashes in the
    # portable registry preserve lineage without transmitting prompts or paths.
    (destination / 'private-assets.json').write_bytes(_json({'policy': POLICY, 'assets': private}))
    return inventory


def allowed(path):
    return path == '.balag-cache/manifest.json' or bool(re.fullmatch(
        r'\.balag-cache/samples/[a-f0-9]{64}\.[a-z0-9]{1,10}', path))


def verify(root, project, inventory):
    from .jobs import MAX_METADATA, MAX_TOTAL, _hash_file
    if not isinstance(inventory, dict) or len(inventory) > 128:
        raise BalagError('Invalid audition sample inventory.')
    total = 0
    for name, expected in inventory.items():
        if not isinstance(name, str) or not allowed(name):
            raise BalagError('Invalid audition sample path.')
        path = root / 'source' / name
        # All cache parents must be real directories, including empty registries.
        from .authoring import _directory
        _directory(path.parent)
        value = _hash_file(path)
        total += value['bytes']
        if value['sha256'] != expected or total > MAX_TOTAL:
            raise BalagError('Audition sample bytes differ from the bound snapshot.')
    ids = consumed_ids(project)
    from .ir_assets23 import project_bindings
    project_bindings(project, root=root / 'source')
    if not ids and not inventory:
        return
    manifest = read_json(root / 'source/.balag-cache/manifest.json', MAX_METADATA)
    if set(manifest) != {'version', 'assets'} or manifest['version'] != 1 or set(manifest['assets']) != ids:
        raise BalagError('Audition sample registry differs from source sample IDs.')
    required = {'.balag-cache/manifest.json'}
    for sample_id, record in manifest['assets'].items():
        provenance = record.get('provenance', {})
        if (set(record) != {'id', 'kind', 'path', 'sha256', 'size_bytes', 'provenance', 'processing_chain'}
                or record['id'] != sample_id or record['kind'] != 'sample'
                or record['processing_chain'] != [] or provenance.get('kind') != POLICY
                or set(provenance) != {'kind', 'original_record_sha256', 'provenance_sha256', 'processing_chain_sha256'}
                or any(not isinstance(v, str) or not re.fullmatch(r'[a-f0-9]{64}', v)
                       for k, v in provenance.items() if k != 'kind')
                or record['path'] not in inventory
                or inventory[record['path']] != record['sha256']
                or Path(record['path']).stem != record['sha256']
                or (root / 'source' / record['path']).stat().st_size != record['size_bytes']):
            raise BalagError('Invalid portable sample lineage or content binding.')
        required.add(record['path'])
    if required != set(inventory):
        raise BalagError('Audition sample inventory includes unconsumed material.')
