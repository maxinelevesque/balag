"""Registered native model sets; pure reads/composition, worker-only activation.

The accepted OTA-only v1 reader/manifest remains unchanged. V2 does not compile
or download artifacts, and metadata inspection never establishes a live host.
"""
import copy
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile

from . import circuit_native as previous
from .authoring import _directory, _publish_new
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest

CONTRACT = 'native-circuit-bundle-v2'
MAX_MODELS = 8
BUILD_FIELDS = ('compiler', 'flags', 'headers_sha256', 'packages')


@dataclass(frozen=True)
class Bundle:
    manifest: dict
    kernels: tuple
    binaries: dict = field(repr=False)

    @property
    def id(self):
        return self.manifest['id']

    @property
    def host(self):
        return self.manifest['host']

    @property
    def models(self):
        return tuple(row['model'] for row in self.kernels)


def kernel_record(model):
    """Complete approved model declaration, without claiming its host is live."""
    registered = previous.registry_record(model)
    keys = registered.get('manifest_build_fields', BUILD_FIELDS)
    build = {key: copy.deepcopy(registered['build_record'][key]) for key in keys}
    if digest(build) != registered['build_identity']:
        raise BalagError('Registered native model build identity is inconsistent.')
    return {'model': model, 'artifact': {k: registered[k] for k in ('file', 'sha256', 'bytes')},
        'kernel_sources_sha256': copy.deepcopy(registered['kernel_sources_sha256']),
        'build': build, 'origin': copy.deepcopy(registered['origin'])}


def schema():
    from .schemas import DRAFT, _object, _number
    hashed = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
    text = {'type': 'string', 'minLength': 1, 'maxLength': 256}
    hashes = {'type': 'object', 'minProperties': 1, 'maxProperties': 256,
        'propertyNames': text, 'additionalProperties': hashed}
    build = _object({'compiler': text,
        'flags': {'type': 'array', 'minItems': 1, 'maxItems': 32, 'items': text},
        'headers_sha256': hashes,
        'packages': {'type': 'array', 'minItems': 1, 'maxItems': 8, 'items': text},
        'commands': {'type': 'array', 'minItems': 1, 'maxItems': 8, 'items': {
            'type': 'array', 'minItems': 1, 'maxItems': 64, 'items': text}},
        'build_driver_sha256': hashed}, BUILD_FIELDS)
    kernel = _object({'model': {'type': 'string', 'pattern': '^[a-z][a-z0-9_]{0,63}$'},
        'artifact': _object({'file': {'type': 'string', 'pattern': r'^[A-Za-z0-9_-]{1,64}\.so$'},
            'sha256': hashed, 'bytes': _number(64, previous.MAX_BINARY, integer=True)}, ('file', 'sha256', 'bytes')),
        'kernel_sources_sha256': hashes, 'build': build,
        'origin': _object({'source_commit': {'type': 'string', 'pattern': '^[a-f0-9]{40}$'},
            'raw_pack_sha256': hashed}, ('source_commit', 'raw_pack_sha256'))},
        ('model', 'artifact', 'kernel_sources_sha256', 'build', 'origin'))
    result = _object({'contract': {'const': CONTRACT}, 'id': hashed,
        'host': copy.deepcopy(previous.schema()['properties']['host']),
        'models': {'type': 'array', 'minItems': 1, 'maxItems': MAX_MODELS, 'items': kernel}},
        ('contract', 'id', 'host', 'models'))
    result.update({'$schema': DRAFT, '$id': 'urn:balag:schema:native-circuit-bundle:2',
        '$comment': 'Staged registered model-set provenance; not public source18 enablement or live host compatibility.'})
    return result


