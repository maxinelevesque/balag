"""Protected immutable variants over existing audition jobs; no audio execution."""
import copy
from dataclasses import asdict
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from . import jobs
from .authoring import _directory, _plain, _publish_new
from .bounded_io import read_json
from .context import _source_snapshot
from .errors import BalagError
from .music_schema import ID, TRACK
from .project import digest, load
from .schemas import DRAFT, _number, _object

ASPECTS = ('written', 'performance', 'instruments', 'track_controls')
MAX_BYTES = 256 * 1024


def schema():
    from .production_spatial import protection_schema
    protection = _object({'bars': {'type': 'array', 'minItems': 2, 'maxItems': 2,
                                  'items': _number(1, 256, integer=True)},
                          'tracks': {'type': 'array', 'minItems': 1, 'maxItems': 32,
                                     'uniqueItems': True, 'items': TRACK},
                          'aspects': {'type': 'array', 'minItems': 1, 'maxItems': 4,
                                      'uniqueItems': True, 'items': {'enum': list(ASPECTS)}}},
                         ('bars', 'tracks'))
    return {'$schema': DRAFT, '$id': 'urn:balag:production-revision:1',
        **_object({'schema_version': {'type': 'integer', 'const': 1}, 'id': ID,
                   'reason': {'type': 'string', 'minLength': 1, 'maxLength': 4000},
                   'protect': {'type': 'array', 'minItems': 1, 'maxItems': 32, 'items': protection},
                   'protect_spatial': protection_schema(),
                   'protect_controls': {'type': 'array', 'maxItems': 64, 'uniqueItems': True,
                      'items': {'type': 'string', 'maxLength': 128,
                        'pattern': r'^(master|project:(tempo|tempo_map|bars|beats_per_bar|sample_rate|seed)|(?:bus|track):[a-z][a-z0-9_-]{0,47})$'}}},
                  ('schema_version', 'id', 'reason', 'protect'))}


def _validate(value):
    from jsonschema import Draft202012Validator
    _plain(value)
    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError('Production revision: ' + error.message[:500])


def _track_controls(track):
    return {k: v for k, v in track.items() if k not in ('notes', 'regions', 'phrases')}


def _instrument(project, track):
    from .assets import load_asset
    from .instrument_assets import sample_ids
    patch = project.instruments[track['instrument']]
    return {'patch': patch, 'consumed_samples': {
        asset_id: load_asset(project.root, asset_id)['sha256'] for asset_id in sorted(sample_ids(patch))}}


def _control(project, ref):
    if ref == 'master':
        return {k: v for k, v in project.config.items() if k.startswith('master_')}
    kind, name = ref.split(':', 1)
    if kind == 'project':
        return project.config.get(name)
    rows = project.tracks if kind == 'track' else project.config.get('buses', [])
    value = next((row for row in rows if row['id'] == name), None)
    if value is None:
        raise BalagError('Unknown protected control: ' + ref)
    return _track_controls(value) if kind == 'track' else value


def _snapshot(project, selection):
    from .performance15 import _notes
    a, b = selection['bars']
    if not 1 <= a <= b <= project.config['bars']:
        raise BalagError('Protected bars must lie inside both source geometries.')
    selected = set(selection['tracks'])
    available = {t['id']: t for t in project.tracks}
    if not selected <= available.keys():
        raise BalagError('Protected track IDs must exist in both sources.')
    aspects = selection.get('aspects', ASPECTS)
    meter = project.config['beats_per_bar']
    start, end = Fraction((a - 1) * meter), Fraction(b * meter)
    first, last = project.seconds_at_bar(a), project.seconds_at_bar(b + 1)
    events = {e.id: e for e in project.events()}
    result, count = {}, 0
    for name in sorted(selected):
        track = available[name]
        material = [n for n in _notes(project, track, None) if n['at'] < end and n['at'] + n['gate'] > start]
        count += len(material)
        row = {}
        if 'written' in aspects:
            row['written'] = [{'ref': n['ref'], 'at_q': [n['at'].numerator, n['at'].denominator],
                'gate_q': [n['gate'].numerator, n['gate'].denominator], 'pitch': n['pitch'],
                'touch': n.get('touch', track.get('touch', 1)), 'gain_db': n.get('gain_db', 0),
                'frequency': events[n['ref']].frequency} for n in material]
        if 'performance' in aspects:
            ids = {n['ref'] for n in material}
            if project.config['schema_version'] >= 15:
                # Conservatively retain a complete held voice when its gate overlaps
                # the passage, including its captured earlier attack and landmarks.
                ids.update(e.id for e in events.values() if e.track == name
                    and e.voice_onset_seconds < last and e.voice_gate_off_seconds > first)
            row['performance'] = [asdict(events[key]) for key in sorted(ids)]
            row['geometry'] = {'sample_rate': project.config['sample_rate'],
                               'seconds': [first, last], 'frames': list(project.frame_bounds(a, b))}
            if 'multisample' in project.instruments[track['instrument']]:
                from .sampler16 import resolve_track
                sampled = resolve_track(project, track)
                choices = [choice for choice in sampled['attacks'] if ids.intersection(choice['note_ids'])]
                consumed = {choice[key] for choice in choices for key in ('sample', 'release_sample') if key in choice}
                row['sample_choices'] = {'attacks': choices,
                    'assets': {key: sampled['assets'][key] for key in sorted(consumed)}}
        if 'instruments' in aspects:
            row['instrument'] = _instrument(project, track)
        if 'track_controls' in aspects:
            row['controls'] = _track_controls(track)
        result[name] = row
    return result, count


