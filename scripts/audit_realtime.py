"""Inspect a saved Realtime run offline using only the Python standard library."""
import argparse
import json
import sys
from pathlib import Path

# Also works with system Python in an uninstalled checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from balag.listener_audit import AuditInputError, audit_run, load_audit_json


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise AuditInputError("invalid_arguments", "Use --results FULL_RESULTS.json --protocol PROTOCOL.json --prepared-dir DIRECTORY [--output NEW_REPORT.json].")


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--prepared-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="Create a new report file; never overwrite an existing file")
    try:
        args = parser.parse_args(argv)
        report = audit_run(load_audit_json(args.results), load_audit_json(args.protocol),
                           args.prepared_dir)
        encoded = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output:
            # Exclusive creation also protects hardlinks/symlinks and saved inputs.
            try:
                with args.output.open("x", encoding="utf-8") as target:
                    target.write(encoded)
            except OSError:
                raise AuditInputError("output_not_created", "Choose a new --output file in an existing writable directory; existing files are never overwritten.") from None
        print(encoded, end="")
        return 0 if report["client_receipt_consistent"] else 1
    except AuditInputError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, allow_nan=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
