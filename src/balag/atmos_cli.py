"""One Atmos workflow over the existing saved-master controller. No SDK imports."""
import shutil
import sys

from . import __version__
from .bounded_io import read_json
from .errors import BalagError

ACTIONS = {
    "plan": "Prepare an official encoding request offline from a saved 7.1.4 programme",
    "create": "Capture a request and committed worker code without dispatch",
    "inspect": "Read a handle offline, or query the provider with --live",
    "run": "Dispatch or recover this handle (billable Modal and AWS work)",
    "extract": "Verify and copy a completed MP4 to a new directory offline",
}


def register(commands, production_actions, common):
    group = common(commands.add_parser("atmos", help="Dolby Atmos delivery from saved 7.1.4 masters"))
    actions = group.add_subparsers(dest="action", required=True)
    common(actions.add_parser("check", help="Check local capabilities without any provider calls"))
    for name, help_text in ACTIONS.items():
        parsers = [common(actions.add_parser(name, help=help_text))]
        if name in ("plan", "extract"):
            legacy = "atmos-request" if name == "plan" else "master-export-extract"
            parsers.append(common(production_actions.add_parser(legacy, help=help_text)))
        for item in parsers:
            if name == "plan":
                source = item.add_mutually_exclusive_group(required=True)
                source.add_argument("--manifest", help="Saved programme.json metadata, no PCM required")
                source.add_argument("--graph", help="Completed production graph handle directory")
                item.add_argument("--handle-id", help="Required with --graph")
                item.add_argument("--programme-id", required=True)
                item.add_argument("--bucket", required=True, help="Configured balag Atmos scratch bucket")
            elif name == "create":
                item.add_argument("--request", required=True, help="JSON from balag atmos plan")
            else:
                item.add_argument("directory", help="Existing export handle")
                item.add_argument("--handle-id", required=True)
            if name in ("plan", "create", "extract"):
                item.add_argument("--output", required=True, help="New file for plan, new directory otherwise")
            if name == "inspect":
                item.add_argument("--live", action="store_true", help="Query the Modal app")


def check(remote, checkout):
    from . import production_remote
    issues = []
    commit = None
    ledger = "unavailable"
    for module in ("programme_atmos_upload", "qualification_transport"):
        remote._delivery_module(module)
    if not checkout:
        issues.append("Use a committed balag Git checkout to capture and dispatch workers.")
    else:
        try:
            commit = production_remote._committed()
            from scripts.dev import preflight
            preflight(production_remote.REPOSITORY, "scripts/modal_master_programme.py",
                      ("scripts/atmos_upload_requirements.txt", "scripts/programme_atmos_encoding.py"))
        except (OSError, ValueError, BalagError) as exc:
            issues.append(str(exc))
        try:
            budget = remote._budget(remote.ledger_path())
            remaining = budget["ceiling_us_cents"] - sum(
                row["us_cents"] for row in budget["reservations"].values())
            ledger = "available" if remaining >= 200 else "insufficient"
            if remaining < 200:
                issues.append("The shared ledger has less than one reservation available.")
        except (OSError, ValueError, BalagError):
            issues.append("Shared ledger missing or incompatible. Reconcile with the account owner.")
    if not shutil.which("uv"):
        issues.append("Install uv for Modal dispatch.")
    return {"version": __version__, "offline_tools": True, "source_commit": commit,
            "ledger": ledger, "local_dispatch_checks_pass": not issues, "issues": issues,
            "scope": "Local only. No provider, master availability, credentials or spending approval checked."}


def dispatch(args):
    from . import production_programme_remote as remote
    from .production_remote import REPOSITORY

    dedicated = args.command == "atmos"
    action = args.action if dedicated else (
        "plan" if args.action == "atmos-request" else args.action.removeprefix("master-export-"))
    checkout = (REPOSITORY / "scripts/modal_master_programme.py").is_file() and (REPOSITORY / ".git").exists()
    if checkout and str(REPOSITORY) not in sys.path:
        sys.path.insert(0, str(REPOSITORY))
    if action == "check":
        return check(remote, checkout)
    if action == "plan":
        return remote.plan_atmos(args.output, programme_id=args.programme_id, bucket=args.bucket,
                                 manifest=args.manifest, graph=args.graph, handle_id=args.handle_id)
    if action == "extract":
        return remote.extract_atmos(args.directory, args.output, expected_id=args.handle_id)
    if action in ("create", "run") and not checkout:
        raise BalagError("Remote execution requires the committed balag Git checkout. "
                         "Run uv run --locked balag there. See docs/AWS_ATMOS_SETUP.md.")
    if action == "create":
        path = args.request if dedicated else args.atmos_request
        spec = read_json(path, 256 * 1024) if path is not None else None
        if dedicated:
            if not isinstance(spec, dict) or spec.get("delivery") != "official-atmos":
                raise BalagError("Use an official request from balag atmos plan.")
            return remote.create(None, args.output, expected_programme_id=spec["programme_id"],
                                 atmos_request=spec)
        return remote.create(args.directory, args.output, expected_programme_id=args.programme_id,
                             atmos_request=spec)
    if dedicated:
        _, handle = remote._read(args.directory, args.handle_id)
        if handle.get("atmos_request", {}).get("delivery") != "official-atmos":
            raise BalagError("Expected an official Atmos export handle.")
    if action == "inspect":
        return remote.inspect(args.directory, expected_id=args.handle_id, live=args.live)
    if action == "run":
        return remote.run(args.directory, expected_id=args.handle_id)
    raise BalagError("Unknown saved-master operation.")
