"""Local, read-only MCP adapter over balag's source CLI."""
import argparse
from pathlib import Path
from typing import Annotated, Any, Literal

from .cli import dispatch


def create_server(project: Path):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    from pydantic import Field

    server = FastMCP(
        "balag",
        instructions="Inspect one configured balag project. Use the CLI for edits and rendering.",
    )
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    def run(command, **kwargs):
        return dispatch(argparse.Namespace(command=command, project=str(project), **kwargs))

    @server.tool(annotations=read_only)
    def workflow() -> dict[str, Any]:
        """Find balag's CLI quickstart and project documentation."""
        return run("docs")

    @server.tool(annotations=read_only)
    def lint() -> dict[str, Any]:
        """Validate the configured music project and report its tracks and duration."""
        return run("lint")

    @server.tool(annotations=read_only)
    def context(
        bars: str | None = None,
        tracks: str | None = None,
        detail: Literal["overview", "notes", "mix"] = "overview",
        max_bytes: Annotated[int, Field(ge=1, le=48_000)] = 12_000,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Read a bounded source view. Bars are inclusive (e.g. 1-4), tracks comma-separated."""
        return run("context", bars=bars, tracks=tracks, detail=detail, max_bytes=max_bytes,
                   cursor=cursor, annotations=None)

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True,
                        help="Trusted project directory containing balag.toml")
    args = parser.parse_args()
    project = args.project.resolve()
    if not (project / "balag.toml").is_file():
        parser.error("--project must point to a directory containing balag.toml")
    try:
        import mcp  # noqa: F401
    except ModuleNotFoundError as error:
        if error.name != "mcp":
            raise
        parser.error("MCP support requires the balag[mcp] extra.")
    create_server(project).run(transport="stdio")


if __name__ == "__main__":
    main()
