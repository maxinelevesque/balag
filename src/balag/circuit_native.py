"""Authenticated owned native bytes and portable manifests; never compile/load here.

Pure inspection checks bytes/provenance, not host compatibility. Worker activation
also checks the actual host and makes a private copy before scsynth can load it.
The registry pins actual raw-tested binaries; source17 remains staged/disabled.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import struct
import subprocess
import sys
import tempfile

from .authoring import _directory, _publish_new
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest

CONTRACT = 'native-circuit-bundle-v1'
MANIFEST = 'circuit-native.json'
MAX_METADATA = 64 * 1024
MAX_BINARY = 4 * 1024 * 1024
LIBRARIES = ('libc.so.6', 'libm.so.6', 'libgcc_s.so.1', 'libstdc++.so.6')
SOURCES = ('OTASVF.hpp', 'OTASVF.cpp', 'COPYING')


def schema():
    from .schemas import DRAFT, _object, _number
    sha = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
    text = {'type': 'string', 'minLength': 1, 'maxLength': 256}
    hashes = {'type': 'object', 'minProperties': 1, 'maxProperties': 256,
        'propertyNames': text, 'additionalProperties': sha}
    host = _object({'system': {'const': 'Linux'}, 'architecture': {'enum': ['x86_64', 'aarch64']},
        'byteorder': {'const': 'little'}, 'scsynth_binary_sha256': sha,
        'libraries_sha256': _object({name: sha for name in LIBRARIES}, LIBRARIES),
        'stock_plugins_sha256': hashes},
        ('system', 'architecture', 'byteorder', 'scsynth_binary_sha256', 'libraries_sha256', 'stock_plugins_sha256'))
    result = _object({'contract': {'const': CONTRACT}, 'id': sha, 'model': {'const': 'ota_svf_v1'},
        'artifact': _object({'file': {'const': 'BalagOTACircuits.so'}, 'sha256': sha,
            'bytes': _number(64, MAX_BINARY, integer=True)}, ('file', 'sha256', 'bytes')),
        'kernel_sources_sha256': _object({name: sha for name in SOURCES}, SOURCES),
        'host': host,
        'build': _object({'compiler': text, 'flags': {'type': 'array', 'minItems': 1, 'maxItems': 32, 'items': text},
            'headers_sha256': hashes, 'packages': {'type': 'array', 'minItems': 1, 'maxItems': 8, 'items': text}},
            ('compiler', 'flags', 'headers_sha256', 'packages')),
        'origin': _object({'source_commit': {'type': 'string', 'pattern': '^[a-f0-9]{40}$'},
            'raw_pack_sha256': sha}, ('source_commit', 'raw_pack_sha256'))},
        ('contract', 'id', 'model', 'artifact', 'kernel_sources_sha256', 'host', 'build', 'origin'))
    result.update({'$schema': DRAFT, '$id': 'urn:balag:schema:native-circuit-bundle:1',
        '$comment': 'Native provenance manifest, not musical source. Binaries must match the pinned registry.'})
    return result


def kernel_directory(model=None):
    # Source checkouts and wheels carry identical corresponding native sources.
    group = 'mechanics' if model in ('tine_bank_v1','modal_bank_v1') else 'circuits'
    repository = Path(__file__).resolve().parents[2] / ('native/'+group)
    return _directory(repository if repository.is_dir() else Path(__file__).parent / ('native/'+group))


def registry_record(model='ota_svf_v1'):
    value = read_json(Path(__file__).with_name('native_registry.json'), MAX_METADATA)
    if value.get('contract') != 'native-circuit-registry-v1':
        raise BalagError('Unknown native circuit registry.')
    records = [r for r in value['artifacts'] if r['model'] == model]
    if len(records) != 1:
        raise BalagError('Native circuit model has no unique registered binary.')
    return copy.deepcopy(records[0])


def _manifest(value):
    from jsonschema import Draft202012Validator
    try:
        raw = json.dumps(value, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise BalagError('Native manifest must contain finite bounded JSON values.') from None
    if len(raw) > MAX_METADATA:
        raise BalagError('Native manifest exceeds its size bound.')
    error = next(Draft202012Validator(schema()).iter_errors(value), None)
    if error:
        raise BalagError('Native manifest: ' + error.message[:400])
    if value['id'] != digest({k: v for k, v in value.items() if k != 'id'}):
        raise BalagError('Native manifest identity differs from its content.')
    registered = registry_record(value['model'])
    if value['artifact'] != {k: registered[k] for k in ('file', 'sha256', 'bytes')}:
        raise BalagError('Native binary differs from the registered source-bound artifact; no fallback or rebuild.')
    if value['origin'] != registered['origin']:
        raise BalagError('Native origin differs from the registered actual evidence.')
    if value['kernel_sources_sha256'] != registered['kernel_sources_sha256']:
        raise BalagError('Native kernel source declarations differ from the registry.')
    if digest(value['build']) != registered['build_identity']:
        raise BalagError('Native build metadata differs from the registered actual compile record.')
    folder = kernel_directory()
    for name, expected in registered['kernel_sources_sha256'].items():
        if hashlib.sha256(read_regular(folder / name, 256 * 1024)).hexdigest() != expected:
            raise BalagError('Installed native kernel sources differ; use the matching package/runtime.')
    for key in ('system', 'architecture', 'byteorder', 'scsynth_binary_sha256'):
        if value['host'][key] != registered[key]:
            raise BalagError('Native ABI/platform declaration differs from the registered build.')
    return registered


def _verified(directory, expected_id=None):
    root = _directory(directory)
    value = read_json(root / MANIFEST, MAX_METADATA)
    registered = _manifest(value)
    if expected_id is not None and value['id'] != expected_id:
        raise BalagError('Native manifest differs from its external identity.')
    binary = read_regular(root / value['artifact']['file'], MAX_BINARY)
    if len(binary) != registered['bytes'] or hashlib.sha256(binary).hexdigest() != registered['sha256']:
        raise BalagError('Native artifact bytes are missing/corrupt; no fallback or rebuild.')
    machine = {'x86_64': 62, 'aarch64': 183}[registered['architecture']]
    if (len(binary) < 64 or binary[:7] != b'\x7fELF\x02\x01\x01'
            or struct.unpack_from('<H', binary, 16)[0] != 3
            or struct.unpack_from('<H', binary, 18)[0] != machine):
        raise BalagError('Native ELF class/endianness/architecture differs from its manifest.')
    return value, binary, registered


def inspect(directory, *, expected_id=None, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_METADATA:
        raise BalagError('Native inspection max-bytes must be1024..65536.')
    value, _, registered = _verified(directory, expected_id)
    result = {'contract': 'native-circuit-inspection-v1', 'id': value['id'], 'model': value['model'],
        'artifact': value['artifact'], 'host': value['host'],
        'build_identity': digest(value['build']), 'kernel_sources_sha256': value['kernel_sources_sha256'],
        'origin': value['origin'], 'qualification': registered['qualification'],
        'license': 'GPL-3.0-or-later',
        'external_id_bound': expected_id is not None, 'host_compatibility': 'not_checked',
        'native_execution': 'not_performed',
        'scope': 'Registered source/manifest/native byte verification only. Worker host compatibility and actual rendering are separate gates.'}
    if len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()) + 1 > max_bytes:
        raise BalagError('Native inspection exceeds max-bytes; request a larger budget.')
    return result


def _worker():
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise BalagError('Native circuit binding/activation is worker-only; no native execution started.')


def observed_host():
    """Hash trusted installed host inputs, not ldd/dlopen of submitted native code."""
    _worker()
    if platform.system() != 'Linux' or sys.byteorder != 'little':
        raise BalagError('Native circuit runtime currently requires a little-endian Linux worker.')
    if any(os.environ.get(k) for k in ('LD_PRELOAD', 'LD_LIBRARY_PATH', 'LD_AUDIT', 'SC_PLUGIN_PATH')):
        raise BalagError('Native circuit runtime refuses dynamic-loader environment overrides.')
    from .runtime import executable
    scsynth = executable('scsynth')
    process = subprocess.run([executable('ldd'), scsynth], capture_output=True, text=True, timeout=10)
    if process.returncode:
        raise BalagError('Cannot identify the installed scsynth math/C++ ABI libraries.')
    libraries = {}
    for line in process.stdout.splitlines():
        match = re.match(r'\s*(\S+) => (/\S+) \(', line)
        if match and match[1] in LIBRARIES:
            path = Path(match[2]).resolve(strict=True)
            with path.open('rb') as stream:
                libraries[match[1]] = hashlib.file_digest(stream, 'sha256').hexdigest()
    if set(libraries) != set(LIBRARIES):
        raise BalagError('Missing a required installed native ABI library binding.')
    listing = subprocess.run([executable('dpkg-query'), '-L', 'supercollider-server'],
        capture_output=True, text=True, timeout=10)
    if listing.returncode:
        raise BalagError('Cannot identify the installed stock scsynth plugin files.')
    plugins = {}
    for name in listing.stdout.splitlines():
        path = Path(name)
        if path.suffix == '.so' and path.parent.name == 'plugins':
            if path.name in plugins:
                raise BalagError('Ambiguous stock plugin basename.')
            with path.resolve(strict=True).open('rb') as stream:
                plugins[path.name] = hashlib.file_digest(stream, 'sha256').hexdigest()
    if not plugins or len(plugins) > 256:
        raise BalagError('Stock plugin inventory is empty or exceeds its bound.')
    with Path(scsynth).open('rb') as stream:
        sc_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'system': 'Linux', 'architecture': platform.machine(), 'byteorder': sys.byteorder,
        'scsynth_binary_sha256': sc_hash, 'libraries_sha256': libraries, 'stock_plugins_sha256': plugins}


def seal_build(build, binary, host):
    """Pure metadata construction; registry still authenticates the actual binary.

    Does not claim the supplied host is live. create_from_build observes it itself.
    """
    registered = registry_record()
    if (build.get('contract') != 'ota-svf-native-lab-build-v1'
            or build.get('license') != 'GPL-3.0-or-later'
            or not build.get('native_invariant_tests_pass')):
        raise BalagError('Expected the owned native build record, not an arbitrary library.')
    if hashlib.sha256(binary).hexdigest() != registered['sha256'] or len(binary) != registered['bytes']:
        raise BalagError('Unregistered native binary; run and qualify its actual build first.')
    core = {'contract': CONTRACT, 'model': registered['model'],
        'artifact': {k: registered[k] for k in ('file', 'sha256', 'bytes')},
        'kernel_sources_sha256': {name: build['source_files_sha256'][name] for name in SOURCES},
        'host': copy.deepcopy(host), 'build': {name: copy.deepcopy(build[name]) for name in
            ('compiler', 'flags', 'headers_sha256', 'packages')}, 'origin': registered['origin']}
    value = {**core, 'id': digest(core)}
    _manifest(value)
    return value


def _publish(value, binary, output):
    output = Path(output).absolute()
    parent = _directory(output.parent)
    if os.path.lexists(output):
        raise BalagError('Native output exists; preserve it and choose a new directory.')
    with tempfile.TemporaryDirectory(prefix='.native-stage-', dir=parent) as temporary:
        stage = Path(temporary)
        (stage / MANIFEST).write_text(json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n')
        (stage / value['artifact']['file']).write_bytes(binary)
        os.chmod(stage / value['artifact']['file'], stat.S_IRUSR)
        _verified(stage, value['id'])
        _publish_new(stage, output)
    return value


def create_from_build(build, artifact, output):
    _worker()
    host = observed_host()
    binary = read_regular(artifact, MAX_BINARY)
    value = seal_build(build, binary, host)
    return _publish(value, binary, output)


def create_registered(artifact, output):
    """Use recorded build provenance, not a local recompile or invented report."""
    _worker()
    return create_from_build(registry_record()['build_record'], artifact, output)


def activate(directory, output, *, expected_id):
    """Verify actual host and copy approved bytes to a fresh private NRT folder.

    No compiler, dlopen, scsynth process or untrusted input path is executed here.
    The renderer may subsequently pass only this private directory to scsynth.
    """
    _worker()
    if not isinstance(expected_id, str) or re.fullmatch('[a-f0-9]{64}', expected_id) is None:
        raise BalagError('Native activation requires an external manifest identity.')
    value, binary, _ = _verified(directory, expected_id)
    if observed_host() != value['host']:
        raise BalagError('Native host/ABI differs from retained runtime; use its matching worker, not a rebuild.')
    _publish(value, binary, output)
    return {'contract': 'native-circuit-runtime-v1', 'manifest_id': value['id'],
        'model': value['model'], 'artifact': value['artifact'], 'host': value['host'],
        'kernel_sources_sha256': value['kernel_sources_sha256'], 'build_identity': digest(value['build']),
        'binding_implementation': {name: hashlib.sha256(read_regular(Path(__file__).with_name(name), MAX_METADATA)).hexdigest()
            for name in ('circuit_native.py', 'circuit17.py', 'native_registry.json')}}
