"""Shared Modal base image for media workers: Python 3.13, ffmpeg/mediainfo and pinned uv.

Kept self-contained because Modal imports it on the worker before the committed
source archive is extracted. Byte-for-byte the same image definition as the
research encoder worker's, which keeps its own copy unchanged.
"""

import modal

base_image = (
    modal.Image.from_registry(
        "python:3.13-slim-trixie@sha256:e123d49d13f666b842ae2b925bf30703910481c67c89edc0a6b42e09d2b2168d"
    )
    .apt_install("ffmpeg", "git", "curl", "ca-certificates", "mediainfo")
    .run_commands(
        "curl -LsSf https://astral.sh/uv/0.13.8/install.sh -o /tmp/uv.sh",
        "UV_INSTALL_DIR=/usr/local/bin sh /tmp/uv.sh",
    )
    .env(
        {
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "UV_CONCURRENT_BUILDS": "1",
            "UV_CONCURRENT_DOWNLOADS": "1",
        }
    )
)
