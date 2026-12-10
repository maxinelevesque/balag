"""Owned, bounded mark/sweep for compiled caches; saved programmes are never deleted.

The provider must exclude render writers for both planning and application.
Metadata determines reachability; deletion candidates are authenticated once per
inventory. Protected PCM remains subject to full verification when consumed.
Unrecognized namespaces and unfinished publications remain outside deletion.
"""

import json
from pathlib import Path
import re
import stat

from . import jobs, master_programme
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .render_artifact_cache import Store
from .render_calls import save
from .render_node_cache import Cache

HASH = re.compile(r'[a-f0-9]{64}\Z')
EXECUTION = re.compile(r'[a-f0-9]{32}\Z')
MAX_FILES = 65536
MAX_ROOT_BYTES = 512 * 1024**2
PLAN = 'compiled-cache-retention-plan-v1'
COMPLETION = 'compiled-production-completion-v1'


def implementation():
    root = Path(__file__).parent
    return digest({name:(root/name).read_text() for name in ('render_cache_retention.py',
        'render_artifact_cache.py','render_node_cache.py','render_calls.py','master_programme.py',
        'compiled_programme.py','jobs.py','bounded_io.py','authoring.py')})


def summary(value):
    return {'contract':'compiled-cache-retention-summary-v1','plan_id':value['id'],
        'used_bytes':value['used_bytes'],'reclaimable_bytes':value['reclaimable_bytes'],
        'candidate_files':len(value['delete']),'saved_programmes':len(value['programmes']),
        'candidate_pcm_bytes':value['candidate_pcm_bytes'],
        'executions':{kind:list(value['executions'].values()).count(kind) for kind in ('resumable','pinned','complete')},
        'preserved_unknown_bytes':value['preserved_unknown_bytes'], 'scope':value['scope']}


def _sealed(path, maximum=16*1024**2):
    _directory(Path(path).parent)
    return jobs._unseal(read_json(path, maximum), 'id')


def _mkdir(storage, *parts):
    path = storage
    for part in parts:
        path = path/part
        if not path.exists() and not path.is_symlink():
            path.mkdir()
        _directory(path)
    return path


def _files(directory):
    found = {}
    if not directory.exists():
        if directory.is_symlink():
            raise BalagError('Retention refuses linked storage.')
        return found
    _directory(directory)
    for count, path in enumerate(directory.rglob('*'), 1):
        if count > MAX_FILES:
            raise BalagError('Retention inventory exceeds65536entries.')
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError('Retention requires regular unlinked files.')
        found[path] = info.st_size
    return found


def _programmes(storage, note):
    """Programme PCM is independently closed and always retained by this policy."""
    result = {}
    root = storage/'programmes'
    members = _files(root)
    if sum(members.values()) > 16*1024**3:
        raise BalagError('Saved programme inventory exceeds its16GiBbound; preserve it.')
    for path in sorted(root.glob('*.ready.json')):
        if len(result) >= 1024:
            raise BalagError('Programme retention exceeds1024publications.')
        row = note(path, 4096)
        key, slot = row.get('programme_id'), row.get('object')
        if (row.get('contract') != 'master-programme-publication-v1'
                or not isinstance(key, str) or not HASH.fullmatch(key)
                or not isinstance(slot, str) or re.fullmatch(key+'-[a-f0-9]{32}', slot) is None
                or path.name != slot+'.ready.json'):
            raise BalagError('Foreign saved-programme publication; preserve it.')
        folder = _directory(root/slot)
        value = master_programme.read(folder, expected_id=key, verify=False)
        for chunk in value['chunks']:
            if members.get(folder/chunk['file']) != master_programme.chunk_fact(chunk)['bytes']:
                raise BalagError('Saved programme PCM size changed; preserve it.')
        note(folder/'programme.json', master_programme.MAX_METADATA)
        result[key] = {'id':key, 'directory':folder, 'compiled_plan':{'id':value.get('compiled_plan', {}).get('id')}}
    return result


