# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Collect and report the provenance of the pinned integration checkouts.

A run records which workspace revision checked which checkouts, what each
check found, and every problem, as defined in the "Provenance reports"
section of docs/integration.md:

1. The integration plan is resolved from ``.gitmodules`` and the Gitlinks
   of the host's ``HEAD`` commit.
2. The host checkout is checked, so that its ``HEAD`` commit identifies the
   run: it must be the root of a Git work tree with a commit checked out,
   no tracked file hidden from ``git status``, no uncommitted change or
   untracked file, and no staged Gitlink change. Submodule work trees are
   not part of this check.
3. The checkouts of the chosen scenario are selected and verified with
   :mod:`opentlv_workspace.selection`.

A problem in one step never stops the steps that can still run, so a failed
run reports as much evidence as it can. A check that did not run is
reported as ``not-run``, never as passed, and a value that was not observed
is ``null``. The run passes only if every check of the host checkout and of
every managed repository passed.

The report is deterministic: it has a fixed key order and contains no time
stamps, Git versions, or random names. It never contains remote URLs,
which can contain credentials, and never an absolute path: the host
checkout, the directory of the checkouts, the temporary directory, and the
home directory are replaced with placeholders in every message.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from opentlv_workspace.checkouts import HOST_SOURCE
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import Git, GitError, discover_git, query_git
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import (
    Component,
    IntegrationError,
    IntegrationPlan,
    Scenario,
    SelectedCheckout,
    plan_integration,
    remote_checkouts,
    select_existing,
)
from opentlv_workspace.verification import (
    Check,
    Outcome,
    change_problem,
    check_outcome,
    gitlink_problem,
    hidden_problem,
    read_head,
)

SCHEMA = "opentlv-integration-provenance"
SCHEMA_VERSION = 2

# The checks of the host checkout, in the order they run. Its origin is not
# checked; the workspace revision alone identifies the run.
WORKSPACE_CHECKS = (
    Check.CHECKOUT,
    Check.REVISION,
    Check.HIDDEN_CHANGES,
    Check.CLEAN_WORK_TREE,
)

# Placeholders for the absolute paths in report messages.
WORKSPACE_PLACEHOLDER = "<workspace>"
CHECKOUTS_PLACEHOLDER = "<checkouts>"
TEMPORARY_PLACEHOLDER = "<temporary>"
HOME_PLACEHOLDER = "~"

_RECORD_REVISION = (
    "run integration from a clone of the workspace, so that its revision "
    "identifies the run"
)


class RunStatus(StrEnum):
    """The result of a whole run."""

    PASSED = "passed"
    FAILED = "failed"


class EvidenceStatus(StrEnum):
    """The result for the host checkout or one managed repository."""

    VERIFIED = "verified"
    FAILED = "failed"
    NOT_CHECKED = "not-checked"


@dataclass(frozen=True)
class WorkspaceEvidence:
    """What the checks of the host checkout found.

    ``checked`` is ``False`` if no check ran, because Git was not found.
    Otherwise ``failed`` is the check that failed, or ``None`` if every
    check passed, and ``revision`` is the commit at ``HEAD`` if it was read.
    """

    checked: bool
    failed: Check | None = None
    revision: str | None = None
    problem: str | None = None

    @property
    def status(self) -> EvidenceStatus:
        """Whether the host checkout was verified, failed, or not checked."""
        if not self.checked:
            return EvidenceStatus.NOT_CHECKED
        if self.failed is None:
            return EvidenceStatus.VERIFIED
        return EvidenceStatus.FAILED

    def outcome(self, check: Check) -> Outcome:
        """Return whether ``check`` passed, failed, or did not run."""
        if not self.checked:
            return Outcome.NOT_RUN
        return check_outcome(WORKSPACE_CHECKS, self.failed, check)


@dataclass(frozen=True)
class Evidence:
    """Everything that one run found.

    ``components`` are the pinned repositories, empty if the plan could not
    be resolved. ``checkouts`` holds one entry per component if the
    checkouts were selected, and is empty otherwise. ``directory`` holds
    the checkouts, if it is known. ``diagnostics`` lists every problem in
    the order it was found. ``temporary`` is the directory in which the
    remote scenario creates its temporary directory, if the caller chose
    one instead of the system temporary directory.
    """

    scenario: Scenario
    host: Path
    git: Git | None
    workspace: WorkspaceEvidence
    components: tuple[Component, ...]
    checkouts: tuple[SelectedCheckout, ...]
    directory: Path | None
    diagnostics: tuple[Diagnostic, ...]
    temporary: Path | None = None

    @property
    def passed(self) -> bool:
        """Whether the host checkout and every pinned checkout were verified."""
        return (
            not self.diagnostics
            and self.workspace.status is EvidenceStatus.VERIFIED
            and bool(self.components)
            and len(self.checkouts) == len(self.components)
            and all(
                _checkout_status(checkout) is EvidenceStatus.VERIFIED
                for checkout in self.checkouts
            )
        )


