"""Audition worker image and bounded stage runner for production jobs."""
import json
import os
from pathlib import Path
import subprocess

import modal

image = (
    modal.Image.debian_slim(python_version="3.13")
    .apt_install("supercollider-server", "ffmpeg", "git", "curl", "ca-certificates")
    .run_commands(
        "curl -LsSf https://astral.sh/uv/0.13.8/install.sh -o /tmp/uv.sh",
        "UV_INSTALL_DIR=/usr/local/bin sh /tmp/uv.sh",
    )
    .env({
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "MPLBACKEND": "Agg",
        "UV_CONCURRENT_DOWNLOADS": "1",
        "UV_CONCURRENT_BUILDS": "1",
    })
    .add_local_python_source("scripts.synthesis_limits", "scripts.expanded_transport")
)

def _run_stage(command: list[str], root: Path, env: dict[str, str],
               stage: str, timeout: int) -> None:
    """Stream only validated progress; bound memory and terminate the whole job on failure."""
    import contextlib
    import math
    import re
    import selectors
    import signal
    import time

    phase_pattern = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
    item_pattern = re.compile(r'[a-z0-9][a-z0-9_:-]{0,95}\Z')
    if not isinstance(stage, str) or not phase_pattern.fullmatch(stage):
        raise ValueError('Expected a safe remote stage identifier')
    try:
        valid_timeout = (not isinstance(timeout, bool) and isinstance(timeout, (int, float))
                         and math.isfinite(timeout) and timeout > 0)
    except OverflowError:
        valid_timeout = False
    if not valid_timeout:
        raise ValueError('Remote stage timeout must be positive and finite')
    started = time.monotonic()
    deadline = started + timeout
    maximum_line = 4096
    last_error = None
    dependency_tail = bytearray()
    dependency_failed = False

    def emit(report):
        print('BALAG_PROGRESS=' + json.dumps(report, allow_nan=False, separators=(',', ':')), flush=True)

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError('Nonfinite JSON number')

    def consume(raw):
        nonlocal last_error, dependency_failed
        if not raw or len(raw) > maximum_line:
            return
        # uv's nested build/network cause uses indented Unicode tree lines,
        # not just an "error:" prefix. Retain a bounded tail for failure only;
        # URL/secret redaction below still applies to the complete diagnostic.
        if stage == 'dependency-sync':
            if raw.lstrip().startswith((b'error:', b'Caused by:', b'caused by:')):
                dependency_failed = True
            if dependency_failed:
                dependency_tail.extend(raw + b'\n')
                del dependency_tail[:-8192]
        prefix = b'BALAG_PROGRESS='
        progress = raw.startswith(prefix)
        if not progress and (stage not in ('music-preparation', 'job-work') or not raw.lstrip().startswith(b'{')):
            return
        try:
            report = json.loads((raw[len(prefix):] if progress else raw).decode('utf-8'),
                                object_pairs_hook=unique_object, parse_constant=invalid_constant)
        except (ValueError, UnicodeError, RecursionError):
            return
        if not isinstance(report, dict):
            return
        if not progress:
            if (stage == 'music-preparation' and report.get('ok') is False
                    and report.get('type') == 'BalagError' and isinstance(report.get('error'), str)):
                last_error = report['error'][:1200]
            if (stage == 'job-work' and report.get('ok') is False and report.get('type') == 'BalagError'
                    and report.get('error') in (
                        'Native host/ABI differs from retained runtime; use its matching worker, not a rebuild.',
                        'Raw render cache belongs to a different job or runtime.',
                        'Resolved worker runtime differs from retained audio; use its pinned worker or a new job.')):
                # Fixed non-personal diagnostic only. Do not forward arbitrary
                # source paths, provider output, or helper JSON to remote logs.
                last_error = report['error']
            return
        required = {'schema_version', 'phase', 'state'}
        allowed = required | {'item', 'current', 'total', 'elapsed_seconds'}
        if report.keys() - allowed or required - report.keys():
            return
        if type(report['schema_version']) is not int or report['schema_version'] != 1:
            return
        if not isinstance(report['phase'], str) or not phase_pattern.fullmatch(report['phase']):
            return
        if report['state'] not in ('started', 'complete', 'cache_hit'):
            return
        if 'item' in report and (not isinstance(report['item'], str)
                                 or not item_pattern.fullmatch(report['item'])):
            return
        for field in ('current', 'total'):
            if field in report and (type(report[field]) is not int or report[field] < 0):
                return
        if 'current' in report and 'total' in report and report['current'] > report['total']:
            return
        if 'elapsed_seconds' in report:
            elapsed = report['elapsed_seconds']
            try:
                if (isinstance(elapsed, bool) or not isinstance(elapsed, (int, float))
                        or not math.isfinite(elapsed) or elapsed < 0):
                    return
            except OverflowError:
                return
        emit(report)

    process = None
    selector = None

    def stop_group():
        if process is None:
            return
        # A successful leader can still leave descendants behind. Clean its group
        # in all cases, with a bounded grace period and no reader threads.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        else:
            grace = time.monotonic() + 0.25
            while time.monotonic() < grace:
                process.poll()
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.01)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        try:
            process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=0.25)

    emit({'schema_version': 1, 'phase': stage, 'state': 'started', 'elapsed_seconds': 0})
    try:
        process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   bufsize=0, start_new_session=True)
        os.set_blocking(process.stdout.fileno(), False)
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        pending = bytearray()
        dropping = False
        eof = False
        while not eof:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            for key, _ in selector.select(min(remaining, 0.1)):
                try:
                    chunk = os.read(key.fd, 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(process.stdout)
                    eof = True
                    if not dropping:
                        consume(bytes(pending))
                    break
                # Oversized lines are discarded through their newline. The read
                # buffer and pending JSON never grow with a helper's output volume.
                pieces = chunk.split(b'\n')
                for index, piece in enumerate(pieces):
                    complete = index < len(pieces) - 1
                    if not dropping:
                        if len(pending) + len(piece) <= maximum_line:
                            pending.extend(piece)
                            if complete:
                                consume(bytes(pending))
                        else:
                            dropping = True
                    if complete:
                        pending.clear()
                        dropping = False
        returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'Remote {stage} exceeded its time limit') from None
    except Exception:
        message = 'output reader failed' if process is not None else 'could not start'
        raise RuntimeError(f'Remote {stage} {message}') from None
    finally:
        try:
            if selector is not None:
                with contextlib.suppress(Exception):
                    selector.close()
            if process is not None and process.stdout is not None:
                with contextlib.suppress(Exception):
                    process.stdout.close()
        finally:
            stop_group()
    if returncode:
        if stage == 'dependency-sync' and dependency_tail:
            diagnostic = dependency_tail.decode('utf-8', errors='replace')
            diagnostic = re.sub(r'https?://\S+', '[url]', diagnostic)
            for name, value in env.items():
                if len(value) >= 8 and any(word in name.upper() for word in ('TOKEN', 'KEY', 'SECRET', 'PASSWORD')):
                    diagnostic = diagnostic.replace(value, '[redacted]')
            diagnostic = ''.join(c for c in diagnostic if c.isprintable() or c in '\n\t')
            print(json.dumps({'stage': stage, 'diagnostic_tail': diagnostic}), flush=True)
        if last_error is not None:
            print(json.dumps({'stage': stage, 'error': last_error}), flush=True)
        raise RuntimeError(f'Remote {stage} failed with exit {returncode}')
    emit({'schema_version': 1, 'phase': stage, 'state': 'complete',
          'elapsed_seconds': round(time.monotonic() - started, 3)})
