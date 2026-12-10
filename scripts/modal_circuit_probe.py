"""One serial remote native/reference spike; always retain partial proof."""
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile

import modal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.expanded_transport import committed_source, extract_source, receive_pack, stream_pack  # noqa: E402

app = modal.App('balag-circuit-probe')
# Build layers only; images needing further build steps extend this, then add local files.
worker_base = (modal.Image.debian_slim(python_version='3.13')
    .apt_install('supercollider-server', 'supercollider-dev', 'g++', 'ffmpeg',
        'git', 'curl', 'ca-certificates')
    .run_commands('curl -LsSf https://astral.sh/uv/0.13.8/install.sh -o /tmp/uv.sh',
        'UV_INSTALL_DIR=/usr/local/bin sh /tmp/uv.sh')
    .env({'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MPLBACKEND': 'Agg',
        'UV_CONCURRENT_DOWNLOADS': '1', 'UV_CONCURRENT_BUILDS': '1'}))
worker = worker_base.add_local_python_source('scripts.expanded_transport')


@app.function(image=worker, memory=3072, cpu=2, timeout=1200, max_containers=1)
def prepare(archive, commit, probe, native_binary=None, continuation=None):
    if probe not in ("linear", "ota", "binding", "ordinary", "quality", "lifecycle", "ladder", "ladder-integration", "ladder-quality", "ladder-lifecycle", "voice", "voice-integration", "voice-quality", "voice-lifecycle", "voice-lifecycle-continue", "variation-integration", "variation-quality", "variation-lifecycle", "variation-wheel", "variation-public-wheel", "circuit-release-wheel"):
        raise ValueError("Unknown circuit probe mode")
    with tempfile.TemporaryDirectory(prefix='balag-circuit-probe-') as temporary:
        root = Path(temporary)
        extract_source(archive, root, expected_commit=commit)
        sys.path.insert(0, str(root))
        from scripts.ci_stream import run_checked
        env = {k: os.environ[k] for k in ('PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR') if k in os.environ}
        env.update(BALAG_SOURCE_COMMIT=commit, BALAG_AUDIO_WORKER='1',
            MODAL_TASK_ID=os.environ.get('MODAL_TASK_ID', 'missing'), OPENBLAS_NUM_THREADS='1',
            OMP_NUM_THREADS='1', MPLBACKEND='Agg', UV_CONCURRENT_DOWNLOADS='1', UV_CONCURRENT_BUILDS='1')
        run_checked(['uv', 'sync', '--locked'], cwd=root, env=env, timeout=240, phase='circuit-dependencies')
        output = root / 'transfer'
        command = {'linear': 'scripts/build_circuit_probe.py', 'ota': 'scripts/build_ota_svf_probe.py',
            'binding': 'scripts/build_circuit_binding_probe.py',
            'ordinary': 'scripts/build_circuit_ordinary_probe.py',
            'quality': 'scripts/build_circuit_quality_probe.py',
            'lifecycle': 'scripts/build_circuit_lifecycle_probe.py',
            'ladder': 'scripts/build_ladder_probe.py',
            'ladder-integration': 'scripts/build_ladder_integration_probe.py',
            'ladder-quality': 'scripts/build_ladder_quality_probe.py',
            'ladder-lifecycle': 'scripts/build_ladder_lifecycle_probe.py',
            'voice': 'scripts/build_voice_probe.py',
            'voice-integration': 'scripts/build_voice_integration_probe.py',
            'voice-quality': 'scripts/build_voice_quality_probe.py',
            'voice-lifecycle': 'scripts/build_voice_lifecycle_probe.py',
            'voice-lifecycle-continue': 'scripts/build_voice_lifecycle_probe.py',
            'variation-integration': 'scripts/build_variation_integration_probe.py',
            'variation-quality': 'scripts/build_variation_quality_probe.py',
            'variation-lifecycle': 'scripts/build_variation_lifecycle_probe.py',
            'variation-wheel': 'scripts/build_variation_wheel_probe.py',
            'variation-public-wheel': 'scripts/build_variation_wheel_probe.py',
            'circuit-release-wheel': 'scripts/build_circuit_release_wheel_probe.py'}[probe]
        extra = ['--public-enabled'] if probe == 'variation-public-wheel' else []
        if probe in ('binding', 'ordinary', 'quality', 'lifecycle', 'ladder-quality', 'voice-quality'):
            if not isinstance(native_binary, bytes) or not 64 <= len(native_binary) <= 4 * 1024 * 1024:
                raise ValueError('Binding mode needs bounded registered native input')
            (root / 'received-native.so').write_bytes(native_binary)
            extra = ['--artifact', str(root / 'received-native.so')]
        if probe in ('ladder-integration', 'ladder-lifecycle', 'voice-integration', 'voice-lifecycle', 'voice-lifecycle-continue', 'variation-integration', 'variation-quality', 'variation-lifecycle', 'variation-wheel', 'variation-public-wheel', 'circuit-release-wheel'):
            selected = [('ota_svf_v1', 'ota'), ('transistor_ladder_v1', 'ladder')]
            if probe in ('voice-integration', 'variation-quality', 'variation-wheel', 'variation-public-wheel', 'circuit-release-wheel'):
                selected.append(('relaxation_oscillator_v1', 'voice'))
            elif probe in ('voice-lifecycle', 'voice-lifecycle-continue', 'variation-integration', 'variation-lifecycle'):
                selected = [('transistor_ladder_v1', 'ladder'), ('relaxation_oscillator_v1', 'voice')]
            if not isinstance(native_binary, dict) or set(native_binary) != {name for name, _ in selected}:
                raise ValueError('Integration requires its exact explicit registered native inputs')
            for model, flag in selected:
                raw = native_binary[model]
                if not isinstance(raw, bytes) or not 64 <= len(raw) <= 4*1024*1024:
                    raise ValueError('Bounded registered native input required')
                path = root/('received-'+flag+'.so')
                path.write_bytes(raw)
                extra += ['--'+flag+'-artifact', str(path)]
        if probe in ('voice-lifecycle', 'voice-lifecycle-continue', 'variation-lifecycle'):
            if not isinstance(continuation, dict) or set(continuation) != {'owned', 'prior'}:
                raise ValueError('Explicit exact owned/continuation inputs required')
            owned = continuation['owned']
            if not isinstance(owned, bytes) or not 64 <= len(owned) <= 2*1024*1024:
                raise ValueError('Invalid owned fixture transport geometry')
            (root/'received-owned.wav').write_bytes(owned)
            extra += ['--owned-sample', str(root/'received-owned.wav')]
            if probe == 'voice-lifecycle-continue':
                prior = continuation['prior']
                if not isinstance(prior, bytes) or not 64 <= len(prior) <= 32*1024*1024:
                    raise ValueError('Invalid bounded continuation pack')
                (root/'received-prior.tar.gz').write_bytes(prior)
                extra += ['--resume', str(root/'received-prior.tar.gz')]
        try:
            run_checked(['nice', '-n', '10', 'uv', 'run', 'python', '-u', command,
                '--output', 'transfer', *extra], cwd=root, env=env, timeout=700, phase='circuit-native-reference')
        except Exception:
            if not output.is_dir():
                raise
        from scripts.circuit_pack import pack_attempt
        receipt = pack_attempt(output, root / 'return.tar.gz', commit)
        yield from stream_pack(root / 'return.tar.gz', receipt)


