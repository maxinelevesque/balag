"""Safe updates to the existing shared ledger; no authorization or reset here."""
import fcntl
import json
import math
import os
import stat
import tempfile

from .bounded_io import read_json
from .errors import BalagError
from .listeners import ledger_path

MAX_LEDGER_BYTES = 16 * 1024 * 1024


def validate(state):
    values = [state.get('limit_usd'), state.get('accounted_upper_usd')]
    calls = state.get('calls')
    if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
        raise BalagError('Invalid shared ledger; preserve it for inspection.')
    values += [c.get('accounted_upper_usd') for c in calls]
    try:
        invalid = any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values)
    except OverflowError:
        invalid = True
    if invalid:
        raise BalagError('Invalid shared ledger amounts; no request made.')
    if abs(sum(values[2:]) - state['accounted_upper_usd']) > 1e-8:
        raise BalagError('Shared ledger totals disagree; no request made.')
    return state


def read_state():
    path = ledger_path()
    if not path.exists() and not path.is_symlink():
        return {'limit_usd': 0, 'accounted_upper_usd': 0, 'calls': []}
    return validate(read_json(path, MAX_LEDGER_BYTES))


def update(callback):
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = None
    temporary = None
    try:
        descriptor = os.open(path.with_suffix('.lock'),
                             os.O_CREAT | os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise BalagError('Shared budget lock must be your regular file.')
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BalagError('Another budget update is active; no request made. Retry planning later.') from None
        state = read_state()
        result = callback(state)
        validate(state)
        raw = (json.dumps(state, indent=2, allow_nan=False) + '\n').encode()
        if len(raw) > MAX_LEDGER_BYTES:
            raise BalagError('Shared ledger exceeds its bounded size; preserve it for inspection.')
        fd, name = tempfile.mkstemp(prefix='.budget-', dir=path.parent)
        temporary = name
        with os.fdopen(fd, 'wb') as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        temporary = None
        return result
    except OSError:
        raise BalagError('Cannot safely update the shared ledger; any existing reservation remains charged.') from None
    finally:
        if temporary is not None:
            os.unlink(temporary)
        if descriptor is not None:
            os.close(descriptor)