def protection_proof(before, after, declaration):
    _validate(declaration)
    proofs = []
    for selection in declaration['protect']:
        old, count = _snapshot(before, selection)
        new, _ = _snapshot(after, selection)
        if old != new:
            changed = [name for name in old if old[name] != new[name]]
            raise BalagError('Protected source changed at bars' + str(selection['bars']) +
                             ', tracks' + ','.join(changed) + '; no variant was published.')
        proofs.append({'selection': selection, 'resolved_aspects': list(selection.get('aspects', ASPECTS)),
                       'written_notes': count, 'snapshot_sha256': digest(old)})
    controls = {}
    for ref in declaration.get('protect_controls', []):
        old, new = _control(before, ref), _control(after, ref)
        if old != new:
            raise BalagError('Protected control changed: ' + ref)
        controls[ref] = digest(old)
    return {'clauses': proofs, 'controls': controls,
            'scope': 'Exact selected source/voice/control preservation; PCM preservation still requires actual comparison.'}


def _raw_inputs(project):
    from .automation8 import control_specs
    plans = project.performed() if project.config['schema_version'] >= 15 else None
    events = project.events() if plans is None else None
    lanes = control_specs(project) if project.config['schema_version'] >= 8 else {}
    return {track['id']: digest({'instrument': _instrument(project, track),
        'material': plans[track['id']].execution_identity if plans is not None else
                    [asdict(e) for e in events if e.track == track['id']],
        'geometry': {k: project.config[k] for k in ('tempo', 'bars', 'beats_per_bar', 'sample_rate')},
        'continuous_parameters': lanes.get(track['id'])}) for track in project.tracks}


