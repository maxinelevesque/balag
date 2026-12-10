"""Prepare a private musical audition pack on Modal, without listener API calls."""

import gzip
import hashlib
import io
import json
import os
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path

import modal

from scripts.expanded_transport import committed_source, extract_source
from scripts.synthesis_limits import archive_bytes

app = modal.App("balag-music-pack")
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

MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_MEMBERS = 4096
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_PACK_BYTES = 64 * 1024 * 1024
MAX_PACK_FILES = 512
MAX_ARCHIVE_BYTES = MAX_PACK_BYTES + 1024 * 1024
PACKS = {
    'integration': ('scripts/build_integration_audition.py', 'integration-audition'),
    'integration_revision': ('scripts/build_integration_audition.py', 'integration-revision-audition'),
    'music': ('scripts/build_music_pack.py', 'music-pack'),
    'corpus': ('scripts/build_music_corpus.py', 'music-corpus-pack'),
    'demo': ('scripts/build_score_demo.py', 'score-demo'),
    'creative': ('scripts/build_creative_demo.py', 'creative-demo'),
    'expression': ('scripts/build_expression_audition.py', 'expression-audition'),
    'operators': ('scripts/build_operator_audition.py', 'operator-audition'),
    'depth': ('scripts/build_production_audition.py', 'production-audition'),
    'grains': ('scripts/build_granular_audition.py', 'granular-audition'),
    'waveforms': ('scripts/build_waveform_audition.py', 'waveform-audition'),
    'resonance': ('scripts/build_resonance_audition.py', 'resonance-audition'),
}


def _extract_source(archive: bytes, root: Path, expected_commit=None) -> None:
    extract_source(archive, root, expected_commit=expected_commit)


# Explicit data dependencies; transitive helper code belongs to the shared runtime.
MUSIC_INPUTS = {
    'music': ('experiments/musical-context-source-v1',),
    'corpus': ('experiments/musical-corpus-source-v1',
               'experiments/musical-context-source-v1',
               'experiments/infrastructure/2026-11-16-audiometry-source-audit.json',
               'experiments/infrastructure/2026-11-16-music-pack.json'),
    'demo': ('examples/classical-electronic', 'experiments/classical-study-v1'),
    'creative': ('examples/raised-window-afterimage', 'experiments/classical-study-v1'),
    'expression': ('examples/expression-phrase-study', 'examples/expression-controls-study',
                   'examples/gold-the-distance'),
    'operators': ('examples/operator-palette-study', 'examples/operator-lead-study',
                  'examples/operator-filigree-study', 'examples/gold-the-distance',
                  'examples/gold-soft-entry'),
    'resonance': ('examples/resonant-palette-study', 'examples/resonant-rhythm-study',
                  'examples/resonant-filigree-study', 'examples/gold-soft-entry'),
    'waveforms': ('examples/waveform-palette-study', 'examples/waveform-lead-study',
                  'examples/waveform-filigree-study', 'examples/gold-the-distance',
                  'examples/gold-soft-entry'),
    'grains': ('examples/granular-palette-study', 'examples/granular-lead-study',
               'examples/granular-filigree-study', 'examples/granular-own-piano-source',
               'examples/gold-the-distance', 'examples/gold-soft-entry'),
    'depth': ('examples/depth-palette-study', 'examples/ducking-harmony-study',
              'examples/depth-lead-study', 'examples/depth-lead-dry-study'),
    'integration': ('examples/synthesis-integration-study-v1',
                    'examples/granular-own-piano-source',
                    'experiments/synthesis-phase7-v1/targets-v1.json',
                    'experiments/synthesis-phase7-v1/engineering-targets-v1.json'),
    'integration_revision': ('examples/synthesis-integration-study-v1',
                             'examples/synthesis-integration-study-v2',
                             'examples/granular-own-piano-source',
                             'experiments/synthesis-phase7-v1/targets-v1.json',
                             'experiments/synthesis-phase7-v1/engineering-targets-v1.json'),
}


def _pack_output(output: Path, prefix: str = 'music-pack') -> tuple[bytes, int]:
    """Archive only bounded regular output files, without local owner metadata."""
    from scripts.synthesis_limits import archive_bytes, pack_bytes
    if prefix not in {value[1] for value in PACKS.values()}:
        raise ValueError('Unexpected output archive prefix')
    if output.is_symlink() or not output.is_dir():
        raise ValueError("Preparation did not produce a regular output directory")
    files = []
    total_bytes = 0
    for path in output.rglob("*"):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Only regular, unlinked pack files are allowed")
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError("Pack file exceeds the allowed size")
        total_bytes += info.st_size
        if len(files) >= MAX_PACK_FILES or total_bytes > pack_bytes(prefix):
            raise ValueError("Pack exceeds the allowed file count or total size")
        files.append((path, info.st_size))
    if not files:
        raise ValueError("Preparation produced an empty pack")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as packed:
            for path, size in sorted(files):
                member = tarfile.TarInfo(prefix + "/" + path.relative_to(output).as_posix())
                member.size = size
                member.mode = 0o600
                with path.open("rb") as audio_or_receipt:
                    packed.addfile(member, audio_or_receipt)
    archive = buffer.getvalue()
    if len(archive) > archive_bytes(prefix):
        raise ValueError("Compressed pack exceeds the allowed size")
    return archive, len(files)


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


