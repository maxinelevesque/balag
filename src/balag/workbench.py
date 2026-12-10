"""Bounded instrument auditions compiled to ordinary source and existing sessions.

Planning/compilation/inspection import no DSP and never contact a provider.
"""
import copy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile

from . import jobs, production, production_session
from .authoring import _directory, _dump_toml, _plain, _publish_new, read_source
from .bounded_io import read_json
from .context import _source_snapshot
from .errors import BalagError
from .project import digest, load
from .schemas import DRAFT, ID, _number, _object, _tuple

MAX_SPEC = 2 * 1024 * 1024
MAX_MANIFEST = 2 * 1024 * 1024
SCENES = ('bank', 'phrase', 'context')
DEFAULT_BANK = {'pitches': ['C3', 'C4', 'C5'], 'touches': [0.3, 0.7, 1.0],
                'gates_q': [[1, 2], [4, 1]], 'gap_q': [2, 1], 'tail_q': [16, 1],
                'tempo': 120, 'gain_db': -18, 'parameters': {}}


def schema():
    from .connected21 import schema as mono_schema
    from .poly21 import schema as poly_schema
    from .keybed22 import schema as mechanical_schema
    voicing = {'oneOf': [mono_schema(), poly_schema(), mechanical_schema()]}
    rational = _tuple(_number(0, 65536, integer=True), _number(1, 1024, integer=True))
    parameters = {'type': 'object', 'maxProperties': 64, 'propertyNames': ID,
                  'additionalProperties': _number(-96000, 96000)}
    variant_id = {**ID, 'maxLength': 24}
    variant = _object({'id': variant_id,
        'label': {'type': 'string', 'minLength': 1, 'maxLength': 128},
        'parameters': parameters, 'instrument': {'type': 'object', 'minProperties': 2},
        'voicing': voicing, 'bank_voicing': voicing}, ('id',))
    bank = _object({'pitches': {'type': 'array', 'minItems': 1, 'maxItems': 6,
                                'uniqueItems': True, 'items': {'type': 'string', 'maxLength': 8}},
                    'touches': {'type': 'array', 'minItems': 1, 'maxItems': 4,
                                'uniqueItems': True, 'items': _number(0, 1)},
                    'gates_q': {'type': 'array', 'minItems': 1, 'maxItems': 3,
                                'uniqueItems': True, 'items': rational},
                    'gap_q': rational, 'tail_q': rational, 'tempo': _number(30, 300),
                    'gain_db': _number(-60, 12), 'parameters': parameters, 'voicing': voicing,
                    'articulation': _object({
                        'kind': {'enum':['repeated','connected']},
                        'steps': {'type':'array','minItems':2,'maxItems':8,
                            'items':_object({'at_q':rational,'transpose':_number(-48,48,integer=True)},
                                            ('at_q','transpose'))},
                        'voicing': voicing},
                        ('kind','steps','voicing'))})
    return {'$schema': DRAFT, '$id': 'urn:balag:instrument-workbench:1', **_object({
        'schema_version': {'type': 'integer', 'const': 1}, 'id': ID, 'track': ID,
        'phrase_bars': _tuple(_number(1, 256, integer=True), _number(1, 256, integer=True)),
        'bank': bank, 'variants': {'type': 'array', 'minItems': 2, 'maxItems': 8, 'items': variant}},
        ('schema_version', 'id', 'track', 'phrase_bars', 'variants'))}


