# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Check out the pinned commit of each managed repository next to the host.

Finds the host checkout from the location of this script and resolves the
integration plan from the inventory and the manifest. Each pinned commit
is then checked out into a new sibling checkout, at the path where
bootstrap would place it, as described in the "Pinned sibling checkouts"
section of docs/integration.md. The result is what the sibling scenario of
full integration verifies, so a fresh host checkout can run
scripts/run_full_integration.py, as the hosted Full integration workflow
does.

An existing sibling path is never changed: if any exists, every such path
is reported and nothing is checked out. Nothing is ever removed, also
after a failure.

Exit status: 0 if every pinned commit was checked out and verified, 1 if
the plan cannot be resolved, a sibling path already exists, or a checkout
failed, and 2 for a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.pinned_siblings import checkout_pinned_siblings
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import IntegrationError, plan_integration

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check out the pinned commit of each managed repository into a new "
            "sibling checkout next to the host checkout. Existing paths are "
            "never changed."
        )
    )
    parser.add_argument(
        "--transport",
        choices=[transport.value for transport in Transport],
        default=DEFAULT_TRANSPORT.value,
        help=f"transport for the remote URLs (default: {DEFAULT_TRANSPORT.value})",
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
        help="host checkout (default: the checkout of this script)",
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")

    try:
        plan = plan_integration(args.root, Transport(args.transport), git=args.git)
    except IntegrationError as error:
        for diagnostic in error.diagnostics:
            print(f"error: {diagnostic}", file=sys.stderr)
        print(
            "Pinned sibling checkouts failed: the integration plan cannot be "
            "resolved, so nothing was checked out.",
            file=sys.stderr,
        )
        return 1

    print(f"Host checkout: {plan.host}")
    print(f"Git: {plan.git.executable} (version {plan.git.version})")
    print(f"Sibling checkouts: {plan.host.parent}")
    result = checkout_pinned_siblings(plan)
    for checkout in result.checkouts:
        component = checkout.component
        state = "checked out and verified" if checkout.problem is None else "failed"
        print(f"  {component.repository.identity}")
        print(f"    pinned: {component.revision}")
        print(f"    path: {checkout.path}")
        print(f"    status: {state}")

    for checkout in result.checkouts:
        if checkout.diagnostic is not None:
            print(f"error: {checkout.diagnostic}", file=sys.stderr)
    total = len(result.checkouts)
    if result.valid:
        print(f"Checked out {total} pinned repositories next to the host checkout.")
        return 0
    if not result.created:
        print(
            "Pinned sibling checkouts failed: a sibling path already exists, so "
            "nothing was checked out and nothing was changed.",
            file=sys.stderr,
        )
        return 1
    failed = sum(1 for checkout in result.checkouts if checkout.problem is not None)
    print(
        f"Pinned sibling checkouts failed: {failed} of {total} repositories could "
        "not be checked out and verified. Whatever a failed checkout left was "
        "kept for inspection; remove it before running the script again.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