@app.function(image=image, memory=3072, cpu=2, timeout=1500, max_containers=1, retries=0)
def prepare(archive: bytes, commit: str, corpus: bool = False, demo: bool = False,
            creative: bool = False, expression: bool = False, operators: bool = False, resonance: bool = False, waveforms: bool = False, grains: bool = False, depth: bool = False, integration: bool = False, integration_revision: bool = False) -> bytes | dict:
    if len(commit) != 40 or any(character not in "0123456789abcdef" for character in commit):
        raise ValueError("Expected a full Git commit hash")
    if sum((corpus, demo, creative, expression, operators, resonance, waveforms, grains, depth, integration, integration_revision)) > 1:
        raise ValueError('Select one pack kind at a time')
    with tempfile.TemporaryDirectory(prefix="balag-music-pack-") as tmp:
        root = Path(tmp)
        _extract_source(archive, root, expected_commit=commit)
        env = os.environ.copy()
        env["BALAG_SOURCE_COMMIT"] = commit
        if expression or operators or resonance or waveforms or grains or depth or integration or integration_revision:
            env['BALAG_AUDIO_WORKER'] = '1'
        kind = ('integration_revision' if integration_revision else 'integration' if integration else 'depth' if depth else 'grains' if grains else 'waveforms' if waveforms else 'resonance' if resonance else 'operators' if operators else 'expression' if expression else 'creative' if creative else 'demo' if demo else
                'corpus' if corpus else 'music')
        builder, pack_name = PACKS[kind]
        _run_stage(["uv", "sync", "--locked"], root, env, "dependency-sync", 240)
        failure = None
        try:
            _run_stage(
                ["nice", "-n", "10", "uv", "run", "python", builder,
                 "--output", '.balag-cache/' + pack_name],
                root, env, "music-preparation", 1200,
            )
        except Exception as error:
            if not (expression or operators or resonance or waveforms or grains or depth or integration or integration_revision) or not (root / '.balag-cache' / pack_name).is_dir():
                raise
            failure = type(error).__name__
        if (expression or operators or resonance or waveforms or grains or depth or integration or integration_revision) and failure is None:
            report_path = root / '.balag-cache' / pack_name / 'receipt.json'
            if report_path.stat().st_size > 256 * 1024:
                raise ValueError('Expression receipt exceeds its bound')
            report = json.loads(report_path.read_text())
            print(('INTEGRATION' if integration or integration_revision else 'PRODUCTION' if depth else 'GRANULAR' if grains else 'WAVEFORM' if waveforms else 'RESONANCE' if resonance else 'OPERATOR' if operators else 'EXPRESSION') + '_AUDITION_VERIFICATION=' + json.dumps({
                'contract': report['contract'], 'source_commit': report['source_commit'],
                'receipt_id': report['receipt_id'], 'job_ids': {name: value['job_id']
                    for name, value in report['jobs'].items()}, 'listener_requests': 0}), flush=True)
        packed, file_count = _pack_output(root / '.balag-cache' / pack_name, prefix=pack_name)
        print(json.dumps({"commit": commit, "files": file_count, "bytes": len(packed),
                          "sha256": hashlib.sha256(packed).hexdigest()}), flush=True)
        return {'archive': packed, 'failure': failure} if (expression or operators or resonance or waveforms or grains or depth or integration or integration_revision) else packed


@app.local_entrypoint()
def main(output: str = ".balag-cache/music-pack.tar.gz", corpus: bool = False,
         demo: bool = False, creative: bool = False, expression: bool = False, operators: bool = False, resonance: bool = False, waveforms: bool = False, grains: bool = False, depth: bool = False, integration: bool = False, integration_revision: bool = False) -> None:
    modes = {'corpus': corpus, 'demo': demo, 'creative': creative, 'expression': expression,
             'operators': operators, 'resonance': resonance, 'waveforms': waveforms,
             'grains': grains, 'depth': depth, 'integration': integration,
             'integration_revision': integration_revision}
    selected = [name for name, enabled in modes.items() if enabled]
    if len(selected) > 1:
        raise ValueError('Select one audition pack')
    archive, commit = committed_source(inputs=MUSIC_INPUTS[selected[0] if selected else 'music'])
    packed = prepare.remote(archive, commit, corpus, demo, creative, expression, operators, resonance, waveforms, grains, depth, integration, integration_revision)
    failure = None
    if expression or operators or resonance or waveforms or grains or depth or integration or integration_revision:
        failure, packed = packed['failure'], packed['archive']
    if not isinstance(packed, bytes) or not packed or len(packed) > archive_bytes("integration-revision-audition" if integration_revision else "music-pack"):
        raise ValueError("Remote pack is outside the allowed bounds")
    destination = Path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as artifact:
        temporary = Path(artifact.name)
        try:
            artifact.write(packed)
            artifact.flush()
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    print(json.dumps({"commit": commit, "bytes": len(packed),
                      "sha256": hashlib.sha256(packed).hexdigest(), "saved": True}), flush=True)
    if failure:
        raise RuntimeError('Synthesis audition failed; retained partial checkpoint archive: ' + failure)
