"""Pinned base images for the public production workers."""
import modal

# Build layers only; images needing further build steps extend this, then add local files.
worker_base = (modal.Image.debian_slim(python_version='3.13')
    .apt_install('supercollider-server', 'supercollider-dev', 'g++', 'ffmpeg',
        'git', 'curl', 'ca-certificates')
    .run_commands('curl -LsSf https://astral.sh/uv/0.13.8/install.sh -o /tmp/uv.sh',
        'UV_INSTALL_DIR=/usr/local/bin sh /tmp/uv.sh')
    .env({'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MPLBACKEND': 'Agg',
        'UV_CONCURRENT_DOWNLOADS': '1', 'UV_CONCURRENT_BUILDS': '1'}))
worker = worker_base.add_local_python_source('scripts.expanded_transport')
