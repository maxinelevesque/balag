"""Build the Pages artifact from the public site files only."""
import argparse
import re
import shutil
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New artifact directory")
    parser.add_argument("--repository", help="GitHub OWNER/REPO for documentation links")
    args = parser.parse_args()
    if args.repository and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repository):
        parser.error("--repository must have the form OWNER/REPO")
    source = Path(__file__).resolve().parents[1] / "site"
    index = (source / "index.html").read_text()
    links = ""
    if args.repository:
        repo = f"https://github.com/{args.repository}"
        links = (f'<p><a href="{repo}">Get the source</a> · '
                 f'<a href="{repo}/blob/HEAD/docs/GETTING_STARTED.md">Read the full guide</a> · '
                 f'<a href="{repo}/blob/HEAD/docs/AGENT_INSTALL.md">Install for an agent</a></p>')
    args.output.mkdir(parents=True)
    (args.output / "index.html").write_text(index.replace("<!-- source-links -->", links))
    shutil.copyfile(source / "style.css", args.output / "style.css")


if __name__ == "__main__":
    main()
