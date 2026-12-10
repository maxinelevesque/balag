"""Private invocation directories beneath one immutable logical dispatch slot.

Modal can retry a preempted invocation with identical arguments. Complete
publications replay; incomplete physical attempts stay intact. Audio contracts
and content-cache identities remain those of the pinned music engine.
"""

import json
from pathlib import Path
import re
import uuid

LIMIT = 16
IDENTITY = re.compile('[a-f0-9]{32}\\Z')


def content(value):
    """Ignore only invocation-local receipt bindings and audio locations."""
    if isinstance(value,list):
        return [content(v) for v in value]
    if isinstance(value,dict):
        receipt = {'policy','content','outcome','binding'} <= value.keys()
        return {k:content(v) for k,v in value.items()
                if not (receipt and k=='binding') and not (value.get('kind')=='audio' and k=='file')}
    return value


def directory(base, attempt=None):
    if attempt is not None and (not isinstance(attempt, str) or not IDENTITY.fullmatch(attempt)):
        raise ValueError('Invalid physical compiled-worker attempt.')
    return Path(base) if attempt is None else Path(base)/'attempts'/attempt


def locations(base):
    from balag.authoring import _directory
    base = Path(base)
    if not base.exists() and not base.is_symlink():
        return []
    _directory(base)
    result = [(None, base)]
    parent = base/'attempts'
    if parent.exists() or parent.is_symlink():
        _directory(parent)
        rows = sorted(parent.iterdir())
        if len(rows)>LIMIT:
            raise ValueError('Compiled worker exceeds16physical attempts; preserve them.')
        for row in rows:
            if not IDENTITY.fullmatch(row.name):
                raise ValueError('Unknown compiled-worker attempt; preserve it.')
            result.append((row.name, _directory(row)))
    return result


def closed_results(call_root):
    from balag.authoring import _directory
    root = Path(call_root)
    if not root.exists() and not root.is_symlink():
        return []
    _directory(root)
    slots = sorted(root.iterdir())
    if len(slots)>LIMIT:
        raise ValueError('Compiled call exceeds16logical attempts; preserve them.')
    result = []
    for slot in slots:
        if not IDENTITY.fullmatch(slot.name):
            raise ValueError('Invalid logical compiled-worker slot.')
        for attempt, leaf in locations(slot):
            path = leaf/'output/result.json'
            if path.exists() or path.is_symlink():
                result.append((slot.name, attempt, path))
    if len(result)>LIMIT:
        raise ValueError('Compiled call exceeds16closed attempts; preserve them.')
    return result


def replay(compiled, base, task, wave, calls):
    """Return only fully published matching work; never invoke a producer."""
    found = []
    for attempt, leaf in locations(base):
        task_path, wave_path = leaf/'input/task.json', leaf/'wave.json'
        if task_path.exists() or task_path.is_symlink():
            if calls._sealed(task_path, task['id']) != task:
                raise ValueError('Retried worker task differs from its logical dispatch.')
        publication = leaf/'publication.json'
        if not publication.exists() and not publication.is_symlink():
            continue
        if wave is not None and calls._sealed(wave_path, wave['id']) != wave:
            raise ValueError('Retried worker wave differs from its logical dispatch.')
        result = calls._sealed(leaf/'output/result.json')
        pub = calls._sealed(publication)
        closed = calls.read_published(compiled, leaf/'output', task_directory=leaf/'input',
            expected_task_id=task['id'], expected_result_id=result['id'],
            expected_publication_id=pub['id'])
        found.append((attempt, leaf, result, pub, closed))
    if len({json.dumps(content(row[4]['outputs']),sort_keys=True) for row in found})>1:
        raise ValueError('Conflicting retry publications; preserve every attempt.')
    return found[0][:4] if found else None


def create(base, task, wave, calls):
    from balag.authoring import _directory
    base = Path(base)
    base.mkdir(parents=True,exist_ok=True)
    existing = locations(base)
    if len(existing)-1>=LIMIT:
        raise ValueError('Compiled worker exceeds16physical attempts; preserve them.')
    parent = base/'attempts'
    parent.mkdir(exist_ok=True)
    _directory(parent)
    attempt = uuid.uuid4().hex
    leaf = directory(base,attempt)
    (leaf/'input').mkdir(parents=True)
    calls.save(leaf/'input/task.json',task)
    if wave is not None:
        calls.save(leaf/'wave.json',wave)
    return attempt,leaf
