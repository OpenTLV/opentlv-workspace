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

This entry point currently resolves and reports the plan only. It creates,
modifies, and removes no files and uses no network access.

Exit status: 0 if the plan is resolved and no checkout conflicts, 1 if a
problem or conflict is found, and 2 for a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.bootstrap import BootstrapError, Plan, plan_bootstrap
from opentlv_workspace.checkouts import (
    CheckoutState,
    CheckoutStatus,
    count,
    inspect_checkouts,
)
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Resolve the managed sibling checkouts of an OpenTLV workspace "
            "checkout. No files are changed."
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
    _print_plan(plan, statuses)
    conflicts = [status.diagnostic for status in statuses if status.diagnostic]
    for diagnostic in conflicts:
        print(f"error: {diagnostic}", file=sys.stderr)
    if conflicts:
        print(
            f"{len(conflicts)} conflicting checkout(s) found; no files were changed.",
            file=sys.stderr,
        )
        return 1
    return 0


_STATE_LABELS = {
    CheckoutState.MISSING: "missing",
    CheckoutState.EXISTING: "existing checkout, left unchanged",
    CheckoutState.CONFLICT: "conflict",
}


def _print_plan(plan: Plan, statuses: tuple[CheckoutStatus, ...]) -> None:
    print(f"Host checkout: {plan.host}")
    print(f"Parent directory: {plan.parent}")
    print(f"Git: {plan.git.executable} (version {plan.git.version})")
    print(f"Transport: {plan.transport.value}")
    print("Managed repositories:")
    for status in statuses:
        target = status.target
        print(f"  {target.repository.identity}")
        print(f"    checkout: {target.path}")
        print(f"    remote:   {target.url}")
        print(f"    status:   {_STATE_LABELS[status.state]}")
    print(
        f"Resolved {len(statuses)} managed repositories: "
        f"{count(statuses, CheckoutState.EXISTING)} existing, "
        f"{count(statuses, CheckoutState.MISSING)} missing, "
        f"{count(statuses, CheckoutState.CONFLICT)} conflicting; "
        "no files were changed."
    )


if __name__ == "__main__":
    sys.exit(main())
