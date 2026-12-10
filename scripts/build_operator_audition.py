"""Remote six-operator palette, fixed-note lead and filigree auditions."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.operator_audition_sources import MATCHED, sources  # noqa: E402
from scripts.synthesis_audition import prepare  # noqa: E402


def build(output):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Operator audition requires the authorized remote audio worker")
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="operator-sources-", dir=output.parent) as directory:
        return prepare(
            output,
            sources=sources(directory),
            matched_names=MATCHED,
            contract="operator-audition-v1",
            source_schema_version=10,
            scope="Owned six-operator electric piano, bell, reed and pad register/touch bank; exact fixed-note MovementII lead and MovementI filigree baseline/alternative pairs. No hearing, preference or milestone claim.",
            marker="OPERATOR_AUDITION_VERIFICATION",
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
