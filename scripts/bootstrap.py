# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Prepare the managed sibling checkouts of the workspace.

Finds the host checkout from the location of this script, reads the managed
repository inventory, locates Git, and resolves the checkout directory and
remote URL of every managed repository against the parent of the host. The
result is the same from any working directory.

Each managed checkout path is then classified as missing, an existing
checkout of its inventory entry, or a conflict, as described in the
"Existing checkouts" section of docs/inventory.md. Existing checkouts are
inspected read-only; they are never fetched, pulled, reset, or checked out.

If no path conflicts, every missing repository is cloned, as described in
the "Cloning missing checkouts" section. The run reports one outcome per
repository and a summary, as described in the "Bootstrap results" section.
Nothing is ever removed, and no component is built or installed. With
--dry-run, the script only reports what it found and changes no files.

Exit status: 0 if every managed checkout is valid at the end of the run (or,
with --dry-run, if nothing conflicts), 1 if a problem, conflict, or failed
clone is found, and 2 for a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace import orchestration
from opentlv_workspace.bootstrap import BootstrapError, Plan, Target, plan_bootstrap
from opentlv_workspace.checkouts import (
    CheckoutState,
    CheckoutStatus,
    count,
    inspect_checkouts,
)
from opentlv_workspace.orchestration import Outcome, RepositoryResult, run_bootstrap
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Clone the missing managed sibling checkouts of an OpenTLV "
            "workspace checkout. Existing paths are never changed."
        )
    )
    parser.add_argument(
        "--transport",
        choices=[transport.value for transport in Transport],
        default=DEFAULT_TRANSPORT.value,
        help=f"transport for remote URLs (default: {DEFAULT_TRANSPORT.value})",
    )
    parser.add_argument(
        "--git",
        type=Path,
        metavar="PATH",
        help="Git executable to use (default: search the absolute PATH directories)",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="host checkout to bootstrap (default: the checkout of this script)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the state of each checkout without cloning; no files are changed",
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")

    try:
        plan = plan_bootstrap(args.root, Transport(args.transport), git=args.git)
    except BootstrapError as error:
        for diagnostic in error.diagnostics:
            print(f"error: {diagnostic}", file=sys.stderr)
        print(
            f"{len(error.diagnostics)} problem(s) found; no files were changed.",
            file=sys.stderr,
        )
        return 1
    statuses = inspect_checkouts(plan)
    if args.dry_run:
        return _dry_run(plan, statuses)
    return _bootstrap(plan, statuses)


_STATE_LABELS = {
    CheckoutState.MISSING: "missing",
    CheckoutState.EXISTING: "existing checkout, left unchanged",
    CheckoutState.CONFLICT: "conflict",
}

_OUTCOME_LABELS = {
    Outcome.CLONED: "cloned",
    Outcome.SKIPPED: "existing checkout, skipped",
    Outcome.CONFLICT: "conflict, left unchanged",
    Outcome.FAILED: "clone failed",
    Outcome.NOT_CLONED: "missing, not cloned",
}


def _dry_run(plan: Plan, statuses: tuple[CheckoutStatus, ...]) -> int:
    _print_header(plan)
    for status in statuses:
        _print_entry(status.target, _STATE_LABELS[status.state])
    conflicts = count(statuses, CheckoutState.CONFLICT)
    print(
        f"Resolved {len(statuses)} managed repositories: "
        f"{count(statuses, CheckoutState.EXISTING)} existing, "
        f"{count(statuses, CheckoutState.MISSING)} missing, "
        f"{conflicts} conflicting; no files were changed."
    )
    for status in statuses:
        if status.diagnostic is not None:
            print(f"error: {status.diagnostic}", file=sys.stderr)
    if conflicts:
        print(
            f"{conflicts} conflicting checkout(s) found; no files were changed.",
            file=sys.stderr,
        )
        return 1
    return 0


def _bootstrap(plan: Plan, statuses: tuple[CheckoutStatus, ...]) -> int:
    _print_header(plan)
    results: list[RepositoryResult] = []
    for result in run_bootstrap(plan, statuses):
        results.append(result)
        # Clones can take long, so each outcome is shown as soon as it is known.
        _print_entry(result.target, _OUTCOME_LABELS[result.outcome], flush=True)
    counts = {outcome: orchestration.count(results, outcome) for outcome in Outcome}
    print(
        f"Bootstrapped {len(results)} managed repositories: "
        f"{counts[Outcome.CLONED]} cloned, "
        f"{counts[Outcome.SKIPPED]} skipped, "
        f"{counts[Outcome.CONFLICT]} conflicting, "
        f"{counts[Outcome.FAILED]} failed, "
        f"{counts[Outcome.NOT_CLONED]} not cloned."
    )
    for result in results:
        if result.diagnostic is not None:
            print(f"error: {result.diagnostic}", file=sys.stderr)
    if counts[Outcome.CONFLICT]:
        print(
            f"{counts[Outcome.CONFLICT]} conflicting checkout(s) found; no "
            "repositories were cloned. Resolve the conflicts and run bootstrap "
            "again.",
            file=sys.stderr,
        )
        return 1
    if counts[Outcome.FAILED]:
        print(
            f"{counts[Outcome.FAILED]} clone(s) failed. Resolve the problems and "
            "run bootstrap again; it skips the checkouts that are already valid.",
            file=sys.stderr,
        )
        return 1
    return 0


def _print_header(plan: Plan) -> None:
    print(f"Host checkout: {plan.host}")
    print(f"Parent directory: {plan.parent}")
    print(f"Git: {plan.git.executable} (version {plan.git.version})")
    print(f"Transport: {plan.transport.value}")
    print("Managed repositories:", flush=True)


def _print_entry(target: Target, label: str, *, flush: bool = False) -> None:
    print(f"  {target.repository.identity}")
    print(f"    checkout: {target.path}")
    print(f"    remote:   {target.url}")
    print(f"    status:   {label}", flush=flush)


if __name__ == "__main__":
    sys.exit(main())
