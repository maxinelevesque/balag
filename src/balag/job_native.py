"""Immutable native job inputs, retained before rendering and in partial capsules.

These functions authenticate registered bytes only. They never compile, load a
library, inspect the live host or execute audio on the controller.
"""
import hashlib
import os
import re

from . import circuit_native as native
from . import circuit_native2 as model_set
from .authoring import _directory
from .bounded_io import read_regular
from .errors import BalagError

CONTRACT = 'audition-native-input-v1'
CONTRACT_V2 = 'audition-native-input-v2'
FILES = (native.MANIFEST, 'BalagOTACircuits.so')


def models(project):
    result = {row['model'] for patch in project.instruments.values()
        for row in patch.get('wave_processors', []) if row['kind'] in ('circuit_svf', 'circuit_ladder')}
    from .circuit19 import models as voice_models
    extra = set().union(*(voice_models(patch) for patch in project.instruments.values()))
    if extra and project.config['schema_version'] < 19:
        raise BalagError('Oscillator/VCA/RC native inputs require explicit source19.')
    result.update(extra)
    if any('mechanical' in patch for patch in project.instruments.values()):
        if project.config['schema_version'] < 22:
            raise BalagError('Physical native instruments require explicit source22.')
        result.update(patch['mechanical']['model'] for patch in project.instruments.values() if 'mechanical' in patch)
    if result and project.config['schema_version'] < 17:
        raise BalagError('Native circuit job inputs require explicit source17.')
    if 'transistor_ladder_v1' in result and project.config['schema_version'] < 18:
        raise BalagError('Ladder native inputs require explicit source18.')
    return sorted(result)


def allowed(name):
    from .bounded_io import read_json
    from pathlib import Path
    registry = read_json(Path(native.__file__).with_name('native_registry.json'), native.MAX_METADATA)
    return name in {'native/'+native.MANIFEST, *('native/'+r['file'] for r in registry['artifacts'])}


def _inventory(root, files=FILES):
    return {name: hashlib.sha256(read_regular(root / name,
        native.MAX_METADATA if name == native.MANIFEST else native.MAX_BINARY)).hexdigest() for name in files}


def snapshot(project, destination, bundle):
    required = models(project)
    if not required:
        if bundle is not None:
            raise BalagError('A native bundle was supplied to a source with no circuit processor.')
        return None
    if bundle is None:
        raise BalagError('Circuit job creation requires an explicit --native-bundle; no fallback or rebuild.')
    resolved = model_set.read(bundle)
    if required != list(resolved.models):
        raise BalagError('Native bundle models must exactly match the required circuit models; unused models are refused.')
    if resolved.manifest['contract'] == model_set.CONTRACT:
        if project.config['schema_version'] < 18:
            raise BalagError('Native model-set v2 execution requires explicit source18.')
        target = destination/'native'
        model_set._publish(resolved.manifest, resolved.binaries, target)
        return {'contract': CONTRACT_V2, 'manifest_id': resolved.id, 'models': required,
            'files_sha256': _inventory(target, (native.MANIFEST, *resolved.binaries))}
    value, binary, _ = native._verified(bundle)
    target = destination / 'native'
    native._publish(value, binary, target)
    return {'contract': CONTRACT, 'manifest_id': value['id'], 'models': required,
        'files_sha256': _inventory(target)}


def verify(root, project, dependency):
    required = models(project)
    folder = root / 'native'
    if not required:
        if dependency is not None or os.path.lexists(folder):
            raise BalagError('Unexpected native dependency on a source with no circuit processor.')
        return
    if (not isinstance(dependency, dict) or set(dependency) != {'contract', 'manifest_id', 'models', 'files_sha256'}
            or dependency['contract'] not in (CONTRACT, CONTRACT_V2) or dependency['models'] != required
            or not isinstance(dependency['manifest_id'], str)
            or re.fullmatch('[a-f0-9]{64}', dependency['manifest_id']) is None):
        raise BalagError('Missing or invalid native job dependency contract.')
    _directory(folder)
    if dependency['contract'] == CONTRACT_V2:
        if project.config['schema_version'] < 18:
            raise BalagError('Native model-set v2 execution requires explicit source18.')
        bundle = model_set.read(folder, expected_id=dependency['manifest_id'])
        if (bundle.manifest['contract'] != model_set.CONTRACT or required != list(bundle.models)
                or dependency['files_sha256'] != _inventory(folder, (native.MANIFEST, *bundle.binaries))):
            raise BalagError('Native model-set bytes/models differ from the immutable job inventory.')
        return
    if set(os.listdir(folder)) != set(FILES):
        raise BalagError('Native input directory has missing or unexpected files.')
    value, _, _ = native._verified(folder, dependency['manifest_id'])
    if required != [value['model']] or dependency['files_sha256'] != _inventory(folder):
        raise BalagError('Native input bytes differ from the immutable job inventory.')