@app.local_entrypoint()
def main(output: str = '.balag-cache/circuit-probe.tar.gz', probe: str = 'linear',
         native_input: str = '.balag-cache/circuit-runtime-input',
         ladder_input: str = '.balag-cache/circuit-ladder-runtime-input',
         voice_input: str = '.balag-cache/circuit-voice-runtime-input'):
    if probe not in ('linear', 'ota', 'binding', 'ordinary', 'quality', 'lifecycle', 'ladder', 'ladder-integration', 'ladder-quality', 'ladder-lifecycle', 'voice', 'voice-integration', 'voice-quality', 'voice-lifecycle', 'voice-lifecycle-continue', 'variation-integration', 'variation-quality', 'variation-lifecycle', 'variation-wheel', 'variation-public-wheel', 'circuit-release-wheel'):
        raise ValueError('Unknown circuit probe mode')
    archive, commit = committed_source(inputs=('examples/performance-families', 'examples/circuit-copper-weather', 'examples/circuit-ladder', 'examples/circuit-ladder-prototype', 'examples/circuit-ota-prototype', 'examples/circuit-ota-study', 'examples/circuit-variation', 'examples/circuit-variation-prototype', 'examples/circuit-voice', 'examples/circuit-voice-prototype', 'experiments/circuit-modeling-phase0-v1', 'experiments/circuit-modeling-phase1-v1', 'experiments/circuit-modeling-phase2-v1', 'experiments/circuit-modeling-phase3-v1', 'experiments/circuit-modeling-phase4-v1', 'experiments/circuit-modeling-phase5-v1', 'experiments/circuit-release-v1'))
    native_binary = None
    if probe in ('binding', 'ordinary', 'quality', 'lifecycle', 'ladder-quality', 'voice-quality'):
        from balag.circuit_native import registry_record, MAX_BINARY
        from balag.bounded_io import read_regular
        import hashlib
        registered = registry_record('relaxation_oscillator_v1' if probe == 'voice-quality' else
            'transistor_ladder_v1' if probe == 'ladder-quality' else 'ota_svf_v1')
        directory = voice_input if probe == 'voice-quality' else ladder_input if probe == 'ladder-quality' else native_input
        native_binary = read_regular(Path(directory) / registered['file'], MAX_BINARY)
        if hashlib.sha256(native_binary).hexdigest() != registered['sha256']:
            raise ValueError('Controller native input differs from registered artifact')
    if probe in ('ladder-integration', 'ladder-lifecycle', 'voice-integration', 'voice-lifecycle', 'voice-lifecycle-continue', 'variation-integration', 'variation-quality', 'variation-lifecycle', 'variation-wheel', 'variation-public-wheel', 'circuit-release-wheel'):
        from balag.circuit_native import registry_record, MAX_BINARY
        from balag.bounded_io import read_regular
        import hashlib
        native_binary = {}
        selected = [('ota_svf_v1', native_input), ('transistor_ladder_v1', ladder_input)]
        if probe in ('voice-integration', 'variation-quality', 'variation-wheel', 'variation-public-wheel', 'circuit-release-wheel'):
            selected.append(('relaxation_oscillator_v1', voice_input))
        elif probe in ('voice-lifecycle', 'voice-lifecycle-continue', 'variation-integration', 'variation-lifecycle'):
            selected = [('transistor_ladder_v1', ladder_input), ('relaxation_oscillator_v1', voice_input)]
        for model, directory in selected:
            registered = registry_record(model)
            raw = read_regular(Path(directory)/registered['file'], MAX_BINARY)
            if len(raw) != registered['bytes'] or hashlib.sha256(raw).hexdigest() != registered['sha256']:
                raise ValueError('Controller model-set bytes differ from registered artifact')
            native_binary[model] = raw
    continuation = None
    if probe in ('voice-lifecycle', 'voice-lifecycle-continue', 'variation-lifecycle'):
        from balag.bounded_io import read_regular
        directory = ROOT/'.balag-cache/circuit-voice-lifecycle-input'
        continuation = {'owned': read_regular(directory/'owned-tone.wav', 2*1024*1024),
            'prior': read_regular(directory/'prior.tar.gz',32*1024*1024) if probe == 'voice-lifecycle-continue' else None}
    receipt = receive_pack(prepare.remote_gen(archive, commit, probe, native_binary, continuation), output, commit)
    print({'linear': 'CIRCUIT_PROBE_PACK=', 'ota': 'OTA_SVF_PROBE_PACK=',
        'binding': 'CIRCUIT_BINDING_PACK=', 'ordinary': 'CIRCUIT_ORDINARY_PACK=',
        'quality': 'CIRCUIT_QUALITY_PACK=', 'lifecycle': 'CIRCUIT_LIFECYCLE_PACK=',
        'ladder': 'LADDER_RAW_PACK=', 'ladder-integration': 'LADDER_INTEGRATION_PACK=',
        'ladder-quality': 'LADDER_QUALITY_PACK=', 'ladder-lifecycle': 'LADDER_LIFECYCLE_PACK=',
        'voice': 'VOICE_CIRCUITS_RAW_PACK=', 'voice-integration': 'VOICE_CIRCUITS_INTEGRATION_PACK=',
        'voice-quality': 'VOICE_CIRCUITS_QUALITY_PACK=',
        'voice-lifecycle': 'VOICE_CIRCUITS_LIFECYCLE_PACK=',
        'voice-lifecycle-continue': 'VOICE_CIRCUITS_LIFECYCLE_PACK=',
        'variation-integration': 'VARIATION_INTEGRATION_PACK=',
        'variation-quality': 'VARIATION_QUALITY_PACK=',
        'variation-lifecycle': 'VARIATION_LIFECYCLE_PACK=',
        'variation-wheel': 'VARIATION_WHEEL_PACK=',
        'variation-public-wheel': 'VARIATION_PUBLIC_WHEEL_PACK=',
        'circuit-release-wheel': 'CIRCUIT_RELEASE_WHEEL_PACK='}[probe]
        + json.dumps(receipt), flush=True)
    with tarfile.open(output, 'r:gz') as packed:
        member = packed.getmember('expanded-demo/attempt.json')
        if member.size > 262144:
            raise ValueError('Circuit attempt metadata exceeds bounds')
        report = json.load(packed.extractfile(member))
    if report.get('outcome') != 'complete' or not report.get('all_checks_pass'):
        raise RuntimeError('Incomplete circuit spike; complete/partial artifact retained')
