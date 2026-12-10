"""Opt-in, path-free render events; callbacks may privately checkpoint cache paths."""
import contextvars
import math
import re
import time
from contextlib import contextmanager

from .errors import BalagError

_observer = contextvars.ContextVar('balag_render_observer', default=None)


def validate_event(event):
    required = {'schema_version', 'phase', 'state'}
    allowed = required | {'item', 'current', 'total', 'elapsed_seconds'}
    if (not isinstance(event, dict) or not required <= event.keys() <= allowed
            or type(event['schema_version']) is not int or event['schema_version'] != 1
            or not isinstance(event['phase'], str)
            or not re.fullmatch('[a-z][a-z0-9_-]{0,63}', event['phase'])
            or event['state'] not in ('started', 'complete', 'cache_hit')):
        raise BalagError('Invalid render progress event.')
    if 'item' in event and (not isinstance(event['item'], str)
                           or not re.fullmatch('[a-z0-9][a-z0-9_:-]{0,95}', event['item'])):
        raise BalagError('Render progress items must be path-free identifiers.')
    for key in ('current', 'total'):
        if key in event and (type(event[key]) is not int or event[key] < 0):
            raise BalagError('Render progress counts must be nonnegative integers.')
    if ('current' in event and 'total' in event and event['current'] > event['total']):
        raise BalagError('Render progress count exceeds total.')
    if 'elapsed_seconds' in event:
        value = event['elapsed_seconds']
        try:
            valid = (not isinstance(value, bool) and isinstance(value, (int, float))
                     and math.isfinite(value) and value >= 0)
        except OverflowError:
            valid = False
        if not valid:
            raise BalagError('Render progress elapsed time must be finite and nonnegative.')
    return dict(event)


@contextmanager
def observe(callback):
    token = _observer.set(callback)
    try:
        yield
    finally:
        _observer.reset(token)


def emit(phase, state, *, item=None, current=None, total=None, elapsed_seconds=None,
         cache_path=None):
    callback = _observer.get()
    if callback is None:
        return
    event = {'schema_version': 1, 'phase': phase, 'state': state}
    event.update({key: value for key, value in dict(item=item, current=current, total=total,
                  elapsed_seconds=elapsed_seconds).items() if value is not None})
    callback(validate_event(event), cache_path)


@contextmanager
def operation(phase, *, item=None, cache_path=None, cached=False, current=None, total=None):
    if _observer.get() is None:
        yield
        return
    started = time.monotonic()
    emit(phase, 'cache_hit' if cached else 'started', item=item, current=current, total=total,
         cache_path=cache_path if cached else None)
    yield
    if not cached:
        emit(phase, 'complete', item=item, current=current, total=total,
             elapsed_seconds=time.monotonic() - started, cache_path=cache_path)
