"""Source/runtime-bound completed raw nodes for durable audition checkpoints."""
import os
from pathlib import Path

from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import load
from .render_journal import (INDEX_NAME, MAX_INDEX_BYTES, RenderJournal, _NAME,
                             _wav_receipt, _valid_receipt)


def _binding(request, runtime):
    return {'contract': 'audition-raw-cache-v1', 'job_id': request['job_id'],
            'implementation': request['implementation']['identity'], 'runtime': runtime}


def journal(root, request, runtime, source_commit):
    from .jobs import MAX_METADATA, _json
    binding = _binding(request, runtime)
    path = root / 'cache-binding.json'
    if path.exists() or path.is_symlink():
        if read_json(path, MAX_METADATA) != binding:
            raise BalagError('Raw render cache belongs to a different job or runtime.')
    else:
        path.write_bytes(_json(binding))
    project = load(root / 'source')
    value = RenderJournal(root / 'render-cache', root / 'render-progress.json',
        sample_rate=project.config['sample_rate'],
        frames=round(project.duration_seconds * project.config['sample_rate']),
        source_commit=source_commit, project_hash=request['source_id'])
    value.verify_cache()
    return value


def freeze(root, request, destination, *, maximum, max_files=4098):
    """Copy verified cache nodes only; preserve corrupt originals as evidence.

    Recovery is best effort within the transfer budget. The reconstructed index
    never advertises omitted/corrupt nodes. No incomplete oscillator/filter state
    is represented as a complete audio node.
    """
    from .jobs import MAX_METADATA, _hash_file, _json
    if type(max_files) is not int or not 0 <= max_files <= 4098:
        raise BalagError('Invalid raw-cache file budget.')
    binding_path = root / 'cache-binding.json'
    if not binding_path.exists():
        return []
    binding = read_json(binding_path, MAX_METADATA)
    if binding != _binding(request, binding.get('runtime')) or not isinstance(binding.get('runtime'), dict) or not binding['runtime']:
        raise BalagError('Invalid raw cache binding.')
    cache = _directory(root / 'render-cache')
    try:
        index = read_json(cache / INDEX_NAME, MAX_INDEX_BYTES)
    except (OSError, ValueError, BalagError):
        return []
    project = load(root / 'source')
    rate, frames = project.config['sample_rate'], round(project.duration_seconds * project.config['sample_rate'])
    if (set(index) != {'schema_version', 'sample_rate', 'frames', 'entries'}
            or index['schema_version'] != 1 or index['sample_rate'] != rate or index['frames'] != frames
            or not isinstance(index['entries'], dict) or len(index['entries']) > 4096):
        raise BalagError('Invalid raw render cache inventory.')
    descriptor = os.open(cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    names, kept, total = [], {}, 0
    try:
        for name, expected in sorted(index['entries'].items()):
            if len(names) >= max(0, max_files - 2):
                break
            if not _valid_receipt(name, expected, rate, frames):
                continue
            if total + expected['bytes'] > max(0, maximum - 256 * 1024):
                continue
            try:
                actual = _wav_receipt(descriptor, name, rate, frames)
            except (OSError, ValueError):
                continue
            if actual != expected:
                continue
            relative = 'render-cache/' + name
            path = destination / relative
            path.parent.mkdir(exist_ok=True)
            with path.open('xb') as output:
                copied = _hash_file(cache / name, copy_to=output)
            if copied != {k: actual[k] for k in ('sha256', 'bytes')}:
                raise BalagError('Raw cache changed during checkpoint export.')
            total += actual['bytes']
            kept[name] = actual
            names.append(relative)
    finally:
        os.close(descriptor)
    if not names:
        return []
    (destination / 'cache-binding.json').write_bytes(_json(binding))
    (destination / 'render-cache' / INDEX_NAME).write_bytes(_json({**index, 'entries': kept}))
    return [*names, 'cache-binding.json', 'render-cache/' + INDEX_NAME]


def allowed(name):
    return name == 'cache-binding.json' or name == 'render-cache/' + INDEX_NAME or (
        name.startswith('render-cache/') and '/' not in name.removeprefix('render-cache/')
        and _NAME.fullmatch(Path(name).name) is not None)


def dispatch_identity(root):
    """Small optimistic-concurrency token, not proof of valid audio nodes."""
    from .jobs import _hash_file
    from .project import digest
    binding = root / 'cache-binding.json'
    if not binding.exists():
        return None
    return digest({'binding': _hash_file(binding),
                   'index': _hash_file(root / 'render-cache' / INDEX_NAME)})
