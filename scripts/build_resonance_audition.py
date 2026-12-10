"""Remote modal/plucked palette, phrase-sensitive percussion and fixed filigree."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.resonance_audition_sources import MATCHED, sources  # noqa: E402
from scripts.synthesis_audition import prepare  # noqa: E402


def build(output):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Resonance audition requires the authorized remote audio worker")
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="resonance-sources-", dir=output.parent) as directory:
        return prepare(
            output,
            sources=sources(directory),
            matched_names=MATCHED,
            contract="resonance-audition-v1",
            source_schema_version=11,
            scope="Owned modal metal/wood, plucked strings and modal-processed operator pad across register/touch; percussion arranged with phrase tension/rest; exact MovementI filigree original/plucked pair. No hearing, acoustic realism, preference or milestone claim.",
            marker="RESONANCE_AUDITION_VERIFICATION",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    try:
        build(parser.parse_args().output)
    except Exception as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "type": "BalagError",
                    "error": type(error).__name__ + ": " + str(error)[:1000],
                }
            ),
            flush=True,
        )
        raise