def pin(storage, *, programmes=(), executions=(), label='working'):
    """Append an immutable root; unpinning is a separate append-only operation."""
    storage = _directory(storage)
    if (not isinstance(label, str) or re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', label) is None
            or len(programmes)+len(executions) == 0 or len(programmes)+len(executions) > 128
            or any(not isinstance(x, str) or not HASH.fullmatch(x) for x in programmes)
            or any(not isinstance(x, str) or not EXECUTION.fullmatch(x) for x in executions)):
        raise BalagError('Pin requires bounded programme/execution identities and a short label.')
    available = _programmes(storage, lambda p, maximum: _sealed(p, maximum))
    if not set(programmes) <= available.keys():
        raise BalagError('Cannot pin an absent saved programme.')
    for key in set(programmes):
        master_programme.read(available[key]['directory'], expected_id=key)
    for key in executions:
        base = storage/'compiled-executions'/key
        request = _sealed(base/'request.json')
        if not HASH.fullmatch(request.get('plan_id', '')):
            raise BalagError('Cannot pin an invalid compiled execution.')
        result_paths = set(base.glob('calls/*/*/output/result.json'))
        result_paths |= set(base.glob('calls/*/*/attempts/*/output/result.json'))
        for path in result_paths:
            for record in _sealed(path).get('cache_records', {}).values():
                if not any(next((storage/'renderer-stages'/version).glob(record['key']+'-*.ready.json'), None) is not None
                           for version in ('compiled-node-index-v1','compiled-node-index-v2')):
                    raise BalagError('Execution cache was already evicted; restore it before pinning.')
    value = jobs._seal({'contract':'compiled-cache-pin-v1', 'label':label,
        'programmes':sorted(set(programmes)), 'executions':sorted(set(executions))}, 'id')
    root = _mkdir(storage, 'retention', 'pins')
    path = root/(value['id']+'.json')
    if (storage/'retention/unpins'/path.name).exists():
        raise BalagError('This pin was unpinned; choose a new label to reactivate its roots.')
    if path.exists():
        if _sealed(path) != value:
            raise BalagError('Conflicting retention pin.')
    else:
        save(path, value)
    return value


def unpin(storage, pin_id):
    storage = _directory(storage)
    if not isinstance(pin_id, str) or not HASH.fullmatch(pin_id):
        raise BalagError('Unpin requires the exact pin identity.')
    value = _sealed(storage/'retention/pins'/(pin_id+'.json'))
    if value.get('contract') != 'compiled-cache-pin-v1' or value['id'] != pin_id:
        raise BalagError('Foreign retention pin.')
    row = jobs._seal({'contract':'compiled-cache-unpin-v1','pin_id':pin_id}, 'id')
    root = _mkdir(storage, 'retention', 'unpins')
    path = root/(pin_id+'.json')
    if path.exists():
        if _sealed(path) != row:
            raise BalagError('Conflicting retention unpin.')
    else:
        save(path, row)
    return row