def revise(parent, candidate, declaration, output, *, feedback_paths=(), native_bundle=None,
           spatial_scene=None, drop_spatial=False, hrtf_dataset=None):
    from . import feedback
    _validate(declaration)
    if len(feedback_paths) > 16:
        raise BalagError('A revision accepts at most16feedback packets.')
    output, parent, candidate = (Path(os.path.abspath(p)) for p in (output, parent, candidate))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or any(output == p or output.is_relative_to(p) for p in (parent, candidate)):
        raise BalagError('Choose a new variant directory outside its immutable parent and candidate source.')
    packets = [feedback.verify(read_json(path, feedback.MAX_BYTES)) for path in feedback_paths]
    if len({packet['feedback_id'] for packet in packets}) != len(packets):
        raise BalagError('Revision feedback packets must have distinct identities.')
    stage = Path(tempfile.mkdtemp(prefix='.balag-variant-', dir=output.parent))
    try:
        with jobs._locked(parent) as root:
            request = jobs._request(root)
            old, files = _source_snapshot(root / 'source')
            if old.identity != request['source_id'] or {k: hashlib.sha256(v).hexdigest() for k, v in files.items()} != request['source_files_sha256']:
                raise BalagError('Parent source changed during its bounded snapshot.')
            state = jobs._inspect(root, request)
            if state['invalid']:
                raise BalagError('Parent job contains corrupt/stale stages; retain it and inspect before revision.')
            if packets:
                auditioned, binding = feedback._binding(parent)
                if any(packet['binding'] != binding for packet in packets):
                    raise BalagError('Revision feedback is stale or bound to another parent audition.')
                if any(feedback._resolve(packet['input'], auditioned, binding) != packet['resolved'] for packet in packets):
                    raise BalagError('Revision feedback resolved addresses differ from its exact parent audition.')
            selection = request['selection']
            from .job_native import models as native_models
            candidate_project = load(candidate)
            needs_native = bool(native_models(candidate_project))
            inherited_native = request.get('native_dependency')
            selected_native = native_bundle
            if selected_native is None and needs_native and inherited_native is not None:
                selected_native = root / 'native'
            from . import production_spatial
            scene, dataset, spatial_mode = production_spatial.select(root, request, candidate_project,
                spatial_scene=spatial_scene, drop_spatial=drop_spatial, hrtf_dataset=hrtf_dataset)
            created = jobs.create_job(candidate, stage / 'job', bars='-'.join(map(str, selection['bars'])),
                solo=selection['solo'], stems=selection['stems'], gain_backend=selection['gain_backend'],
                native_bundle=selected_native, spatial_scene=scene, hrtf_dataset=dataset)
            revised = load(stage / 'job/source')
            proof = protection_proof(old, revised, declaration)
            left, right = _raw_inputs(old), _raw_inputs(revised)
            unchanged = sorted(k for k in left.keys() & right.keys() if left[k] == right[k])
            record = {'contract': 'production-revision-v1', 'declaration': copy.deepcopy(declaration),
                'parent': {'job_id': request['job_id'], 'source_id': request['source_id'],
                    'render_receipt_id': state['verified_stages'].get('render', {}).get('receipt_id')},
                'candidate': {'job_id': created['job_id'], 'source_id': revised.identity},
                'protection': proof, 'feedback': [], 'raw_input_comparison': {
                    'unchanged_inputs': unchanged, 'changed_or_added': sorted(set(right) - set(unchanged)),
                    'removed': sorted(set(left) - set(right)), 'cache_transfer': 'not_performed',
                    'scope': 'Source-input comparison only; runtime and actual renderer cache hashes must qualify reuse.'},
                'scope': 'A new immutable source/job variant. No rendering, audio-quality judgment or unverified cache reuse.'}
            new_native = jobs._request(stage / 'job').get('native_dependency')
            spatial_change = production_spatial.describe(request.get('spatial'),
                jobs._request(stage / 'job').get('spatial'), spatial_mode, declaration)
            if spatial_change is not None:
                record['spatial'] = spatial_change
            if inherited_native is not None or new_native is not None:
                record['native_dependency'] = {
                    'mode': 'removed' if new_native is None else ('replaced' if native_bundle is not None else 'inherited'),
                    'parent_manifest_id': inherited_native['manifest_id'] if inherited_native else None,
                    'candidate_manifest_id': new_native['manifest_id'] if new_native else None}
            if packets:
                (stage / 'feedback').mkdir()
            for packet in packets:
                name = 'feedback/' + packet['feedback_id'] + '.json'
                raw = jobs._json(packet)
                path = stage / name
                if not path.exists():
                    path.write_bytes(raw)
                record['feedback'].append({'feedback_id': packet['feedback_id'], 'path': name,
                    'sha256': hashlib.sha256(raw).hexdigest()})
            record['revision_id'] = digest(record)
            (stage / 'revision.json').write_bytes(jobs._json(record))
            _publish_new(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {'revision_id': record['revision_id'], 'id': declaration['id'], 'directory': str(output),
            'job_id': created['job_id'], 'source_id': revised.identity,
            'feedback_records': len(packets), 'protected_clauses': len(proof['clauses']),
            'execution': 'not_started', 'next': 'balag production inspect VARIANT --json'}


def inspect(directory, *, parent=None, max_bytes=12000):
    from .feedback import HASH, verify
    root = _directory(directory)
    record = read_json(root / 'revision.json', MAX_BYTES)
    required = {'contract', 'declaration', 'parent', 'candidate', 'protection', 'feedback',
                'raw_input_comparison', 'scope', 'revision_id'}
    if 'native_dependency' in record:
        required.add('native_dependency')
    if 'spatial' in record:
        required.add('spatial')
    if (set(record) != required or record.get('contract') != 'production-revision-v1'
            or record.get('revision_id') != digest({k: v for k, v in record.items() if k != 'revision_id'})):
        raise BalagError('Corrupt or unknown production revision.')
    _validate(record['declaration'])
    state = jobs.status(root / 'job')
    if {k: state[k] for k in ('job_id', 'source_id')} != record['candidate']:
        raise BalagError('Revision candidate differs from its sealed job/source binding.')
    from . import production_spatial
    candidate_request = jobs._request(root / 'job')
    production_spatial.verify(record.get('spatial'), candidate_request, record['declaration'])
    if 'native_dependency' in record:
        change = record['native_dependency']
        if (not isinstance(change, dict) or set(change) != {'mode', 'parent_manifest_id', 'candidate_manifest_id'}
                or change['mode'] not in ('inherited', 'replaced', 'removed')
                or any(v is not None and (not isinstance(v, str) or not HASH.fullmatch(v))
                    for k, v in change.items() if k != 'mode')):
            raise BalagError('Invalid revision native dependency policy.')
        dependency = jobs._request(root / 'job').get('native_dependency')
        candidate_id = dependency['manifest_id'] if dependency else None
        if (change['candidate_manifest_id'] != candidate_id
                or change['mode'] == 'inherited' and (candidate_id is None or change['parent_manifest_id'] != candidate_id)
                or change['mode'] == 'replaced' and candidate_id is None
                or change['mode'] == 'removed' and (candidate_id is not None or change['parent_manifest_id'] is None)):
            raise BalagError('Revision native dependency differs from its candidate job.')
    for row in record['feedback']:
        if (not isinstance(row, dict) or set(row) != {'feedback_id', 'path', 'sha256'}
                or not isinstance(row['feedback_id'], str) or not HASH.fullmatch(row['feedback_id'])):
            raise BalagError('Invalid immutable feedback identity in revision.')
        expected = 'feedback/' + row['feedback_id'] + '.json'
        if row['path'] != expected:
            raise BalagError('Invalid immutable feedback path in revision.')
        packet = read_json(root / row['path'], MAX_BYTES)
        if verify(packet)['feedback_id'] != row['feedback_id'] or hashlib.sha256(jobs._json(packet)).hexdigest() != row['sha256']:
            raise BalagError('Revision feedback bytes differ from their sealed binding.')
    parent_state, parent_reason = 'unverified_against_parent_job', None
    if parent is not None:
        try:
            current = jobs.status(parent)
            value = {'job_id': current['job_id'], 'source_id': current['source_id'],
                     'render_receipt_id': current['verified_stages'].get('render', {}).get('receipt_id')}
            parent_state = 'current' if value == record['parent'] else 'stale'
            with jobs._locked(parent) as locked:
                production_spatial.verify(record.get('spatial'), candidate_request,
                    record['declaration'], parent_request=jobs._request(locked))
            if 'native_dependency' in record:
                with jobs._locked(parent) as locked:
                    dependency = jobs._request(locked).get('native_dependency')
                native_id = dependency['manifest_id'] if dependency else None
                if record['native_dependency']['parent_manifest_id'] != native_id:
                    parent_state = 'stale'
            if parent_state == 'stale':
                parent_reason = 'Parent source/job/render receipt differs from the recorded audition.'
        except (BalagError, OSError, ValueError) as error:
            parent_state, parent_reason = 'unavailable', str(error)[:500]
    result = {'contract': 'production-revision-inspection-v1', 'revision_id': record['revision_id'],
        'id': record['declaration']['id'], 'parent': record['parent'], 'candidate': record['candidate'],
        'job_state': state['state'], 'next_stage': state['next_stage'],
        'implementation_matches': state['implementation_matches'], 'protection': record['protection'],
        'parent_evidence_status': parent_state, 'parent_reason': parent_reason,
        'feedback_records': len(record['feedback']), 'raw_input_comparison': record['raw_input_comparison'],
        'scope': record['scope']}
    if 'native_dependency' in record:
        result['native_dependency'] = record['native_dependency']
    if 'spatial' in record:
        result['spatial'] = record['spatial']
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Production inspection max-bytes must be1024..131072.')
    if len((json.dumps(result, separators=(',', ':'), ensure_ascii=False) + '\n').encode()) > max_bytes:
        raise BalagError('Revision framing exceeds max-bytes; use a larger budget.')
    return result
