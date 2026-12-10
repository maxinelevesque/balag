"""Shared VM limits. Keep numeric stacks and subprocesses single threaded."""
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from .errors import BalagError

_audio_thread_lock = threading.RLock()
_audio_state = threading.local()


@contextmanager
def audio_job():
    """One heavy job across balag processes/worktrees; nested calls are reentrant."""
    import fcntl
    if not _audio_thread_lock.acquire(blocking=False):
        raise BalagError('Another balag audio job is running in this process; retry when it finishes.')
    try:
        if getattr(_audio_state, 'depth', 0):
            _audio_state.depth += 1
            try:
                yield
            finally:
                _audio_state.depth -= 1
            return
        directory = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'balag'
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / 'audio-job.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BalagError('Another balag audio job is running; retry when it finishes.') from exc
            _audio_state.depth = 1
            try:
                yield
            finally:
                _audio_state.depth = 0
                fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        _audio_thread_lock.release()


def serial_audio_job(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        with audio_job():
            # Each heavy entrypoint checks memory immediately before numerical
            # imports/processes; cheap argument validation may happen first.
            return function(*args, **kwargs)
    return guarded


def limit_threads():
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[name] = "1"
    os.environ.setdefault("MPLBACKEND", "Agg")


def require_memory(minimum_mb=1500):
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        available = next(int(s.split()[1]) // 1024 for s in meminfo.read_text().splitlines()
                         if s.startswith("MemAvailable:"))
        if available < minimum_mb:
            raise BalagError(f"Only {available} MiB RAM available; need {minimum_mb} MiB. "
                             "Wait for memory or run this audio job on a larger machine/CI.")


def executable(name):
    path = shutil.which(name)
    if not path:
        raise BalagError(f"{name} is missing. Run scripts/bootstrap.sh (Debian) or install it on PATH.")
    return path


@serial_audio_job
def run_audio(command, timeout=300):
    require_memory()
    limit_threads()
    nice = ["nice", "-n", "10"] if shutil.which("nice") else []
    try:
        result = subprocess.run(nice + [str(x) for x in command], capture_output=True,
                                timeout=timeout, text=True)
    except subprocess.TimeoutExpired as e:
        raise BalagError("Audio job timed out; reduce the bar range.") from e
    if result.returncode:
        # Commands can contain signed URLs; don't print them or environment values.
        raise BalagError(f"{Path(str(command[0])).name} failed (exit {result.returncode}). "
                         + result.stderr[-1600:])
    return result
