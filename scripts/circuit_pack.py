"""Retain an explicit failed metadata receipt if a circuit artifact is rejected."""
import json
import os
from pathlib import Path
import stat
import tempfile

from scripts.expanded_transport import pack_output


def pack_attempt(output, archive, commit):
    try:
        return pack_output(output, archive, commit)
    except ValueError as error:
        # Preserve the original payload. The normal transport removes its own
        # incomplete archive; an existing unrelated destination stays protected.
        if Path(archive).exists():
            raise
        # This executes in the outer worker interpreter, outside uv's project
        # venv. Keep it stdlib-only even when the builder/package import failed.
        descriptor = os.open(Path(output) / 'attempt.json', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 256 * 1024:
                raise ValueError('Circuit attempt metadata is not a bounded regular file') from None
            raw = stream.read(256 * 1024 + 1)
            if len(raw) != info.st_size:
                raise ValueError('Circuit attempt metadata changed while reading') from None
        original = json.loads(raw)
        failure = {'contract': 'circuit-artifact-packaging-failure-v1', 'source_commit': commit,
            'outcome': 'failed', 'all_checks_pass': False, 'artifact_packaging_complete': False,
            'audio_payload_retained': False, 'error_type': type(error).__name__, 'error': str(error)[:1000],
            'original_attempt': original,
            'scope': 'Only bounded attempt metadata is retained. Original audio/payload failed packaging; no complete audio acceptance is claimed.'}
        with tempfile.TemporaryDirectory(prefix='.circuit-pack-failure-', dir=Path(archive).parent) as temporary:
            stage = Path(temporary)
            (stage / 'attempt.json').write_text(json.dumps(failure, indent=2, allow_nan=False) + '\n')
            return pack_output(stage, archive, commit)