def plan(storage):
    """Authenticate one inventory and mark typed references from retained roots."""
    storage = _directory(storage)
    for name in ('retention','retention/pins','retention/unpins','compiled-executions'):
        directory = storage/name
        if directory.exists() or directory.is_symlink():
            _directory(directory)
    cache_root = storage/'renderer-stages'
    inventory = _files(cache_root)
    if sum(inventory.values()) > 40*1024**3:
        raise BalagError('Retention inventory exceeds its40GiBinspection bound.')
    roots, root_bytes, pinned = {}, 0, set()

    def note(path, maximum=16*1024**2):
        nonlocal root_bytes
        name = path.relative_to(storage).as_posix()
        if name not in roots:
            roots[name] = jobs._hash_file(path, maximum=maximum)
            root_bytes += roots[name]['bytes']
            if len(roots) > MAX_FILES or root_bytes > MAX_ROOT_BYTES:
                raise BalagError('Retention roots exceed bounded metadata inventory.')
        return _sealed(path, maximum)

    programmes = _programmes(storage, note)
    for path in sorted((storage/'retention/pins').glob('*.json')):
        row = note(path)
        if (row.get('contract') != 'compiled-cache-pin-v1' or path.name != row['id']+'.json'
                or not set(row.get('programmes', [])) <= programmes.keys()
                or any(not EXECUTION.fullmatch(x) for x in row.get('executions', []))):
            raise BalagError('Invalid retention root pin.')
        removed = storage/'retention/unpins'/path.name
        if removed.exists() or removed.is_symlink():
            tombstone = note(removed)
            if tombstone.get('contract') != 'compiled-cache-unpin-v1' or tombstone.get('pin_id') != row['id']:
                raise BalagError('Foreign retention unpin.')
        else:
            pinned.update(row['executions'])

    # Metadata is sufficient for marking. Never certify protected PCM from a
    # stat/receipt shortcut: consumers still use Store._read and hash its bytes.
    namespace = digest({'contract':'compiled-content-objects-v1'})
    blobs, known, keep, indexes, entries = {}, {}, set(), {}, {}
    if (cache_root/namespace).exists():
        store = Store(cache_root, {'contract':'compiled-content-objects-v1'})
        for ready in sorted(store.directory.glob('*.ready.json')):
            folder, value = store._metadata(ready)
            name = value['name']
            if not re.fullmatch(r'(?:obj-[a-f0-9]{64}\.wav|meta-[a-f0-9]{64}\.json)', name):
                continue
            if name in blobs and blobs[name]['value'] != value:
                raise BalagError('Conflicting content publications; preserve them.')
            group = blobs.setdefault(name, {'value':value, 'paths':set(), 'folder':folder})
            group['paths'].update([ready, folder/'artifact.json', *(folder/n for n in value['files'])])
            if len(group['paths']) > 40:
                raise BalagError('Content publication count exceeds8.')
            known[ready] = jobs._hash_file(ready, maximum=4096)
            known[folder/'artifact.json'] = jobs._hash_file(folder/'artifact.json', maximum=65536)
            for member, fact in value['files'].items():
                if member.endswith('.json') and jobs._hash_file(folder/member, maximum=256*1024**2) != fact:
                    raise BalagError('Renderer metadata bytes changed; refuse cleanup.')
                known[folder/member] = fact

    def object_ref(fact, metadata=False, *, required=True):
        if (not isinstance(fact, dict) or set(fact) != {'bytes','sha256'}
                or not isinstance(fact['sha256'], str) or not HASH.fullmatch(fact['sha256'])
                or type(fact['bytes']) is not int or not 0 < fact['bytes'] <= 256*1024**2):
            raise BalagError('Invalid retained content witness.')
        name = ('meta-' if metadata else 'obj-')+fact['sha256']+('.json' if metadata else '.wav')
        group = blobs.get(name)
        if group is None:
            if required:
                raise BalagError('Retained computation is missing canonical content.')
            return None
        if group['value']['files'].get(name) != fact:
            raise BalagError('Retained content differs from its witness.')
        return name

    def audio_ref(value, required=True):
        if not isinstance(value, dict):
            raise BalagError('Invalid retained typed output.')
        if value.get('kind') in ('weighted','master-block'):
            return audio_ref(value['audio'], required)
        if value.get('kind') == 'audio':
            must_exist = value.get('file', '').startswith('renderer-stages/') if required is None else required
            name = object_ref(value['fact'], required=must_exist)
            if name is not None:
                return {name}
            return set()
        if value.get('kind') in ('voice','receipt'):
            return set()
        raise BalagError('Unknown retained output kind; preserve it.')

    for version in ('compiled-node-index-v1','compiled-node-index-v2'):
        for path in sorted((cache_root/version).glob('*.ready.json')):
            row = _sealed(path, 4096)
            if (set(row) != {'contract','key','entry','slot','id'}
                    or row['contract'] != 'compiled-node-publication-v1'
                    or not HASH.fullmatch(row['key']) or re.fullmatch('[a-f0-9]{32}', row['slot']) is None
                    or path.name != row['key']+'-'+row['slot']+'.ready.json'):
                raise BalagError('Foreign computation publication; preserve it.')
            name = object_ref(row['entry'], True)
            entry = _sealed(blobs[name]['folder']/name, 1024**2)
            if (set(entry) != {'contract','signature','output','sidecars','traces','identities','id'}
                    or entry['contract'] not in ('compiled-node-cache-v1','compiled-node-cache-v2')
                    or entry['signature'].get('key') != row['key']):
                raise BalagError('Foreign computation metadata; preserve it.')
            if row['key'] in entries and entries[row['key']] != name:
                previous = entries[row['key']]
                if not Cache.same_entry(_sealed(blobs[previous]['folder']/previous, 1024**2), entry):
                    raise BalagError('Conflicting cached computations; preserve all publications.')
            entries[row['key']] = name
            references = {name} | audio_ref(entry['output'])
            references.update(object_ref(fact, True) for fact in entry['sidecars'].values())
            indexes.setdefault(row['key'], []).append((path, references))
            if len(indexes[row['key']]) > 8:
                raise BalagError('Computation publication count exceeds8.')
            known[path] = jobs._hash_file(path, maximum=4096)

    live_keys, executions, verified_programmes = set(), {}, set()
    directory = storage/'compiled-executions'
    for base in sorted(directory.iterdir()) if directory.exists() else ():
        if not EXECUTION.fullmatch(base.name):
            raise BalagError('Unknown compiled execution; preserve it.')
        _directory(base)
        request_path = base/'request.json'
        if not request_path.exists():
            # An interrupted bootstrap cannot have submitted a compiled call.
            continue
        request = note(request_path)
        if request.get('contract') not in ('compiled-production-execution-v1','compiled-execution-control-v1'):
            raise BalagError('Unknown execution contract; preserve its cache.')
        completed = False
        closure = base/'completion.json'
        if closure.exists() or closure.is_symlink():
            closed = note(closure)
            result = jobs._unseal(closed.get('result', {}), 'id')
            if (closed.get('contract') != COMPLETION or closed.get('execution') != base.name
                    or closed.get('request_id') != request['id'] or not result.get('complete')
                    or result.get('contract') != 'production-graph-result-v1' or result.get('render_mode') != 'compiled'
                    or result.get('handle_id') != request.get('handle_id')
                    or result.get('dispatch_id') != request.get('dispatch_id')
                    or result.get('compiled_execution') != base.name
                    or result.get('compiled_request_id') != request['id']
                    or result.get('compiled_plan_id') != request['plan_id']
                    or result.get('source_commit') != request['source_commit']
                    or result.get('programme', {}).get('programme_id') not in programmes):
                raise BalagError('Foreign execution completion; preserve its cache.')
            programme = programmes[result['programme']['programme_id']]
            if programme.get('compiled_plan', {}).get('id') != request['plan_id']:
                raise BalagError('Completed execution differs from its independent saved master.')
            key = programme['id']
            if base.name not in pinned and key not in verified_programmes:
                # Cache eviction may rely on this independent master. Verify it
                # once in this operation before classifying its producer closed.
                master_programme.read(programme['directory'], expected_id=key)
                verified_programmes.add(key)
            completed = True
        retained = not completed or base.name in pinned
        executions[base.name] = 'pinned' if base.name in pinned else 'resumable' if retained else 'complete'
        if not retained:
            continue
        # Roots include closed results and pre-dispatch/worker-owned inputs.
        # A missing private result does not erase the durable wave's references.
        paths = set(base.glob('calls/*/*/input/task.json')) | set(base.glob('calls/*/*/output/result.json'))
        paths |= set(base.glob('calls/*/*/publication.json')) | set(base.glob('waves/*.json'))
        paths |= set(base.glob('calls/*/*/attempts/*/input/task.json'))
        paths |= set(base.glob('calls/*/*/attempts/*/output/result.json'))
        paths |= set(base.glob('calls/*/*/attempts/*/publication.json'))
        for path in sorted(paths):
            value = note(path)
            if value.get('contract') == 'compiled-dispatch-wave-v1':
                inputs = [v['task']['inputs'] for v in value['tasks'].values()]
            else:
                inputs = [value.get('inputs', {}), value.get('outputs', {})]
                live_keys.update(r['key'] for r in value.get('cache_records', {}).values())
                for fact in value.get('sidecars', {}).values():
                    name = object_ref(fact, True, required=False)
                    if name:
                        keep.add(name)
            for values in inputs:
                for output in values.values():
                    # Private bytes remain in the execution, outside this sweep.
                    keep.update(audio_ref(output, required=None))
    if not pinned <= executions.keys():
        raise BalagError('Pinned execution is absent; refuse cleanup.')
    if not live_keys <= indexes.keys():
        raise BalagError('Resumable execution is missing a computation index.')
    retained_files = set()
    for key in live_keys:
        for path, refs in indexes[key]:
            retained_files.add(path)
            keep.update(refs)
    for name in keep:
        retained_files.update(blobs[name]['paths'])
    removable = set(known)-retained_files
    candidates = sorted(p for p in removable if p.suffix == '.wav')
    def size_candidate(path):
        # Deletion is decided by references (DESIGN, 2026-12-09); payloads being removed
        # are not re-hashed. A size mismatch still means something unexpected: preserve it.
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != known[path]['bytes']:
            raise BalagError('Deletion candidate differs from its recorded size; preserve it.')
        return known[path]['bytes']
    candidate_bytes = sum(size_candidate(path) for path in candidates)
    markers = sorted((p for p in removable if p.name.endswith('.ready.json')),
                     key=lambda p: ('compiled-node-index-' not in str(p), str(p)))
    payloads = sorted(removable-set(markers))
    value = {'contract':PLAN, 'implementation':implementation(), 'roots_id':digest(roots),
        'roots':roots, 'executions':executions, 'programmes':sorted(programmes),
        'retained':[p.relative_to(storage).as_posix() for p in sorted(retained_files)],
        'inventory':{p.relative_to(storage).as_posix():known.get(p, {'bytes':size}) for p,size in sorted(inventory.items())},
        'delete':[p.relative_to(storage).as_posix() for p in [*markers,*payloads]],
        'used_bytes':sum(inventory.values()), 'reclaimable_bytes':sum(known[p]['bytes'] for p in removable),
        'preserved_unknown_bytes':sum(size for p,size in inventory.items() if p not in known),
        'candidate_pcm_bytes':candidate_bytes,
        'scope':'Compiled cache reachability. Metadata is authenticated; deletion candidates are chosen by references and checked by size, not re-hashed; protected PCM is not audited by this plan. Saved programmes, resumable/pinned roots, unknown namespaces and unfinished publications are retained. Consumers still authenticate actual PCM. No DSP or listening.'}
    value = jobs._seal(value, 'id')
    if len(json.dumps(value, separators=(',', ':'), allow_nan=False).encode()) > 16*1024**2:
        raise BalagError('Retention plan exceeds its16MiBmetadata bound.')
    return value