def _normalize(project, spec):
    from jsonschema import Draft202012Validator
    from .notation import midi
    _plain(spec)
    error = next(Draft202012Validator(schema()).iter_errors(spec), None)
    if error:
        raise BalagError('Instrument workbench: ' + error.message[:500])
    spec = copy.deepcopy(spec)
    ids = [v['id'] for v in spec['variants']]
    if len(set(ids)) != len(ids) or ids[0] != 'baseline' or 'original' in ids:
        raise BalagError('Workbench needs distinct variants starting with baseline.')
    if set(spec['variants'][0]) - {'id', 'label'}:
        raise BalagError('Baseline is the unchanged instrument/control source.')
    first, last = spec['phrase_bars']
    if not 1 <= first <= last <= project.config['bars']:
        raise BalagError('Workbench phrase bars exceed the source.')
    track = next((t for t in project.tracks if t['id'] == spec['track']), None)
    if track is None:
        raise BalagError('Unknown workbench track.')
    if sum(t['instrument'] == track['instrument'] for t in project.tracks) != 1:
        raise BalagError('Selected instrument is shared; prepare an explicit independent binding first.')
    spec['bank'] = copy.deepcopy(DEFAULT_BANK) | spec.get('bank', {})
    bank = spec['bank']
    for pitch in bank['pitches']:
        midi(pitch)
    for value in bank['gates_q']:
        if not 0 < Fraction(*value) <= 64:
            raise BalagError('Bank gates must be positive and at most 64 quarters.')
    for name in ('gap_q', 'tail_q'):
        if not 0 <= Fraction(*bank[name]) <= 128:
            raise BalagError('Bank gap/tail exceed 128 quarters.')
    count = len(bank['pitches']) * len(bank['touches']) * len(bank['gates_q'])
    if 'voicing' in bank and 'articulation' in bank:
        raise BalagError('Declare bank voicing either directly or inside articulation, not both.')
    if 'articulation' in bank:
        articulation=bank['articulation']
        steps=articulation['steps']
        offsets=[Fraction(*s['at_q']) for s in steps]
        if offsets[0]!=0 or offsets[-1]>64 or any(a>=b for a,b in zip(offsets,offsets[1:])):
            raise BalagError('Bank articulation offsets start at zero and strictly increase through64quarters.')
        shifts=[s['transpose'] for s in steps]
        if (articulation['kind']=='repeated' and any(shifts)
                or articulation['kind']=='connected' and not any(shifts)):
            raise BalagError('Repeated bank steps keep pitch; connected steps declare a pitch change.')
        if any(not 0<=midi(p)+shift<=127 for p in bank['pitches'] for shift in shifts):
            raise BalagError('Bank transposition exceeds MIDI0..127.')
        count*=len(steps)
    if count > 64:
        raise BalagError('Bank matrix exceeds 64 notes; reduce the declared grid.')
    for variant in spec['variants']:
        variant.setdefault('label', variant['id'])
        for parameter in variant.get('parameters', {}):
            if parameter in track.get('continuous_parameters', {}) or parameter in track.get('parameter_automation', {}):
                raise BalagError('Variant control is automated: ' + parameter +
                                 '; use an explicitly prepared source instead of silently overriding it.')
    return spec, track


def _variant(data, spec, variant):
    value = copy.deepcopy(data)
    track = next(t for t in value['tracks'] if t['id'] == spec['track'])
    instrument = track['instrument']
    if 'instrument' in variant:
        if variant['instrument'].get('id') != instrument:
            raise BalagError('Replacement instrument must retain its declared ID.')
        value['instruments'][instrument] = copy.deepcopy(variant['instrument'])
    if 'voicing' in variant:
        track['voicing'] = copy.deepcopy(variant['voicing'])
    if variant.get('parameters'):
        track.setdefault('parameters', {}).update(variant['parameters'])
    return value


