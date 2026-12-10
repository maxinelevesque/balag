"""Bundled immutable recipe descriptions; listing/inspection never loads DSP."""

import copy
from importlib.resources import files
import json

from .errors import BalagError
from .project import digest, identifier

FAMILIES = ("expression", "operator", "resonant", "spectral", "granular", "effects")
MAX_CATALOG_BYTES = 512 * 1024


def _catalog():
    raw = files("balag").joinpath("data/patch_catalog.json").read_bytes()
    if len(raw) > MAX_CATALOG_BYTES:
        raise BalagError("Patch catalog exceeds its metadata bound.")
    value = json.loads(raw)
    if value.get("contract") != "patch-catalog-v1" or value.get("catalog_id") != digest(
        {k: v for k, v in value.items() if k != "catalog_id"}
    ):
        raise BalagError("Bundled patch catalog identity is invalid.")
    seen = set()
    for entry in value["entries"]:
        name = identifier(entry["id"], "catalog ID")
        if (
            name in seen
            or entry["family"] not in FAMILIES
            or entry["declaration_id"] != digest(entry["declaration"])
        ):
            raise BalagError("Patch catalog recipe identity is invalid.")
        if len(json.dumps(entry)) > 32768:
            raise BalagError("A catalog recipe exceeds its bounded inspection size.")
        seen.add(name)
    return value


def summaries(*, family=None):
    if family is not None and family not in FAMILIES:
        raise BalagError("Unknown patch family.")
    catalog = _catalog()
    rows = []
    for entry in catalog["entries"]:
        if family is None or entry["family"] == family:
            rows.append(
                {
                    "id": entry["id"],
                    "family": entry["family"],
                    "kind": entry["kind"],
                    "minimum_source_version": entry["minimum_source_version"],
                    "state": entry["verification"]["state"],
                    "controls": list(entry["controls"]),
                    "macros": entry["macro_names"],
                    "requires_binding": bool(entry["requires_binding"]),
                }
            )
    return {
        "contract": "patch-catalog-list-v1",
        "catalog_id": catalog["catalog_id"],
        "entries": rows,
        "next": "patches show ID --json returns literal declaration, bounded controls, required bindings and exact source/evidence",
    }


def inspect(name):
    identifier(name, "catalog ID")
    catalog = _catalog()
    for entry in catalog["entries"]:
        if entry["id"] == name:
            return {
                "contract": "patch-catalog-entry-v1",
                "catalog_id": catalog["catalog_id"],
                **copy.deepcopy(entry),
            }
    raise BalagError("Unknown catalog ID: " + name)


def inspect_saved(directory):
    """Verify a portable explicit workbench selection, without loading its DSP."""
    import hashlib
    from . import circuit_native2, job_native, jobs
    from .authoring import _directory, read_source
    from .bounded_io import read_json
    from .context import _source_snapshot
    from .job_assets import allowed
    root = _directory(directory)
    value = jobs._unseal(read_json(root/'selected-patch.json', jobs.MAX_METADATA), 'selection_id')
    fields = {'contract','id','workbench_id','variant','minimum_source_version','declaration','parameters',
              'source_id','source_files_sha256','asset_files_sha256','native_manifest_id',
              'native_models','selection','evidence','scope','selection_id'}
    if set(value) != fields or value['contract'] != 'selected-patch-v1':
        raise BalagError('Unknown selected patch contract.')
    project, files = _source_snapshot(root/'source')
    data = read_source(root/'source')
    if (len(data['tracks']) != 1 or len(data['instruments']) != 1
            or project.identity != value['source_id']
            or {k: hashlib.sha256(v).hexdigest() for k,v in files.items()} != value['source_files_sha256']
            or data['instruments'][data['tracks'][0]['instrument']] != value['declaration']
            or data['tracks'][0].get('parameters', {}) != value['parameters']
            or data['config']['schema_version'] != value['minimum_source_version']):
        raise BalagError('Selected patch source/declaration binding changed.')
    for name, expected in value['asset_files_sha256'].items():
        if not allowed(name) or jobs._hash_file(root/'source'/name)['sha256'] != expected:
            raise BalagError('Selected patch consumed assets changed.')
    required = job_native.models(project)
    if required != value['native_models']:
        raise BalagError('Selected patch native requirements changed.')
    if required:
        bundle = circuit_native2.read(root/'native', expected_id=value['native_manifest_id'])
        if list(bundle.models) != required:
            raise BalagError('Selected patch native set differs.')
    elif value['native_manifest_id'] is not None:
        raise BalagError('Selected patch contains an unused native binding.')
    if set(value['evidence']) != {'bank','phrase','context'}:
        raise BalagError('Selected patch lacks its three audition receipts.')
    for evidence in value['evidence'].values():
        request = jobs._unseal(evidence['request'], 'job_id')
        if any(request[key] != evidence[key] for key in ('job_id', 'source_id')):
            raise BalagError('Selected patch job/source binding differs.')
        if set(evidence['stages']) != set(jobs.STAGES):
            raise BalagError('Selected patch audition was incomplete.')
        previous = None
        for name in jobs.STAGES:
            receipt = jobs._unseal(evidence['stages'][name], 'receipt_id')
            if (receipt['job_id'] != evidence['job_id']
                    or receipt['stage'] != name or receipt['parent_receipt_id'] != previous):
                raise BalagError('Selected patch receipt chain differs.')
            previous = receipt['receipt_id']
    selection=value['selection']
    if (not isinstance(selection,dict) or set(selection)-{'feedback'}!={'author_kind','reason'}
            or selection['author_kind'] not in ('human','agent')
            or not isinstance(selection['reason'],str) or not 1<=len(selection['reason'])<=4096):
        raise BalagError('Invalid saved selection attribution.')
    from . import feedback
    observations=selection.get('feedback',[])
    if not isinstance(observations,list) or len(observations)>8:
        raise BalagError('Invalid saved selection feedback.')
    seen=set()
    for packet in observations:
        feedback.verify(packet)
        binding=packet['binding']
        evidence=next((e for e in value['evidence'].values() if e['job_id']==binding['job_id']),None)
        if (packet['feedback_id'] in seen or evidence is None
                or binding!={'job_id':evidence['job_id'],'source_id':evidence['source_id'],
                    'render_receipt_id':evidence['stages']['render']['receipt_id'],
                    'mix_sha256':evidence['stages']['render']['files']['mix.wav']['sha256'],
                    'selection':evidence['request']['selection'],'geometry':evidence['request']['geometry']}):
            raise BalagError('Saved feedback differs from selected canonical audition bindings.')
        seen.add(packet['feedback_id'])
    return {'contract': 'selected-patch-inspection-v1', **value,
            'source': str(root/'source'), 'native_bundle': str(root/'native') if required else None,
            'verification': 'Saved source/assets/native bytes and recorded stage chain; original audio not present.'}


def saved_summary(value):
    """Compact view of an already verified selection; full records stay on disk."""
    from .project import digest
    return {key:value[key] for key in ('id','selection_id','workbench_id','variant','source_id',
            'minimum_source_version','native_models','source','native_bundle','verification')} | {
        'contract':'selected-patch-summary-v1','declaration_id':digest(value['declaration']),
        'parameter_names':sorted(value['declaration'].get('parameters',{})),
        'selection':{k:v for k,v in value['selection'].items() if k!='feedback'},
        'feedback_ids':[p['feedback_id'] for p in value['selection'].get('feedback',[])],
        'auditions':{name:{'job_id':e['job_id'],'render_receipt_id':e['stages']['render']['receipt_id']}
                    for name,e in value['evidence'].items()}}