def collect_evidence(
    root: Path,
    scenario: Scenario,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    search_path: str | None = None,
    base: Path | None = None,
) -> Evidence:
    """Check the host checkout ``root`` and the checkouts of ``scenario``.

    ``git`` and ``search_path`` locate Git as in
    :func:`opentlv_workspace.selection.plan_integration`, and ``base`` is
    the directory in which the remote scenario creates its temporary
    directory. Nothing outside that temporary directory is changed, and the
    temporary directory is removed before this function returns.
    """
    host = root.resolve()
    diagnostics: list[Diagnostic] = []
    plan: IntegrationPlan | None = None
    found: Git | None = None
    try:
        plan = plan_integration(host, transport, git=git, search_path=search_path)
        found = plan.git
    except IntegrationError as error:
        diagnostics.extend(error.diagnostics)
        try:
            found = discover_git(git, search_path=search_path)
        except GitError:
            # The plan already reported why Git cannot be used.
            found = None

    workspace = (
        WorkspaceEvidence(checked=False)
        if found is None
        else inspect_workspace(host, found.executable)
    )
    if workspace.problem is not None:
        diagnostics.append(Diagnostic(HOST_SOURCE, str(host), workspace.problem))

    components: tuple[Component, ...] = ()
    checkouts: tuple[SelectedCheckout, ...] = ()
    directory: Path | None = None
    if plan is not None:
        components = plan.components
        if scenario is Scenario.EXISTING:
            selection = select_existing(plan)
            checkouts, directory = selection.checkouts, selection.directory
            diagnostics.extend(selection.diagnostics)
        else:
            try:
                with remote_checkouts(plan, base=base) as selection:
                    checkouts, directory = selection.checkouts, selection.directory
                    diagnostics.extend(selection.diagnostics)
            except IntegrationError as error:
                # The temporary directory could not be created or removed.
                diagnostics.extend(error.diagnostics)

    return Evidence(
        scenario,
        host,
        found,
        workspace,
        components,
        checkouts,
        directory,
        tuple(diagnostics),
        base if scenario is Scenario.REMOTE else None,
    )


def inspect_workspace(root: Path, git: Path) -> WorkspaceEvidence:
    """Check that the host checkout ``root`` identifies the run by its revision.

    The checks are read-only and never repair the checkout. A Git command
    that fails, does not finish, or prints unexpected output fails the
    check that runs it.
    """
    failed = Check.CHECKOUT
    revision: str | None = None
    try:
        problem = _work_tree_problem(root, git)
        if problem is None:
            failed = Check.REVISION
            revision, problem = read_head(
                root, git, f"commit the workspace first, and {_RECORD_REVISION}"
            )
        if problem is None:
            failed = Check.HIDDEN_CHANGES
            problem = hidden_problem(
                root, git, "clear the flags and turn off sparse checkout"
            )
        if problem is None:
            failed = Check.CLEAN_WORK_TREE
            advice = (
                "the workspace revision does not identify them. Commit, stash, "
                "or move them aside"
            )
            # Submodule work trees are not part of the workspace revision:
            # the existing scenario verifies each one against its pin, and
            # the remote scenario does not use them. Staged Gitlinks are.
            problem = change_problem(
                root, git, advice, ignore_submodules="all"
            ) or gitlink_problem(root, git, advice)
    except GitError as error:
        problem = f"cannot be verified with Git: {error}"
    if problem is None:
        return WorkspaceEvidence(True, None, revision)
    return WorkspaceEvidence(True, failed, revision, problem)


def build_report(evidence: Evidence) -> dict[str, Any]:
    """Return the provenance report of ``evidence`` as JSON-compatible data.

    Messages and locations are passed through :func:`make_redactor` with the
    paths of the run.
    """
    redact = make_redactor(evidence.host, evidence.directory, evidence.temporary)
    workspace = evidence.workspace
    checkouts = {
        checkout.component.repository.directory: checkout
        for checkout in evidence.checkouts
    }
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "status": (RunStatus.PASSED if evidence.passed else RunStatus.FAILED).value,
        "scenario": evidence.scenario.value,
        "workspace": {
            "revision": workspace.revision,
            "status": workspace.status.value,
            "checks": {
                check.value: workspace.outcome(check).value
                for check in WORKSPACE_CHECKS
            },
            "problem": _optional(redact, workspace.problem),
        },
        "repositories": [
            repository_entry(
                component, checkouts.get(component.repository.directory), redact
            )
            for component in evidence.components
        ],
        "problems": [
            {
                "source": item.source,
                "location": _optional(redact, item.location),
                "message": redact(item.message),
            }
            for item in evidence.diagnostics
        ],
    }


