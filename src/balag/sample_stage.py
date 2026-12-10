"""Atomically attach the consumed owned asset closure to a NEW ordinary source."""
import copy
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from .authoring import _directory, _write_files
from .bounded_io import read_regular
from .context import _source_snapshot
from .errors import BalagError
from .project import digest, load

SIDECARS = ('composition.json', 'COMPOSITION.md', 'music-recipe.json', 'authored-notes.json',
    'music-compile.json', 'context.json', 'source-format.json', 'capture.json',
    'sample-map.json', 'sample-capture.json',
    'history/composition.json', 'history/COMPOSITION.md')


def stage(source, pool, output):
    from . import assets, jobs
    from .job_assets import consumed_ids, snapshot, verify
    from .job_transport import _publish_new
    from .sampler16 import resolve_track
    source, pool = _directory(source), _directory(pool)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if (output.exists() or output.is_symlink()
            or any(output == root or output.is_relative_to(root) for root in (source, pool))):
        raise BalagError('Owned asset staging needs a new source outside both input directories.')
    project, files = _source_snapshot(source)
    source_hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
    sidecars, total = {}, 0
    for name in SIDECARS:
        if not os.path.lexists(source / name):
            continue
        _directory((source / name).parent)
        raw = read_regular(source / name, 2 * 1024 * 1024)
        total += len(raw)
        if total > 16 * 1024 * 1024:
            raise BalagError('Owned-source sidecars exceed16MiB.')
        sidecars[name] = raw
    asset_project = copy.deepcopy(project)
    asset_project.root = pool
    ids = sorted(consumed_ids(project))
    # Reference exclusions apply to the source being materialized as well as the
    # supplied pool and final destination ancestors. Moving roots is not a bypass.
    for name in ids:
        record = assets.load_asset(pool, name)
        assets.verify_sample_source(source, pool / record['path'])
    temporary = Path(tempfile.mkdtemp(prefix='.owned-source-', dir=output.parent))
    try:
        material = temporary / 'source'
        material.mkdir()
        _write_files(material, files | sidecars)
        inventory = snapshot(asset_project, temporary)
        verify(temporary, asset_project, inventory)
        staged = load(material)
        if staged.identity != project.identity:
            raise BalagError('Asset staging changed ordinary source semantics.')
        plans = {t['id']: resolve_track(staged, t)['selection_id'] for t in staged.tracks
            if 'multisample' in staged.instruments[t['instrument']]}
        reread, current = _source_snapshot(source)
        if reread.identity != project.identity or current != files:
            raise BalagError('Source changed during owned asset staging; output refused.')
        for name, raw in sidecars.items():
            if read_regular(source / name, 2 * 1024 * 1024) != raw:
                raise BalagError('Source sidecar changed during owned asset staging.')
        for name in ids:
            record = assets.load_asset(pool, name)
            assets.verify_sample_source(source, pool / record['path'])
        receipt = {'contract': 'owned-asset-source-v1', 'source_id': project.identity,
            'renderer_source_files_sha256': source_hashes,
            'sidecars_sha256': {name: hashlib.sha256(raw).hexdigest() for name, raw in sidecars.items()},
            'asset_files_sha256': inventory, 'asset_ids': ids, 'sampler_selection_ids': plans,
            'scope': 'Unchanged ordinary source with verified consumed promoted assets and portable lineage; no audio was rendered or judged.'}
        receipt['stage_id'] = digest(receipt)
        (material / 'sample-stage.json').write_bytes(jobs._json(receipt))
        _publish_new(material, output)
    finally:
        shutil.rmtree(temporary)
    return {'contract': 'owned-asset-source-inspection-v1', 'stage_id': receipt['stage_id'],
        'source_id': receipt['source_id'], 'source': str(output), 'consumed_assets': len(ids),
        'asset_files': len(inventory), 'preserved_sidecars': len(sidecars), 'scope': receipt['scope']}
