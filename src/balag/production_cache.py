"""Exact, source-only cache preflight and bounded complete-raw-node transfer.

Runtime is declared here and must be resolved again by the audio worker. Only
whole source-length raw tracks are transferable; stateful downstream nodes stay
with the existing renderer. No DSP libraries or executables are imported.
"""
from contextlib import ExitStack
import copy
import json
import os
from pathlib import Path
import shutil
import tempfile

from . import jobs
from .authoring import _directory, _plain
from .bounded_io import read_json
from .errors import BalagError
from .job_cache import _binding
from .job_transport import _publish_new
from .project import digest, load
from .render import raw_track_keys
from .render_journal import INDEX_NAME, MAX_INDEX_BYTES, _valid_receipt, _wav_receipt
from .schemas import DRAFT, _number, _object

MAX_INPUT = 128 * 1024
MAX_TRANSFER = 256 * 1024 * 1024


def schema():
    nonempty_object = {'type': 'object', 'minProperties': 1}
    runtime = _object({'backend': nonempty_object, 'ffmpeg': {'type': 'string', 'minLength': 1, 'maxLength': 4096},
        'libraries': nonempty_object, 'worker_contract': {'const': 'audition-worker-v1'},
        'worker_code_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}},
        ('backend', 'ffmpeg', 'libraries', 'worker_contract', 'worker_code_sha256'))
    return {'$schema': DRAFT, '$id': 'urn:balag:production-cache-plan:1', **_object({
        'schema_version': {'type': 'integer', 'const': 1}, 'runtime': runtime,
        'max_transfer_bytes': _number(0, MAX_TRANSFER, integer=True)}, ('schema_version', 'runtime'))}


def _validate(spec):
    from jsonschema import Draft202012Validator
    _plain(spec)
    error = next(Draft202012Validator(schema()).iter_errors(spec), None)
    if error:
        raise BalagError('Production cache plan: ' + error.message[:500])


def _required(project, request):
    selected = [request['selection']['solo']] if request['selection']['solo'] else [t['id'] for t in project.tracks]
    if project.config['schema_version'] >= 14:
        from .production14 import selected_detectors
        return selected_detectors(project, selected)['required_tracks']
    return selected


def native_runtime_matches(request,runtime):
    """A cache precondition cannot invent or omit the candidate's native input."""
    expected = (request.get('native_dependency') or {}).get('manifest_id')
    native = runtime['backend'].get('native_circuit')
    if expected is None:
        return native is None
    return (isinstance(native,dict) and isinstance(native.get('runtime'),dict)
            and native['runtime'].get('manifest_id')==expected)


def _cache(root, request, project, keys, runtime):
    result = {'status': 'absent', 'runtime_matches': None, 'nodes': {}, 'invalid_nodes': []}
    binding = root / 'cache-binding.json'
    cache = root / 'render-cache'
    if not (binding.exists() or binding.is_symlink()):
        if cache.exists() or cache.is_symlink():
            result['status'] = 'unbound_directory'
        return result
    try:
        bound = read_json(binding, jobs.MAX_METADATA)
        if not isinstance(bound, dict) or bound != _binding(request, bound.get('runtime')):
            raise BalagError('Raw cache job/implementation binding differs.')
        result['runtime_matches'] = bound['runtime'] == runtime
        if not result['runtime_matches']:
            result['status'] = 'runtime_mismatch'
            return result
        _directory(cache)
        index = read_json(cache / INDEX_NAME, MAX_INDEX_BYTES)
        rate, frames = project.config['sample_rate'], round(project.duration_seconds * project.config['sample_rate'])
        if (not isinstance(index, dict) or set(index) != {'schema_version', 'sample_rate', 'frames', 'entries'}
                or type(index['schema_version']) is not int or index['schema_version'] != 1
                or type(index['sample_rate']) is not int or type(index['frames']) is not int
                or index['sample_rate'] != rate or index['frames'] != frames
                or not isinstance(index['entries'], dict) or len(index['entries']) > 4096
                or any(not _valid_receipt(name, row, rate, frames) for name, row in index['entries'].items())):
            raise BalagError('Invalid raw cache index/geometry.')
        descriptor = os.open(cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for track, key in keys.items():
                name = key + '.wav'
                if name not in index['entries']:
                    continue
                try:
                    actual = _wav_receipt(descriptor, name, rate, frames)
                except (OSError, ValueError):
                    actual = None
                if actual != index['entries'][name]:
                    result['invalid_nodes'].append(track)
                else:
                    result['nodes'][track] = actual
        finally:
            os.close(descriptor)
        result['status'] = 'verified' if not result['invalid_nodes'] else 'invalid_node_bytes'
    except (OSError, ValueError, TypeError, BalagError) as error:
        result['status'], result['reason'] = 'invalid_metadata', str(error)[:500]
    return result


def _inputs(roots, spec):
    result = {}
    runtime = spec['runtime']
    for role, root in roots.items():
        request = jobs._request(root)
        state = jobs._inspect(root, request)
        project = load(root / 'source')
        keys = raw_track_keys(project, [t['id'] for t in project.tracks], runtime['backend'])
        result[role] = {'request': request, 'state': state, 'project': project, 'keys': keys,
            'required': _required(project, request), 'cache': _cache(root, request, project, keys, runtime)}
    return result


def _plan(roots, spec):
    _validate(spec)
    inputs = _inputs(roots, spec)
    old, new = inputs['before'], inputs['after']
    runtime = spec['runtime']
    blockers = []
    if not native_runtime_matches(new['request'],runtime):
        blockers.append('candidate_native_runtime_mismatch')
    if not new['state']['implementation_matches']:
        blockers.append('candidate_implementation_stale')
    if new['state']['invalid']:
        blockers.append('candidate_stage_chain_invalid')
    for name, stage in new['state']['verified_stages'].items():
        if stage['runtime'] != runtime:
            blockers.append('candidate_stage_runtime_mismatch:' + name)
    render_complete = 'render' in new['state']['verified_stages']
    if not render_complete and new['cache']['status'] not in ('absent', 'verified', 'invalid_node_bytes'):
        blockers.append('candidate_cache_' + new['cache']['status'])
    cross_qualified = (old['state']['implementation_matches'] and new['state']['implementation_matches']
        and not old['state']['invalid'] and not blockers and old['cache']['runtime_matches'] is True
        and old['project'].config['sample_rate'] == new['project'].config['sample_rate']
        and round(old['project'].duration_seconds * old['project'].config['sample_rate'])
            == round(new['project'].duration_seconds * new['project'].config['sample_rate']))
    rows, copied_bytes = [], 0
    limit = spec.get('max_transfer_bytes', 128 * 1024 * 1024)
    for track in sorted(old['keys'].keys() | new['keys'].keys()):
        before, after = old['keys'].get(track), new['keys'].get(track)
        same = before is not None and before == after
        source, existing = old['cache']['nodes'].get(track), new['cache']['nodes'].get(track)
        required = track in new['required']
        if blockers:
            action = 'blocked'
        elif not required:
            action = 'not_required'
        elif render_complete:
            action = 'verified_render_stage_covers_node'
        elif existing:
            action = 'reuse_verified_candidate_node'
        elif same and source and cross_qualified:
            if copied_bytes + source['bytes'] <= limit:
                action = 'copy_verified_parent_node'
                copied_bytes += source['bytes']
            else:
                action = 'synthesize_transfer_budget_exceeded'
        else:
            action = 'synthesize'
        rows.append({'track': track, 'before_key': before, 'after_key': after,
            'key_relation': 'same' if same else 'added' if before is None else 'removed' if after is None else 'changed',
            'required_after': required, 'before_verified_node': source, 'after_verified_node': existing,
            'action': action})
    roles = {}
    for role, item in inputs.items():
        request, state = item['request'], item['state']
        roles[role] = {'job_id': request['job_id'], 'source_id': request['source_id'],
            'implementation_identity': request['implementation']['identity'],
            'implementation_matches_current': state['implementation_matches'],
            'selection': request['selection'], 'geometry': request['geometry'],
            'required_raw_tracks': item['required'], 'cache_status': item['cache']['status'],
            'cache_runtime_matches': item['cache']['runtime_matches'],
            'invalid_raw_nodes': item['cache']['invalid_nodes'],
            'verified_stages': {key: value['receipt_id'] for key, value in state['verified_stages'].items()}}
    stages = {name: ('blocked' if blockers else 'reuse_verified_candidate_stage'
        if name in new['state']['verified_stages'] else 'execute_with_existing_worker') for name in jobs.STAGES}
    result = {'contract': 'production-cache-plan-v1', 'spec_id': digest(spec),
        'runtime_id': digest(runtime), 'backend_id': digest(runtime['backend']),
        'planner_implementation': digest(Path(__file__).read_text()),
        'roles': roles, 'raw_tracks': rows, 'stages': stages, 'execution_blockers': blockers,
        'copy_bytes': copied_bytes, 'transfer_limit_bytes': limit, 'cache_transfer': 'not_performed',
        'downstream': 'No cross-variant insert/send/return/master/analysis/audition nodes are transferred. '
                      'The existing renderer processes full context and validates its own same-job nodes.',
        'runtime_policy': 'Declared runtime is a precondition; the actual worker resolves and compares it before reuse.',
        'scope': 'Exact shared renderer raw keys, verified bytes and stage/runtime preflight; no DSP, listening or speed prediction.'}
    result['plan_id'] = digest(result)
    return result, inputs


def _roots(stack, before, after, *, write=False):
    before, after = (Path(os.path.abspath(p)) for p in (before, after))
    if before == after:
        root = stack.enter_context(jobs._locked(before, write=write))
        return {'before': root, 'after': root}
    return {'before': stack.enter_context(jobs._locked(before)),
            'after': stack.enter_context(jobs._locked(after, write=write))}


def plan(before, after, spec, *, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_INPUT:
        raise BalagError('Cache plan max-bytes must be1024..131072.')
    with ExitStack() as stack:
        result, _ = _plan(_roots(stack, before, after), spec)
        if len(jobs._json(result)) > max_bytes:
            raise BalagError('Cache plan exceeds max-bytes; request a larger budget.')
        return result


def seed(before, after, spec, plan_id, output):
    """Copy only planned verified raw WAVs into a fresh candidate cache.

    This is cache preparation, not executing synthesis or copying effect state.
    The final standalone receipt is externally retained with the job checkpoint.
    """
    from .music_io import publish_json
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise BalagError('Cache seed receipt requires a new output file.')
    with ExitStack() as stack:
        roots = _roots(stack, before, after, write=True)
        if roots['before'] == roots['after'] or any(output.is_relative_to(root) for root in roots.values()):
            raise BalagError('Seed a distinct candidate; retain its receipt outside both jobs.')
        planned, inputs = _plan(roots, spec)
        if planned['plan_id'] != plan_id:
            raise BalagError('Cache plan is stale or unknown; inspect current source/runtime/node bytes before seeding.')
        if planned['execution_blockers']:
            raise BalagError('Cache preflight blocks candidate execution: ' + ','.join(planned['execution_blockers']))
        selected = [row for row in planned['raw_tracks'] if row['action'] == 'copy_verified_parent_node']
        candidate = roots['after']
        if selected and (candidate / 'render-cache').exists():
            raise BalagError('Cross-variant seeding requires a fresh candidate cache; existing cache is preserved.')
        if selected and (candidate / 'cache-binding.json').exists():
            raise BalagError('Candidate cache already has a binding; use its own verified nodes or a fresh job.')
        copied = []
        staged = Path(tempfile.mkdtemp(prefix='.raw-seed-', dir=candidate))
        published = False
        binding_created = False
        try:
            cache = staged / 'render-cache'
            cache.mkdir()
            entries = {}
            for row in selected:
                name = row['after_key'] + '.wav'
                expected = row['before_verified_node']
                with (cache / name).open('xb') as destination:
                    actual = jobs._hash_file(roots['before'] / 'render-cache' / name, copy_to=destination)
                if actual != {key: expected[key] for key in ('sha256', 'bytes')}:
                    raise BalagError('Parent raw node changed during seeding; nothing published.')
                entries[name] = copy.deepcopy(expected)
                copied.append({'track': row['track'], 'raw_key': row['after_key'], 'receipt': expected})
            if selected:
                project = inputs['after']['project']
                index = {'schema_version': 1, 'sample_rate': project.config['sample_rate'],
                    'frames': round(project.duration_seconds * project.config['sample_rate']), 'entries': entries}
                (cache / INDEX_NAME).write_text(json.dumps(index, sort_keys=True, separators=(',', ':')) + '\n')
                _publish_new(cache, candidate / 'render-cache')
                published = True
                with (candidate / 'cache-binding.json').open('xb') as stream:
                    binding_created = True
                    stream.write(jobs._json(_binding(inputs['after']['request'], spec['runtime'])))
            record = jobs._seal({'contract': 'production-cache-seed-v1', 'plan_id': plan_id,
                'spec_id': digest(spec), 'before': planned['roles']['before'], 'after': planned['roles']['after'],
                'runtime_id': planned['runtime_id'], 'copied': copied, 'bytes': planned['copy_bytes'],
                'downstream_transferred': False,
                'scope': 'Complete raw WAVs only. Actual worker must resolve identical runtime and record real hits; no speed claim.'}, 'seed_id')
            saved = publish_json(record, output)
        except BaseException:
            if binding_created:
                (candidate / 'cache-binding.json').unlink(missing_ok=True)
            if published:
                shutil.rmtree(candidate / 'render-cache')
            raise
        finally:
            shutil.rmtree(staged)
    return {'seed_id': record['seed_id'], 'plan_id': plan_id, 'copied_tracks': [row['track'] for row in copied],
            'bytes': record['bytes'], 'receipt': saved['output'], 'execution': 'not_started'}
