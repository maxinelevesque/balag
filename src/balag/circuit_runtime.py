"""Scoped worker-native dependencies; controller inspection never activates them."""
from contextlib import contextmanager
from contextvars import ContextVar
import copy
from functools import wraps
from pathlib import Path
import subprocess
import tempfile

from . import circuit_native as native
from . import circuit_native2 as model_set
from .errors import BalagError

_ACTIVE = ContextVar('balag_circuit_native', default=None)


def identity():
    value = _ACTIVE.get()
    return copy.deepcopy(value['identity']) if value is not None else None


def require(model='ota_svf_v1'):
    value = _ACTIVE.get()
    if value is None or model not in _models(value['identity']):
        raise BalagError('Circuit rendering requires an activated matching native bundle; no stock-filter fallback.')
    return value


def _models(resolved):
    return sorted(resolved['models']) if resolved['contract'] == 'native-circuit-runtime-v2' else [resolved['model']]


def plugin_path():
    value = _ACTIVE.get()
    if value is None:
        raise BalagError('Circuit rendering requires an activated matching native bundle; no stock-filter fallback.')
    return ':'.join([*value['stock_directories'], str(value['private'])])


@contextmanager
def binding(directory, *, expected_id=None, parent=None):
    native._worker()
    if _ACTIVE.get() is not None:
        raise BalagError('A native dependency is already active; nested replacement is refused.')
    bundle = model_set.read(directory, expected_id=expected_id)
    with tempfile.TemporaryDirectory(prefix='.circuit-runtime-', dir=parent) as temporary:
        private = Path(temporary) / 'plugins'
        activate = model_set.activate if bundle.manifest['contract'] == model_set.CONTRACT else native.activate
        resolved = activate(directory, private, expected_id=bundle.id)
        from .runtime import executable
        listing = subprocess.run([executable('dpkg-query'), '-L', 'supercollider-server'],
            capture_output=True, text=True, timeout=10, check=True)
        expected = resolved['host']['stock_plugins_sha256']
        paths = [Path(line) for line in listing.stdout.splitlines()
            if Path(line).suffix == '.so' and Path(line).parent.name == 'plugins']
        if len(paths) != len(expected) or {p.name for p in paths} != set(expected):
            raise BalagError('Native stock plugin paths differ from the authenticated host inventory.')
        directories = sorted({str(p.parent.resolve(strict=True)) for p in paths})
        if any(':' in path for path in directories) or ':' in str(private):
            raise BalagError('Native plugin directories may not contain path-list separators.')
        token = _ACTIVE.set({'identity': resolved, 'private': private, 'stock_directories': directories})
        try:
            yield resolved
        finally:
            _ACTIVE.reset(token)


@contextmanager
def job_binding(root, request):
    dependency = request.get('native_dependency')
    if dependency is None:
        if _ACTIVE.get() is not None:
            raise BalagError('A legacy job cannot inherit an ambient native dependency.')
        yield None
    else:
        with binding(root / 'native', expected_id=dependency['manifest_id'], parent=root) as value:
            yield value


def render_binding(function):
    @wraps(function)
    def wrapped(project, *args, native_bundle=None, native_id=None, **kwargs):
        from .job_native import models
        required = models(project)
        if native_bundle is not None:
            if not required:
                raise BalagError('Native render input is unused by this project.')
            bundle = model_set.read(native_bundle, expected_id=native_id)
            if required != list(bundle.models):
                raise BalagError('Native render models must exactly match the project; unused models are refused.')
            if bundle.manifest['contract'] == model_set.CONTRACT and project.config['schema_version'] < 18:
                raise BalagError('Native model-set v2 execution requires explicit source18.')
            with binding(native_bundle, expected_id=native_id):
                return wrapped(project, *args, **kwargs)
        if native_id is not None:
            raise BalagError('A native manifest ID requires its explicit bundle directory.')
        for model in required:
            require(model)
        if required:
            resolved = identity()
            if required != _models(resolved):
                raise BalagError('Active native models must exactly match the project.')
            if resolved['contract'] == 'native-circuit-runtime-v2' and project.config['schema_version'] < 18:
                raise BalagError('Native model-set v2 execution requires explicit source18.')
        return function(project, *args, **kwargs)
    return wrapped