def _bank(data, spec, *, variant_parameters=None, variant_voicing=None):
    bank = spec['bank']
    original = next(t for t in data['tracks'] if t['id'] == spec['track'])
    articulation=bank.get('articulation')
    steps=articulation['steps'] if articulation else [{'at_q':[0,1],'transpose':0}]
    extent=Fraction(*steps[-1]['at_q'])+max(Fraction(*q) for q in bank['gates_q'])
    slot = math.ceil((extent + Fraction(*bank['gap_q'])) / 4) * 4
    notes, cells = [], []
    groups=0
    from .notation import midi
    for pitch in bank['pitches']:
        for touch in bank['touches']:
            for gate in bank['gates_q']:
                base=groups*slot
                for step in steps:
                    at=base+Fraction(*step['at_q'])
                    n=midi(pitch)+step['transpose']
                    shifted=(('C','C#','D','D#','E','F','F#','G','G#','A','A#','B')[n%12]+str(n//12-1)
                             if step['transpose'] else pitch)
                    name = f'bank-{len(notes) + 1}'
                    coordinates=[at.numerator,at.denominator]
                    notes.append({'id': name, 'at_q': coordinates, 'duration_q': gate,
                                  'pitch': shifted, 'touch': touch})
                    cells.append({'id': name, 'pitch': shifted, 'touch': touch,
                                  'gate_q': gate, 'at_q': coordinates,
                                  'bars': [base // 4 + 1, (base + slot) // 4]})
                groups+=1
    bars = math.ceil((groups * slot + Fraction(*bank['tail_q'])) / 4)
    if not 1 <= bars <= 256:
        raise BalagError('Bank geometry exceeds 256 bars; reduce grid/gates/gaps.')
    config = copy.deepcopy(data['config'])
    for name in ('master_gain_automation', 'tempo_map'):
        config.pop(name, None)
    config.update(schema_version=max(15, config['schema_version']),
                  title='Register/touch instrument bank', tempo=bank['tempo'],
                  beats_per_bar=4, bars=bars, master_gain_db=0, master_effects=[], buses=[])
    track = {'id': spec['track'], 'instrument': original['instrument'],
             'gain_db': bank['gain_db'], 'notes': notes}
    if articulation:
        config.update(schema_version=max(21,config['schema_version']),
                      title=articulation['kind'].title()+' instrument performance bank')
        track['voicing']=copy.deepcopy(articulation['voicing'])
    elif 'voicing' in bank:
        track['voicing'] = copy.deepcopy(bank['voicing'])
    if variant_voicing is not None:
        track['voicing'] = copy.deepcopy(variant_voicing)
    if 'voicing' in track:
        config['schema_version'] = max(21, config['schema_version'])
    # A bank is a separate performance. Never silently borrow phrase-time pedal
    # coordinates or replace physical damping with an amplitude envelope.
    if 'mechanical' in data['instruments'][original['instrument']] and 'voicing' not in track:
        raise BalagError('Physical bank needs explicit bank voicing, separate from phrase damper coordinates.')
    parameters = (copy.deepcopy(original.get('parameters', {})) | bank['parameters']
                  | (variant_parameters or {}))
    if parameters:
        track['parameters'] = parameters
    return {'config': config, 'patterns': {}, 'tracks': [track],
            'instruments': {original['instrument']: data['instruments'][original['instrument']]}}, cells


def _write_data(data, directory):
    directory.mkdir(parents=True)
    (directory/'instruments').mkdir()
    (directory/'balag.toml').write_text(_dump_toml(data['config']))
    (directory/'patterns.toml').write_text(_dump_toml(data['patterns']))
    (directory/'arrangement.toml').write_text(_dump_toml({'tracks': data['tracks']}, compact_notes=True))
    for name, patch in data['instruments'].items():
        (directory/'instruments'/f'{name}.toml').write_text(_dump_toml(patch))
    project, files = _source_snapshot(directory)
    return project, {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}


def _declaration(project, track, name):
    return {'schema_version': 1, 'id': name,
            'reason': 'Explicit instrument alternative; source changes, not a hearing/preference claim.',
            'protect': [{'bars': [1, project.config['bars']], 'tracks': [t['id']],
                         'aspects': ['written'] if t['id'] == track else list(production.ASPECTS)}
                        for t in project.tracks],
            'protect_controls': ['project:tempo', 'project:sample_rate', 'project:seed',
                                 'project:bars', 'project:beats_per_bar', 'master',
                                 *(['project:tempo_map'] if 'tempo_map' in project.config else []),
                                 *('bus:' + b['id'] for b in project.config.get('buses', []))]}


def compile_project(directory, spec, output, *, native_bundle=None):
    from . import circuit_native2, job_native, sample_stage
    from .job_assets import consumed_ids
    source = _directory(directory)
    project, original = _source_snapshot(source)
    normalized, track = _normalize(project, spec)
    data = read_source(source)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output == source or output.is_relative_to(source):
        raise BalagError('Workbench needs a new output outside its original source.')
    pool = circuit_native2.read(native_bundle) if native_bundle is not None else None
    stage = Path(tempfile.mkdtemp(prefix='.instrument-workbench-', dir=output.parent))
    native_sets, rows, banks = {}, [], {}
    source_bytes = 0
    try:
        (stage/'materials').mkdir()
        (stage/'native-sets').mkdir()
        (stage/'jobs').mkdir()
        (stage/'sessions').mkdir()
        baseline_projects = {}
        for variant in normalized['variants']:
            name = variant['id']
            context = _variant(data, normalized, variant)
            bank, bank_cells = _bank(context, normalized, variant_parameters=variant.get('parameters'),
                                    variant_voicing=variant.get('bank_voicing'))
            banks[name] = bank_cells
            materials = {}
            for scene, material in (('context', context), ('bank', bank)):
                draft = stage/'draft'
                parsed, hashes = _write_data(material, draft)
                path = stage/'materials'/name/scene
                path.parent.mkdir(exist_ok=True)
                ids = consumed_ids(parsed)
                if ids:
                    sample_stage.stage(draft, source, path)
                    shutil.rmtree(draft)
                else:
                    draft.rename(path)
                parsed = load(path)
                parsed.events()
                asset_hashes = (read_json(path/'sample-stage.json', jobs.MAX_METADATA)['asset_files_sha256']
                                if ids else {})
                source_bytes += sum(p.stat().st_size for p in path.rglob('*') if p.is_file())
                if source_bytes > jobs.MAX_TOTAL:
                    raise BalagError('Materialized workbench inputs exceed 512 MiB.')
                required = job_native.models(parsed)
                bundle = None
                if required:
                    if pool is None or not set(required) <= set(pool.models):
                        raise BalagError('Workbench requires a verified pool containing models: ' + ', '.join(required))
                    key = digest(required)[:24]
                    bundle = stage/'native-sets'/key
                    if key not in native_sets:
                        if list(pool.models) == required:
                            if pool.manifest['contract'] == circuit_native2.CONTRACT:
                                circuit_native2._publish(pool.manifest, pool.binaries, bundle)
                            else:
                                from . import circuit_native
                                circuit_native._publish(pool.manifest, pool.binaries['BalagOTACircuits.so'], bundle)
                        else:
                            circuit_native2.select(native_bundle, required, bundle, expected_id=pool.id,
                                                   max_bytes=65536)
                        native_sets[key] = circuit_native2.read(bundle).id
                declaration = _declaration(parsed, normalized['track'], name)
                if name == 'baseline':
                    if scene == 'context' and parsed.identity != project.identity:
                        raise BalagError('Baseline context differs from the original source.')
                    baseline_projects[scene] = parsed
                else:
                    production.protection_proof(baseline_projects[scene], parsed, declaration)
                materials[scene] = (path, parsed, hashes, asset_hashes, bundle, required)
            for scene in SCENES:
                path, parsed, hashes, asset_hashes, bundle, required = materials['bank' if scene == 'bank' else 'context']
                selection = {'bars': [1, parsed.config['bars']] if scene == 'bank' else normalized['phrase_bars'],
                             'solo': normalized['track'] if scene == 'phrase' else None,
                             'stems': False}
                row = {'id': scene+'-'+name, 'scene': scene, 'variant': name,
                       'label': variant['label'], 'source_path': path.relative_to(stage).as_posix(),
                       'source_id': parsed.identity, 'source_files_sha256': hashes,
                       'asset_files_sha256': asset_hashes,
                       'selection': selection, 'session_path': 'sessions/'+scene,
                       'entry': 'original' if name == 'baseline' else name,
                       'native_path': bundle.relative_to(stage).as_posix() if bundle else None,
                       'native_manifest_id': circuit_native2.read(bundle).id if bundle else None,
                       'native_models': required,
                       'source_seconds_before_crop': parsed.duration_seconds,
                       'audition_seconds': parsed.seconds_at_bar(selection['bars'][1]+1)
                           - parsed.seconds_at_bar(selection['bars'][0])}
                if name == 'baseline':
                    job = stage/'jobs'/row['id']
                    jobs.create_job(path, job, bars='-'.join(map(str, selection['bars'])),
                                    solo=selection['solo'], native_bundle=bundle)
                    production_session.create(job, stage/row['session_path'], id=normalized['id'][:36]+'-'+scene)
                rows.append(row)
        if pool is not None and not native_sets:
            raise BalagError('No workbench voice consumes native models; omit the unused pool.')
        _, current = _source_snapshot(source)
        if current != original:
            raise BalagError('Original source changed during workbench compilation.')
        manifest = {'contract': 'instrument-workbench-v1', 'spec': normalized,
                    'base_source_id': project.identity,
                    'base_source_files_sha256': {k: hashlib.sha256(v).hexdigest() for k,v in original.items()},
                    'cells': rows, 'bank_notes': banks, 'native_pool_id': pool.id if pool else None,
                    'policy': 'Explicit alternatives. Bank uses dry patch/static parameters and declared gaps; '
                              'context retains full history/automation. No hearing, normalization or automatic selection.'}
        manifest = jobs._seal(manifest, 'workbench_id')
        raw = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
        if len(raw) > MAX_MANIFEST:
            raise BalagError('Workbench manifest exceeds 2 MiB.')
        (stage/'workbench.json').write_bytes(raw+b'\n')
        _publish_new(stage, output)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return inspect(output, max_bytes=131072)


def _read(directory):
    root = _directory(directory)
    value = jobs._unseal(read_json(root/'workbench.json', MAX_MANIFEST), 'workbench_id')
    if (set(value) != {'contract','spec','base_source_id','base_source_files_sha256','cells',
                      'bank_notes','native_pool_id','policy','workbench_id'}
            or value.get('contract') != 'instrument-workbench-v1' or not isinstance(value.get('cells'), list)):
        raise BalagError('Unknown workbench manifest.')
    if not 6 <= len(value['cells']) <= 24:
        raise BalagError('Workbench cell count is outside bounds.')
    from jsonschema import Draft202012Validator
    if next(Draft202012Validator(schema()).iter_errors(value.get('spec')), None):
        raise BalagError('Invalid saved workbench specification.')
    variants = value['spec']['variants']
    if (set(value['spec'].get('bank', {})) - {'articulation', 'voicing'} != set(DEFAULT_BANK)
            or any('label' not in variant for variant in variants)
            or set(variants[0]) - {'id','label'}):
        raise BalagError('Saved workbench defaults/baseline are not canonical.')
    ids = [v['id'] for v in variants]
    expected = [(v, s) for v in ids for s in SCENES]
    if ids[0] != 'baseline' or len(set(ids)) != len(ids) or len(expected) != len(value['cells']):
        raise BalagError('Invalid workbench variant sequence.')
    for row, (variant, scene) in zip(value['cells'], expected):
        source_scene = 'bank' if scene == 'bank' else 'context'
        if (not isinstance(row, dict) or set(row) != {'id','scene','variant','label','source_path',
                'source_id','source_files_sha256','asset_files_sha256','selection','session_path',
                'entry','native_path','native_manifest_id','native_models','source_seconds_before_crop',
                'audition_seconds'}):
            raise BalagError('Invalid workbench cell fields.')
        if (row['id'] != scene+'-'+variant or row['variant'] != variant or row['scene'] != scene
                or row['source_path'] != f'materials/{variant}/{source_scene}'
                or row['session_path'] != 'sessions/'+scene
                or row['entry'] != ('original' if variant == 'baseline' else variant)
                or not isinstance(row['source_id'], str) or not re.fullmatch('[a-f0-9]{64}', row['source_id'])):
            raise BalagError('Invalid workbench cell identity/path.')
        if row['native_path'] is not None and (not isinstance(row['native_path'], str)
                or not re.fullmatch('native-sets/[a-f0-9]{24}', row['native_path'])):
            raise BalagError('Invalid workbench native path.')
        selection = row['selection']
        if (not isinstance(selection, dict) or set(selection) != {'bars','solo','stems'}
                or selection['stems'] is not False
                or selection['solo'] != (value['spec']['track'] if scene == 'phrase' else None)
                or not isinstance(selection['bars'], list) or len(selection['bars']) != 2
                or any(type(n) is not int for n in selection['bars'])
                or not 1 <= selection['bars'][0] <= selection['bars'][1] <= 256
                or scene != 'bank' and selection['bars'] != value['spec']['phrase_bars']):
            raise BalagError('Invalid workbench selection.')
        for field in ('source_files_sha256','asset_files_sha256'):
            if (not isinstance(row[field], dict) or len(row[field]) > 512
                    or any(not isinstance(k,str) or not isinstance(v,str)
                           or not re.fullmatch('[a-f0-9]{64}',v) for k,v in row[field].items())):
                raise BalagError('Invalid workbench material inventory.')
        for field in ('source_seconds_before_crop','audition_seconds'):
            if type(row[field]) not in (int,float) or not math.isfinite(row[field]) or row[field] <= 0:
                raise BalagError('Invalid workbench duration.')
    return root, value


def _verify_cell(root, value, row):
    from . import circuit_native2, job_native
    from .job_assets import allowed as asset_allowed
    source = root/row['source_path']
    project, files = _source_snapshot(source)
    baseline = load(root/'materials/baseline/context')
    if baseline.identity != value['base_source_id']:
        raise BalagError('Workbench baseline source differs from its captured original.')
    if (project.identity != row['source_id'] or
            {k: hashlib.sha256(v).hexdigest() for k,v in files.items()} != row['source_files_sha256']):
        raise BalagError('Workbench material changed after compilation.')
    for name, expected in row['asset_files_sha256'].items():
        if not asset_allowed(name) or jobs._hash_file(source/name)['sha256'] != expected:
            raise BalagError('Workbench consumed asset bytes changed.')
    required = job_native.models(project)
    if row['native_models'] != required:
        raise BalagError('Workbench native requirements changed.')
    if row['native_path'] is not None:
        bundle = circuit_native2.read(root/row['native_path'], expected_id=row['native_manifest_id'])
        if list(bundle.models) != required:
            raise BalagError('Workbench bundle must exactly match its source models.')
    elif required or row['native_manifest_id'] is not None:
        raise BalagError('Missing workbench native input.')
    base = read_source(root/'materials/baseline/context')
    variant = next(x for x in value['spec']['variants'] if x['id'] == row['variant'])
    expected = _variant(base, value['spec'], variant)
    if row['scene'] == 'bank':
        expected, _ = _bank(expected, value['spec'], variant_parameters=variant.get('parameters'),
                            variant_voicing=variant.get('bank_voicing'))
    if read_source(source) != expected:
        raise BalagError('Workbench material differs from its explicit variant recipe.')
    expected_bars = [1, project.config['bars']] if row['scene'] == 'bank' else value['spec']['phrase_bars']
    if row['selection']['bars'] != expected_bars:
        raise BalagError('Workbench selection differs from its declared scene.')
    return project


def _registered(root, row):
    session = root/row['session_path']
    value = production_session._read(session)
    entry = next((x for x in value['entries'] if x['id'] == row['entry']), None)
    if entry is None:
        return None, None
    job, state = production_session._job(session, entry)
    with jobs._locked(job) as locked:
        request = jobs._request(locked)
    if (state['source_id'] != row['source_id']
            or any(request['selection'][key] != row['selection'][key] for key in ('bars','solo','stems'))
            or request['source_files_sha256'] != row['source_files_sha256']
            or request.get('native_dependency', {}).get('manifest_id') != row['native_manifest_id']):
        raise BalagError('Workbench registered job differs from its immutable cell declaration.')
    return job, state


def resume(directory, *, cell=None, all_cells=False, wait_seconds=0):
    """Explicit serial execution; each ordinary session remains authoritative."""
    from . import production_remote
    production_remote._controls(None, None, wait_seconds)
    if type(all_cells) is not bool or all_cells and cell is not None:
        raise BalagError('Choose one workbench cell or --all, not both.')
    root, value = _read(directory)
    if cell is not None and not any(row['id'] == cell for row in value['cells']):
        raise BalagError('Unknown workbench cell.')
    results = []
    with production_session._control(root):
        for row in value['cells']:
            if cell is not None and row['id'] != cell:
                continue
            _verify_cell(root, value, row)
            job, state = _registered(root, row)
            if state is not None and state['state'] == 'complete':
                if cell is not None:
                    results.append({'cell': row['id'], 'execution': 'not_started_complete_job'})
                continue
            # Do not leave a different started cell unresolved and start a new
            # cloud request. Its existing session controller owns liveness.
            for other in value['cells']:
                if other['id'] == row['id']:
                    continue
                group = root/other['session_path']
                registry = production_session._read(group)
                entry = next((x for x in registry['entries'] if x['id'] == other['entry']), None)
                if entry and entry['remote_expected']:
                    _, existing = _registered(root, other)
                    if existing['state'] != 'complete':
                        raise BalagError('Resume the previously started workbench cell first: ' + other['id'])
            session = root/row['session_path']
            if job is None:
                original, original_state = _registered(root, next(
                    x for x in value['cells'] if x['scene'] == row['scene'] and x['variant'] == 'baseline'))
                if original_state['state'] != 'complete':
                    return {'execution': 'baseline_required', 'required_cell': row['scene']+'-baseline',
                            'workbench_id': value['workbench_id'], 'completed': results}
                production_session.select(session, 'original')
                source = root/row['source_path']
                declaration = _declaration(load(source), value['spec']['track'], row['variant'])
                production_session.revise(session, source, declaration,
                    native_bundle=root/row['native_path'] if row['native_path'] else None)
                job, state = _registered(root, row)
            else:
                original, _ = _registered(root, next(
                    x for x in value['cells'] if x['scene'] == row['scene'] and x['variant'] == 'baseline'))
            # Reuse only exact verified raw nodes under the parent's declared
            # runtime. The actual worker still resolves its runtime and keys.
            if row['variant'] != 'baseline' and not (job/'cache-binding.json').exists():
                binding = original/'cache-binding.json'
                if binding.exists():
                    from . import production_cache
                    runtime = read_json(binding, jobs.MAX_METADATA)['runtime']
                    with jobs._locked(job) as locked:
                        candidate_request = jobs._request(locked)
                    # Exact native identity is job-wide. A changed bundle cannot
                    # inherit the parent's binding, even for unchanged raw tracks.
                    if production_cache.native_runtime_matches(candidate_request,runtime):
                        spec = {'schema_version': 1, 'runtime': runtime}
                        plan = production_cache.plan(original, job, spec, max_bytes=131072)
                        if plan['execution_blockers']:
                            raise BalagError('Workbench cache preflight blocked: '+','.join(plan['execution_blockers']))
                        if plan['copy_bytes']:
                            receipts = root/'cache-seeds'
                            receipts.mkdir(exist_ok=True)
                            production_cache.seed(original, job, spec, plan['plan_id'], receipts/(row['id']+'.json'))
            production_session.select(session, row['entry'])
            result = production_session.resume(session, wait_seconds=wait_seconds)
            final = jobs.status(job)
            results.append({'cell': row['id'], 'job_id': final['job_id'], 'state': final['state'],
                            'execution': result['execution']})
            if final['state'] != 'complete' or not all_cells:
                break
    return {'contract': 'instrument-workbench-execution-v1', 'workbench_id': value['workbench_id'],
            'completed': results, 'scope': 'Serial existing production-session controllers; no local DSP.'}


def comparison_plan(directory, cell, spec, *, max_bytes=32768):
    """Plan derivatives of saved canonical audio through the existing packager."""
    from . import audition_package
    root, value = _read(directory)
    row = next((r for r in value['cells'] if r['id'] == cell), None)
    if row is None or row['variant'] == 'baseline':
        raise BalagError('Comparison needs an alternative cell, paired with its same-scene baseline.')
    baseline = next(r for r in value['cells'] if r['scene'] == row['scene'] and r['variant'] == 'baseline')
    for item in (baseline, row):
        _verify_cell(root, value, item)
    before, _ = _registered(root, baseline)
    after, _ = _registered(root, row)
    if after is None:
        raise BalagError('Alternative is planned; render its existing session first.')
    result = audition_package.plan(before, after, spec, max_bytes=max_bytes)
    result.update(workbench_id=value['workbench_id'], cell=cell,
                  jobs={'before': str(before), 'after': str(after)})
    if len(jobs._json(result)) > max_bytes:
        raise BalagError('Workbench comparison exceeds max-bytes; request a larger budget.')
    return result


def promote(directory, variant, output, *, reason, author_kind='agent', feedback_paths=()):
    """Save a portable selected patch/bank and bound evidence; no quality claim."""
    from . import patch_catalog
    if author_kind not in ('human', 'agent') or not isinstance(reason, str) or not 1 <= len(reason) <= 4096:
        raise BalagError('Selection needs human/agent attribution and a 1..4096 character reason.')
    root, value = _read(directory)
    rows = [r for r in value['cells'] if r['variant'] == variant]
    if not rows:
        raise BalagError('Unknown selected variant.')
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(root):
        raise BalagError('Promote into a new portable catalog directory outside the workbench.')
    evidence = {}
    selected_jobs={}
    for row in rows:
        _verify_cell(root, value, row)
        job, state = _registered(root, row)
        if job is None or state['state'] != 'complete':
            raise BalagError('Selection requires complete verified bank, phrase and context auditions.')
        evidence[row['scene']] = {key: state[key] for key in ('job_id', 'source_id')}
        selected_jobs[state['job_id']]=job
        with jobs._locked(job) as locked:
            evidence[row['scene']]['request'] = jobs._request(locked)
            previous = None
            receipts = {}
            for name in jobs.STAGES:
                receipt = jobs._stage(locked, name, evidence[row['scene']]['request'], previous)
                receipts[name] = receipt
                previous = receipt['receipt_id']
            evidence[row['scene']]['stages'] = receipts
    if not isinstance(feedback_paths,(tuple,list)) or len(feedback_paths)>8:
        raise BalagError('Selection feedback supports at most eight explicit paths.')
    observations=[]
    from . import feedback
    for path in feedback_paths:
        packet=feedback.verify(read_json(path,feedback.MAX_BYTES))
        job=selected_jobs.get(packet['binding']['job_id'])
        if job is None or feedback.inspect(path,job=job)['evidence_status']!='current':
            raise BalagError('Selection feedback must bind current canonical audio of a selected variant scene.')
        if any(p['feedback_id']==packet['feedback_id'] for p in observations):
            raise BalagError('Selection feedback IDs must be distinct.')
        observations.append(packet)
    if len(jobs._json(observations))>128*1024:
        raise BalagError('Selection feedback exceeds128KiB; use a smaller explicit record.')
    bank = next(r for r in rows if r['scene'] == 'bank')
    stage = Path(tempfile.mkdtemp(prefix='.selected-patch-', dir=output.parent))
    try:
        for name, expected in (bank['source_files_sha256'] | bank['asset_files_sha256']).items():
            destination = stage/'source'/name
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open('xb') as stream:
                actual = jobs._hash_file(root/bank['source_path']/name, copy_to=stream)
            if actual['sha256'] != expected:
                raise BalagError('Selected patch input changed while copying.')
        if bank['native_path']:
            from . import circuit_native, circuit_native2
            bundle = circuit_native2.read(root/bank['native_path'], expected_id=bank['native_manifest_id'])
            if bundle.manifest['contract'] == circuit_native2.CONTRACT:
                circuit_native2._publish(bundle.manifest, bundle.binaries, stage/'native')
            else:
                circuit_native._publish(bundle.manifest, bundle.binaries['BalagOTACircuits.so'], stage/'native')
        data = read_source(stage/'source')
        record = {'contract': 'selected-patch-v1', 'id': value['spec']['id']+'-'+variant,
                  'workbench_id': value['workbench_id'], 'variant': variant,
                  'minimum_source_version': data['config']['schema_version'],
                  'declaration': data['instruments'][data['tracks'][0]['instrument']],
                  'parameters': data['tracks'][0].get('parameters', {}),
                  'source_id': bank['source_id'], 'source_files_sha256': bank['source_files_sha256'],
                  'asset_files_sha256': bank['asset_files_sha256'],
                  'native_manifest_id': bank['native_manifest_id'], 'native_models': bank['native_models'],
                  'selection': {'author_kind': author_kind, 'reason': reason},
                  'evidence': evidence,
                  'scope': 'Explicit attributed selection with retained literal patch/controls, ordinary bank, '
                           'owned assets and native bytes. Saved receipts bind prior auditions, not copied audio '
                           'or a new listening/host-compatibility certification.'}
        if observations:
            record['selection']['feedback']=observations
        if len(jobs._json(record))>jobs.MAX_METADATA:
            raise BalagError('Selected patch exceeds the existing metadata budget.')
        (stage/'selected-patch.json').write_bytes(jobs._json(jobs._seal(record, 'selection_id')))
        patch_catalog.inspect_saved(stage)
        _publish_new(stage, output)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return patch_catalog.inspect_saved(output)


def source_diff(directory,cell,*,max_bytes=12000):
    from .context_diff import semantic_diff
    root,value=_read(directory)
    row=next((r for r in value['cells'] if r['id']==cell),None)
    if row is None or row['variant']=='baseline':
        raise BalagError('Workbench diff requires an explicit non-baseline cell.')
    baseline=next(r for r in value['cells'] if r['scene']==row['scene'] and r['variant']=='baseline')
    _verify_cell(root,value,baseline)
    _verify_cell(root,value,row)
    return semantic_diff(root/baseline['source_path'],root/row['source_path'],
                         bars=row['selection']['bars'],max_bytes=max_bytes)


def inspect(directory, *, cell=None, max_bytes=12000):
    root, value = _read(directory)
    rows = [row for row in value['cells'] if cell is None or row['id'] == cell]
    if not rows:
        raise BalagError('Unknown workbench cell.')
    result = {'contract': 'instrument-workbench-status-v1', 'workbench_id': value['workbench_id'],
              'id': value['spec']['id'], 'base_source_id': value['base_source_id'], 'cells': [],
              'policy': value['policy'], 'plan': {
                  'jobs': len(value['cells']),
                  'total_audition_seconds': sum(r['audition_seconds'] for r in value['cells']),
                  'total_source_seconds_before_crop': sum(r['source_seconds_before_crop'] for r in value['cells']),
                  'cost_policy': 'Durations/jobs only; full source precedes crop. No price or speed prediction.'}}
    for row in rows:
        session = production_session._read(root/row['session_path'])
        entry = next((x for x in session['entries'] if x['id'] == row['entry']), None)
        result['cells'].append({key: row[key] for key in ('id','scene','variant','label','source_id',
                                                       'native_models','audition_seconds','source_seconds_before_crop')}
                              | {'registration': 'registered' if entry else 'planned',
                                 'job_id': entry['job_id'] if entry else None})
        if cell is not None:
            _verify_cell(root, value, row)
            job, state = _registered(root, row)
            if entry:
                result['job'] = {'path': str(job), 'state': state['state'],
                                 'verified_stages': list(state['verified_stages']),
                                 'implementation_matches': state['implementation_matches']}
    result['verification'] = 'Immutable plan and registered IDs; full artifact verification only for a selected cell.'
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072 or len(jobs._json(result)) > max_bytes:
        raise BalagError('Workbench status needs a sufficient 1024..131072 byte budget; select a cell or request more bytes.')
    return result
