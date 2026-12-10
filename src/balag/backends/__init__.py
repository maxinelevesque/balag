"""Backend contract: musical events and graphs in, stereo WAV out."""
from pathlib import Path
from typing import Protocol

from ..project import Project


class Backend(Protocol):
    def identity(self) -> dict: ...
    def render_track(self, project: Project, track_id: str, output: Path) -> None: ...


class AssetBackend(Backend, Protocol):
    """Optional generated-asset receipts and portable bytes during a render.

    The core WAV interface stays sufficient for older sources/backends. An
    asset-generating backend additionally reports canonical provenance and any
    engine buffer derivatives, then exports those actual bytes atomically.
    """

    def asset_receipts(self, project: Project, track_ids: list[str]) -> dict: ...
    def export_assets(self, project: Project, receipts: dict, output: Path) -> dict: ...


class PerformedBackend(Backend, Protocol):
    """Optional explicit performed raw-track plan; legacy WAV interface stays valid.

    This capability alone does not enable a source version or full routed mixing.
    """
    def render_performed_track(self, project: Project, track_id: str, plan, output: Path) -> None: ...