def render_report(report: dict[str, Any]) -> str:
    """Return ``report`` as JSON text with a fixed layout and a final newline."""
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"


def write_report(path: Path, report: dict[str, Any]) -> None:
    """Write ``report`` to ``path``, replacing the file if it exists.

    Missing parent directories are created. The text is written to a new
    file next to ``path`` and then moved over it, so ``path`` never holds a
    partial report. :class:`OSError` is raised if it cannot be written.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(render_report(report))
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def make_redactor(
    host: Path,
    directory: Path | None,
    temporary: Path | None,
    extra: Sequence[tuple[Path, str]] = (),
    *,
    forward_slashes: bool = False,
) -> Callable[[str], str]:
    """Return a function that replaces absolute paths in text with placeholders.

    ``host`` becomes ``<workspace>``, ``directory``, the directory of the
    checkouts, ``<checkouts>``, ``temporary``, a directory that the caller
    chose instead of the system temporary directory, and the system
    temporary directory ``<temporary>``, the home directory ``~``, and each
    path of ``extra`` its placeholder. Each path is replaced as a whole, so
    no part of a generated or random name remains. Longer paths are replaced
    first, so a path inside another keeps the more specific placeholder. A
    file system root is never replaced. With ``forward_slashes``, each path
    is also replaced where it is written with ``/`` as the separator, as
    CMake writes Windows paths.
    """
    system_temporary = tempfile.gettempdir()
    home = os.path.expanduser("~")
    candidates = [
        (str(host), WORKSPACE_PLACEHOLDER),
        (system_temporary, TEMPORARY_PLACEHOLDER),
        (os.path.realpath(system_temporary), TEMPORARY_PLACEHOLDER),
        (home, HOME_PLACEHOLDER),
        (os.path.realpath(home), HOME_PLACEHOLDER),
    ]
    if temporary is not None:
        # The temporary directory error names the path as the caller gave it.
        chosen = str(temporary)
        candidates.append((chosen, TEMPORARY_PLACEHOLDER))
        candidates.append((os.path.realpath(chosen), TEMPORARY_PLACEHOLDER))
    if directory is not None:
        candidates.append((str(directory), CHECKOUTS_PLACEHOLDER))
    for path, token in extra:
        candidates.append((str(path), token))
        candidates.append((os.path.realpath(path), token))
    if forward_slashes and os.sep == "\\":
        candidates.extend(
            (prefix.replace("\\", "/"), token) for prefix, token in list(candidates)
        )
    prefixes = sorted(
        (
            (prefix, token)
            for prefix, token in candidates
            if prefix and Path(prefix).parent != Path(prefix)
        ),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    flags = re.IGNORECASE if os.path.normcase("A") == "a" else 0
    patterns = [
        # The path must end where a path component ends, so that /home/al
        # does not match inside /home/alice.
        (re.compile(re.escape(prefix) + r"(?![\w.-])", flags), token)
        for prefix, token in prefixes
    ]

    def redact(text: str) -> str:
        for pattern, token in patterns:
            # The placeholders contain no backslash, so they are literal.
            text = pattern.sub(token, text)
        return text

    return redact


def _work_tree_problem(root: Path, git: Path) -> str | None:
    result = query_git(git, root, "rev-parse", "--show-cdup")
    if result.returncode != 0:
        return (
            f"is not a Git checkout (git rev-parse failed with exit status "
            f"{result.returncode}); {_RECORD_REVISION}"
        )
    if result.stdout.strip():
        return f"is not the root of its Git checkout; {_RECORD_REVISION}"
    return None


def repository_entry(
    component: Component,
    checkout: SelectedCheckout | None,
    redact: Callable[[str], str],
) -> dict[str, Any]:
    """Return the report entry of ``component`` and its ``checkout``.

    ``checkout`` is ``None`` if the checkout was never selected. Messages
    are passed through ``redact``.
    """
    verification = None if checkout is None else checkout.verification
    status = (
        EvidenceStatus.NOT_CHECKED if checkout is None else _checkout_status(checkout)
    )
    return {
        "directory": component.repository.directory,
        "expected": {
            "repository": component.repository.identity,
            "revision": component.revision,
        },
        "actual": {
            "repository": None if verification is None else verification.origin,
            "revision": None if verification is None else verification.revision,
        },
        "status": status.value,
        "checks": {
            check.value: (
                Outcome.NOT_RUN if verification is None else verification.outcome(check)
            ).value
            for check in Check
        },
        "problem": None if checkout is None else _optional(redact, checkout.problem),
    }


def _checkout_status(checkout: SelectedCheckout) -> EvidenceStatus:
    verification = checkout.verification
    if checkout.problem is None and verification is not None and verification.verified:
        return EvidenceStatus.VERIFIED
    return EvidenceStatus.FAILED


def _optional(redact: Callable[[str], str], text: str | None) -> str | None:
    return None if text is None else redact(text)