def apply(storage, plan_id, *, exclusive, checkpoint=lambda: None):
    """Apply/resume one frozen sweep under the provider's exclusive render owner."""
    if exclusive() is not True:
        raise BalagError('Retention requires exclusive provider ownership.')
    storage = _directory(storage)
    if not isinstance(plan_id, str) or not HASH.fullmatch(plan_id):
        raise BalagError('Retention requires the exact inspected plan identity.')
    expected = _sealed(storage/'retention/plans'/(plan_id+'.json'))
    if expected.get('contract') != PLAN or expected['id'] != plan_id or expected.get('implementation') != implementation():
        raise BalagError('Retention plan belongs to different code or inputs.')
    namespace = digest({'contract':'compiled-content-objects-v1'})
    allowed = re.compile(r'renderer-stages/(?:(?:compiled-node-index-v[12]/[a-f0-9]{64}-[a-f0-9]{32}\.ready\.json)|'
        + namespace + r'/[a-f0-9]{64}-[a-f0-9]{32}(?:\.ready\.json|/(?:artifact\.json|obj-[a-f0-9]{64}\.wav|meta-[a-f0-9]{64}\.json)))\Z')
    if (len(expected['delete']) != len(set(expected['delete']))
            or any(not isinstance(name,str) or not allowed.fullmatch(name)
                   or name not in expected['inventory'] for name in expected['delete'])):
        raise BalagError('Retention deletion escapes managed cache objects.')
    root = _mkdir(storage, 'retention', 'sweeps', plan_id)
    started = root/'started.json'
    finished = root/'complete.json'
    if finished.exists():
        result = _sealed(finished)
        if result.get('plan_id') != plan_id:
            raise BalagError('Foreign completed sweep.')
        return result
    current = plan(storage)
    if set(expected['delete']) & set(current['retained']):
        raise BalagError('Retention plan would remove a retained root; refuse cleanup.')
    if started.exists():
        row = _sealed(started)
        if row.get('plan_id') != plan_id or current['roots_id'] != expected['roots_id']:
            raise BalagError('Retention roots changed after an interrupted sweep; replan.')
        allowed_missing = set(expected['delete'])
        if (not current['inventory'].keys() <= expected['inventory'].keys()
                or any(name not in allowed_missing for name in expected['inventory'].keys()-current['inventory'].keys())
                or any(fact['bytes'] != expected['inventory'][name]['bytes']
                       or ('sha256' in expected['inventory'][name]
                           and (fact if 'sha256' in fact else jobs._hash_file(storage/name, maximum=256*1024**2))
                           != expected['inventory'][name]) for name,fact in current['inventory'].items())):
            raise BalagError('Retention inventory changed after interruption; preserve it and replan.')
    else:
        if current['id'] != plan_id:
            raise BalagError('Retention roots or content changed; inspect a fresh plan.')
        save(started, jobs._seal({'contract':'compiled-cache-sweep-start-v1','plan_id':plan_id}, 'id'))
        checkpoint()  # Durable intent precedes the first deletion.
    for phase in (0, 1, 2):
        if exclusive() is not True:
            raise BalagError('Retention lost exclusive provider ownership.')
        for name in expected['delete']:
            candidate_phase = (0 if '/compiled-node-index-' in name else 1) if name.endswith('.ready.json') else 2
            if candidate_phase != phase:
                continue
            path = storage/name
            if not path.exists() and not path.is_symlink():
                continue
            _directory(path.parent)
            wanted = expected['inventory'][name]
            if name.endswith('.wav'):
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size != wanted['bytes']:
                    raise BalagError('Deletion candidate changed; preserve it and replan.')
            elif jobs._hash_file(path, maximum=256*1024**2) != wanted:
                raise BalagError('Deletion candidate changed; preserve it and replan.')
            path.unlink()
        checkpoint()  # No index may advertise removed payload bytes.
    # Remove only empty directories; unfinished or unknown members stay intact.
    parents = {(storage/name).parent for name in expected['delete']}
    for path in sorted(parents, reverse=True):
        if path.parent == storage/'renderer-stages'/namespace and path.is_dir() and not path.is_symlink():
            try:
                path.rmdir()
            except OSError:
                pass
    result = jobs._seal({'contract':'compiled-cache-sweep-result-v1','plan_id':plan_id,
        'removed_files':len(expected['delete']), 'removed_bytes':expected['reclaimable_bytes'],
        'retained_programmes':expected['programmes'], 'retained_executions':expected['executions']}, 'id')
    save(finished, result)
    checkpoint()
    return result