def _manifest(value):
    from jsonschema import Draft202012Validator
    try:
        raw = json.dumps(value, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise BalagError('Native-v2 manifest requires finite bounded JSON values.') from None
    if len(raw) > previous.MAX_METADATA:
        raise BalagError('Native-v2 manifest exceeds64KiB.')
    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError('Native-v2 manifest: '+error.message[:400])
    if value['id'] != digest({k: v for k, v in value.items() if k != 'id'}):
        raise BalagError('Native-v2 manifest identity differs from its content.')
    models = [row['model'] for row in value['models']]
    if models != sorted(set(models)):
        raise BalagError('Native-v2 models must be a unique canonical sorted set.')
    artifacts = {}
    for row in value['models']:
        folder = previous.kernel_directory(row['model'])
        if row != kernel_record(row['model']):
            raise BalagError('Native-v2 model/source/build/origin differs from its registered actual artifact.')
        registered = previous.registry_record(row['model'])
        for key in ('system', 'architecture', 'byteorder', 'scsynth_binary_sha256'):
            if value['host'][key] != registered[key]:
                raise BalagError('Native-v2 ABI/platform differs from a registered build.')
        for name, expected in row['kernel_sources_sha256'].items():
            if hashlib.sha256(read_regular(folder/name, 256*1024)).hexdigest() != expected:
                raise BalagError('Installed native-v2 model sources differ from the registry.')
        artifact = row['artifact']
        if artifact['file'] in artifacts and artifacts[artifact['file']] != artifact:
            raise BalagError('Native-v2 artifact basename collision.')
        artifacts[artifact['file']] = artifact
    return artifacts


def read(directory, *, expected_id=None):
    if expected_id is not None and (not isinstance(expected_id, str) or not re.fullmatch('[a-f0-9]{64}', expected_id)):
        raise BalagError('Native identity must be an external64character SHA256.')
    root = _directory(directory)
    value = read_json(root/previous.MANIFEST, previous.MAX_METADATA)
    if value.get('contract') == previous.CONTRACT:
        old, binary, registered = previous._verified(root, expected_id)
        keys = ('model', 'artifact', 'kernel_sources_sha256', 'build', 'origin')
        return Bundle(old, ({key: copy.deepcopy(old[key]) for key in keys},), {registered['file']: binary})
    artifacts = _manifest(value)
    if expected_id is not None and value['id'] != expected_id:
        raise BalagError('Native-v2 bundle differs from its external identity.')
    if set(os.listdir(root)) != {previous.MANIFEST, *artifacts}:
        raise BalagError('Native-v2 directory has missing or unexpected files.')
    binaries = {}
    for name, artifact in artifacts.items():
        raw = read_regular(root/name, previous.MAX_BINARY)
        if len(raw) != artifact['bytes'] or hashlib.sha256(raw).hexdigest() != artifact['sha256']:
            raise BalagError('Native-v2 binary bytes differ; no fallback or rebuild.')
        machine = {'x86_64': 62, 'aarch64': 183}[value['host']['architecture']]
        if raw[:7] != b'\x7fELF\x02\x01\x01' or struct.unpack_from('<HH', raw, 16) != (3, machine):
            raise BalagError('Native-v2 ELF architecture differs from its host declaration.')
        binaries[name] = raw
    return Bundle(value, tuple(copy.deepcopy(value['models'])), binaries)


def _publish(manifest, binaries, output):
    artifacts = _manifest(manifest)
    if not isinstance(binaries, dict) or set(binaries) != set(artifacts):
        raise BalagError('Native-v2 publication requires exactly its registered artifacts.')
    for name, raw in binaries.items():
        if (not isinstance(raw, bytes) or len(raw) != artifacts[name]['bytes']
                or hashlib.sha256(raw).hexdigest() != artifacts[name]['sha256']):
            raise BalagError('Native-v2 publication refuses corrupt/unregistered artifact bytes.')
    output = Path(output).absolute()
    parent = _directory(output.parent)
    if os.path.lexists(output):
        raise BalagError('Native output exists; preserve it and choose a new directory.')
    with tempfile.TemporaryDirectory(prefix='.native-model-set-', dir=parent) as temporary:
        stage = Path(temporary)
        (stage/previous.MANIFEST).write_text(json.dumps(manifest, sort_keys=True, separators=(',', ':'))+'\n')
        for name, raw in binaries.items():
            (stage/name).write_bytes(raw)
            (stage/name).chmod(stat.S_IRUSR)
        read(stage, expected_id=manifest['id'])
        _publish_new(stage, output)
    return manifest


def seal(models, host):
    """Pure declarations; only create_registered observes a live worker host."""
    if (not isinstance(models, (list, tuple)) or not 1 <= len(models) <= MAX_MODELS
            or any(not isinstance(name, str) for name in models) or len(set(models)) != len(models)):
        raise BalagError('Native-v2 needs1..8unique registered model names.')
    core = {'contract': CONTRACT, 'host': copy.deepcopy(host),
        'models': [kernel_record(name) for name in sorted(models)]}
    value = {**core, 'id': digest(core)}
    _manifest(value)
    return value


def compose(directories, output, *, expected_ids=None, max_bytes=12000):
    if not isinstance(directories, (list, tuple)) or not 1 <= len(directories) <= MAX_MODELS:
        raise BalagError('Compose requires1..8explicit native input bundles.')
    if expected_ids is not None and (not isinstance(expected_ids, (list, tuple)) or len(expected_ids) != len(directories)):
        raise BalagError('External native IDs must match the input bundle count.')
    host, kernels, binaries = None, {}, {}
    for i, directory in enumerate(directories):
        bundle = read(directory, expected_id=None if expected_ids is None else expected_ids[i])
        if host is not None and host != bundle.host:
            raise BalagError('Composed native bundles must declare exactly equal hosts; no live compatibility is implied.')
        host = bundle.host
        for row in bundle.kernels:
            if row['model'] in kernels:
                raise BalagError('Composed native model appears more than once.')
            kernels[row['model']] = row
        for name, raw in bundle.binaries.items():
            if name in binaries and binaries[name] != raw:
                raise BalagError('Composed native artifact basename collision.')
            binaries[name] = raw
    manifest = seal(list(kernels), host)
    result = _inspection(Bundle(manifest, tuple(manifest['models']), binaries), True, max_bytes)
    _publish(manifest, binaries, output)
    return result


def inspect(directory, *, expected_id=None, max_bytes=12000):
    bundle = read(directory, expected_id=expected_id)
    if bundle.manifest['contract'] == previous.CONTRACT:
        return previous.inspect(directory, expected_id=expected_id, max_bytes=max_bytes)
    return _inspection(bundle, expected_id is not None, max_bytes)


def select(directory, models, output, *, expected_id=None, max_bytes=12000):
    """Select an exact registered subset, preserving bytes and declared host.

    Like compose, the new output uses v2; inputs (including v1) stay unchanged.
    This does not load code or establish compatibility with the current host.
    """
    root = _directory(directory)
    output = Path(os.path.abspath(output))
    if output == root or output.is_relative_to(root):
        raise BalagError('Native selection needs a new output outside its input bundle.')
    if (not isinstance(models, (list, tuple)) or not 1 <= len(models) <= MAX_MODELS
            or any(not isinstance(name, str) for name in models)
            or len(set(models)) != len(models)):
        raise BalagError('Select 1..8 unique native model names.')
    bundle = read(root, expected_id=expected_id)
    if not set(models) <= set(bundle.models):
        raise BalagError('Selected native models are absent from the verified input bundle.')
    manifest = seal(models, bundle.host)
    artifacts = _manifest(manifest)
    binaries = {name: bundle.binaries[name] for name in artifacts}
    value = Bundle(manifest, tuple(manifest['models']), binaries)
    report = {'contract': 'native-circuit-selection-v1', 'input_id': bundle.id,
              'external_input_id_bound': expected_id is not None,
              'selection': sorted(models), 'output': str(output),
              'bundle': _inspection(value, False, max_bytes),
              'scope': 'Exact registered subset and unchanged artifact bytes/declared host; '
                       'no compilation, native load or live host verification.'}
    if len(json.dumps(report, ensure_ascii=False, separators=(',', ':')).encode()) + 1 > max_bytes:
        raise BalagError('Native subset inspection exceeds max-bytes; request more bytes.')
    _publish(manifest, binaries, output)
    return report


def _inspection(bundle, external_id_bound, max_bytes):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= previous.MAX_METADATA:
        raise BalagError('Native inspection max-bytes must be1024..65536.')
    result = {'contract': 'native-circuit-inspection-v2', 'id': bundle.id, 'host': bundle.host,
        'models': [{'model': row['model'], 'artifact': row['artifact'], 'model_identity': digest(row),
            'source_set_identity': digest(row['kernel_sources_sha256']), 'build_identity': digest(row['build']),
            'origin': row['origin'], 'qualification': previous.registry_record(row['model'])['qualification']}
            for row in bundle.kernels],
        'external_id_bound': external_id_bound, 'host_compatibility': 'not_checked',
        'native_execution': 'not_performed', 'license': 'GPL-3.0-or-later',
        'scope': 'Staged registered v2model-set bytes/provenance only. No live host, native load or public source18 acceptance.'}
    if len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode())+1 > max_bytes:
        raise BalagError('Native-v2 inspection exceeds max-bytes; request a larger budget.')
    return result


