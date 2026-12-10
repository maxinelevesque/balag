"""Transaction-local reuse of successful pure geometry validation, never file I/O."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import json

from .errors import BalagError
from . import spatial_field_sequence as sequence

_checked = ContextVar("balag_field_checked_geometry", default=None)
MAX_ENTRIES = 64


@contextmanager
def scope():
    """Share content-addressed geometry decisions only within one synchronous operation."""
    if _checked.get() is not None:
        yield
        return
    token = _checked.set(set())
    try:
        yield
    finally:
        _checked.reset(token)


def transaction(function):
    @wraps(function)
    def call(*args, **kwargs):
        with scope():
            return function(*args, **kwargs)

    return call


def validate_plan(value):
    checked = _checked.get()
    if checked is None:
        return sequence.validate_plan(value)
    try:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError, OverflowError) as error:
        raise BalagError("Field validation requires bounded finite plan JSON.") from error
    if len(raw) > sequence.MAX_PLAN_BYTES:
        raise BalagError("Field validation plan exceeds4MiB.")
    # Inputs are reserialized on every call: mutable dicts never become trusted
    # by object identity. The cache stores no plans, bytes, paths or file results.
    key = (
        sequence.validate_plan,
        sequence.work_plan,
        sequence.stream.work_plan,
        hashlib.sha256(raw).digest(),
    )
    if key not in checked:
        sequence.validate_plan(value)
        if len(checked) >= MAX_ENTRIES:
            checked.clear()
        checked.add(key)
    return value


def semantic_id(value):
    from .project import digest

    validate_plan(value)
    return digest({k: value[k] for k in ("profile", "source", "work")})
