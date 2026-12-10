"""Plan/freeze by default. Execute once only with matching private human QA and root authorization."""
import argparse
import json
from pathlib import Path

from balag.errors import BalagError
from balag.listener_audit import load_audit_json
from balag.positive_controls import (build_plan, execute_block, preflight, validate_qa,
                                     write_private)

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "experiments/listener-positive-controls-20261115-v1/protocol.json"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path, default=ROOT / ".balag-local/positive-controls-20261115-v1")
    parser.add_argument("--qa", type=Path, help="Private root-confirmed human transcription receipt")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--freeze", action="store_true", help="Save immutable local plan; no key or inference")
    action.add_argument("--execute", action="store_true", help="One four-request block; human QA required")
    args = parser.parse_args(argv)
    try:
        plan, pcms, expected = build_plan(load_audit_json(PROTOCOL), args.input_dir)
        freeze_path = args.output_dir / "freeze.json"
        if args.execute:
            if not freeze_path.exists() or load_audit_json(freeze_path) != plan:
                raise BalagError("Matching frozen positive-control plan is missing. No calls made.")
            if args.qa is None:
                raise BalagError("Matching human speech QA/root authorization is pending. No calls made.")
            qa = load_audit_json(args.qa)
            validate_qa(qa, plan, expected)
            results = execute_block(plan, pcms, expected, qa, args.output_dir)
            print(json.dumps({"plan_hash": plan["plan_hash"], "completed_or_failed_core_cases": len(results["trials"]),
                              "stopped": results.get("stopped"), "ledger_after": results["ledger_after"]}))
            return 1 if results.get("stopped") else 0
        if args.freeze:
            if freeze_path.exists() and load_audit_json(freeze_path) != plan:
                raise BalagError("Frozen plan differs; never overwrite it to change a declared diagnostic.")
            write_private(freeze_path, plan)
        check = preflight(plan)
        print(json.dumps({"plan": plan, "budget_preflight": check,
                          "human_qa": "pending matching root confirmation; not inferred from preparation",
                          "mode": "frozen; no inference" if args.freeze else "plan only; no inference"}, indent=2))
        return 0
    except (BalagError, OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"error": str(error) if isinstance(error, BalagError)
                          else "Cannot validate/read/write the fixed positive-control files. No retry."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