def create_registered(model, artifact, output):
    previous._worker()
    host = previous.observed_host()
    value = seal([model], host)
    registered = previous.registry_record(model)
    raw = read_regular(artifact, previous.MAX_BINARY)
    if len(raw) != registered['bytes'] or hashlib.sha256(raw).hexdigest() != registered['sha256']:
        raise BalagError('Native-v2 input is not the registered actual binary.')
    return _publish(value, {registered['file']: raw}, output)


def activate(directory, output, *, expected_id):
    previous._worker()
    if expected_id is None:
        raise BalagError('Native-v2 activation requires an external manifest identity.')
    bundle = read(directory, expected_id=expected_id)
    if bundle.manifest['contract'] != CONTRACT:
        raise BalagError('Native-v2 activation requires an explicit v2model set.')
    if previous.observed_host() != bundle.host:
        raise BalagError('Native host/ABI differs from retained runtime; use its matching worker, not a rebuild.')
    _publish(bundle.manifest, bundle.binaries, output)
    return {'contract': 'native-circuit-runtime-v2', 'manifest_id': bundle.id,
        'models': {row['model']: digest(row) for row in bundle.kernels}, 'host': copy.deepcopy(bundle.host),
        'artifacts': {name: {'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
            for name, raw in sorted(bundle.binaries.items())},
        'binding_implementation': {name: hashlib.sha256(read_regular(Path(__file__).with_name(name), previous.MAX_METADATA)).hexdigest()
            for name in ('circuit_native.py', 'circuit_native2.py', 'native_registry.json')}}
