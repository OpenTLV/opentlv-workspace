<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Repository governance

This record describes how changes reach `main` in OpenTLV/opentlv-workspace
and which GitHub settings maintainers have verified. It applies the
organization [governance baseline] and [adoption guide]. Dated entries are
evidence from the stated day, not a guarantee of current settings.

## Community defaults

The repository inherits the organization's contribution, conduct, security,
and support policies, all five issue forms, and the pull request template.
There are no local overrides. Adding a local community file or any local
`.github/ISSUE_TEMPLATE` content replaces the inherited default, so record
such a change here.

On 2026-11-27, the [community profile] linked the shared code of conduct,
contribution guidelines, and pull request template, and the local README and
license. The repository had no local `.github` directory.

| Issue form | Default in this repository |
| --- | --- |
| Bug report | `bug` label |
| Feature request | `enhancement` label |
| Task | `Task` organization issue type |
| Chore | `chore` label |
| Epic | `Epic` organization issue type |

On 2026-11-27, the [repository labels] included `bug`, `enhancement`,
`chore`, and `documentation`, which the shared forms and contribution
guidelines use. Issue #1 received the `Task` organization issue type. The
remaining GitHub default labels are kept for triage.

## Merging to main

Use a pull request with signed commits and resolve review conversations
before merging. The required checks and CodeQL results must pass on a branch
that is up to date with `main`. Use a regular merge commit to preserve the
branch history.

The [effective rules for main] and the [repository ruleset] showed the
following on 2026-11-27.

- The [ruleset inventory including organization rules] returned one active
  repository ruleset, `main-protection` (ID `28227255`). It targets only
  `refs/heads/main`. It requires signatures and a pull request, permits only
  merge commits, and blocks force pushes and branch deletion.
- The solo-maintainer configuration requires zero approving reviews and
  requires conversation resolution. Code Owner approval, last-push approval,
  and linear history are disabled.
- The maintainer reported an empty bypass list on 2026-11-27. The public
  ruleset response did not expose that list.

### Required checks

On 2026-12-03, the maintainer approved and added the required status check
and code scanning rules to `main-protection`. The
[repository ruleset] reported `updated_at` `2026-12-03T12:11:57Z`, and the
[effective rules for main] listed all six rules from that ruleset, with no
other ruleset in the [ruleset inventory including organization rules]. The
earlier rules were unchanged.

| Rule | Setting |
| --- | --- |
| Required status checks | `quality`, `tests`, and `workflow-analyzers`, each from the GitHub Actions app (integration ID `15368`) |
| Up-to-date branch | Required (`strict_required_status_checks_policy: true`) |
| Checks on branch creation | Enforced (`do_not_enforce_on_create: false`) |
| Code scanning results | CodeQL; blocks on security alerts of high or higher severity and on alerts of error severity |

The check names and app IDs were taken from successful pull request runs.
The `quality`, `tests`, and `workflow-analyzers` checks came from the GitHub
Actions app on pull requests #56 to #58, from the first pull request after
each workflow was added. The `CodeQL` check came from the GitHub Advanced
Security app (integration ID `57789`) on every pull request from #38 to #58,
including the documentation-only pull request #41. It is enforced through
the code scanning rule, which GitHub provides for code scanning merge
protection, instead of a required status check.

These checks are not required:

- The `test (<runner image>, Python <version>)` matrix checks change with
  the matrix. The aggregate `tests` check covers them.
- The `full-integration` check comes from the on-demand Full integration
  workflow.
- `Analyze (actions)` and `Analyze (python)` are the CodeQL analysis jobs.
  `Analyze (actions)` did not run on every pull request, and the code
  scanning rule already enforces the CodeQL results.

Limitations:

- A required check from another app or a renamed job does not satisfy the
  rule, so pull requests stay blocked. Update the ruleset in the same change
  that renames a required job, as described in
  [check names](ci.md#check-names).
- A pull request runs the workflows from its own branch. A change to a
  workflow can weaken the check that the same pull request reports, so
  review workflow changes in the pull request diff.
- The code scanning rule blocks every pull request when CodeQL has no result
  for the commit, for example if default setup is disabled.
- Dependabot pull requests pass the same gates and must be brought up to
  date before merging.
- The bypass list is not visible through the public API. The maintainer last
  reported it empty on 2026-11-27.

On 2026-11-27, every commit on `main` had a verified signature, including
the regular merge commit `bab14aa` and the commit it introduced, `01320d7`.

## Temporary develop branch

The Git submodule migration of [#111] is a breaking change that spans
several pull requests. Until it is complete, it is collected on the
temporary `develop` branch, and `main` stays on the 0.1 layout:

1. Every migration pull request targets `develop`. Other changes still
   target `main`. The CI preparation of [#115], merged into `main` first,
   was the only migration change outside `develop`.
2. A temporary ruleset protects `develop` with the requirements of
   `main-protection`: signed commits, pull requests with regular merge
   commits, resolved conversations, an up-to-date branch, the `quality`,
   `tests`, and `workflow-analyzers` checks, CodeQL, and no force pushes
   or deletion. The PR, Tests, and Workflow analyzers workflows also run
   for `develop`; see [temporary develop branch](ci.md#temporary-develop-branch).
   The protection was verified with the disposable pull request #120,
   recorded in [#115].
3. Nothing is released or published from `develop`. The Release workflow
   and its `release` environment accept only `main`.
4. When the migration is complete and validated in [#117], one reviewed
   pull request merges `develop` into `main` under the full protection of
   `main`, and its merge candidate passes every required check.
5. Before the 0.2.0 release is prepared, development returns to `main`. A
   reviewed cleanup pull request on `main` removes the `develop` triggers
   from the workflows and this section, the maintainer removes the
   temporary ruleset and deletes `develop` after confirming that no work
   remains on it, and `main-protection`, CI, and the main-only release
   policy are verified unchanged.

## Actions and dependency security

| Control | Setting | Evidence |
| --- | --- | --- |
| Allowed actions | Organization policy; actions pinned to full commit SHAs | Reported by the maintainer on 2026-11-27 |
| Default `GITHUB_TOKEN` | Read access; Actions cannot create or approve pull requests | Reported by the maintainer on 2026-11-27 |
| Fork workflows | Approval required for external contributors | Reported by the maintainer on 2026-11-27 |
| Workflows | `PR`, `Tests`, `Workflow analyzers`, and `Full integration`; see [continuous integration](ci.md) | The workflow files define the workspace checks. The [workflows] API also lists GitHub-managed workflows such as `CodeQL` and `Dependency Graph` |
| CodeQL code scanning | Default setup for GitHub Actions and Python | See [CodeQL code scanning](#codeql-code-scanning) |
| Dependency graph | Enabled | On 2026-12-03, the [dependency graph export] listed 40 PyPI packages from the requirements files and the two pinned actions |
| Dependabot alerts and security updates | Enabled | Reported by the maintainer on 2026-11-27; not verified on 2026-12-03 |
| Dependabot version updates | Monthly for GitHub Actions and pip; see [Dependabot updates](tooling.md#dependabot-updates) | Configured in `.github/dependabot.yml` |
| Secret scanning and push protection | Enabled | Reported by the maintainer on 2026-11-27; not verified on 2026-12-03 |
| Private vulnerability reporting | Enabled | On 2026-11-27 and 2026-12-03, the [private vulnerability reporting] API returned `enabled: true` |

The Actions, Dependabot alert, security update, and secret protection
settings require authenticated access for a fresh inspection. On 2026-12-03
the public repository API did not report them. Opening the reporting form as
a signed-in non-maintainer remains unverified. Follow the
[secret protection procedure] and the [private reporting routes] when
rechecking these settings, and the [adoption guide] for the Dependabot
settings. Record the date and the result here.

### CodeQL code scanning

The repository is public, so CodeQL is available for it. GitHub runs CodeQL
through default setup. The repository has no CodeQL workflow file, and must
not add one while default setup is enabled: an advanced setup would
duplicate the scans, and GitHub rejects its results while default setup is
active. To change languages or the query suite, edit the default setup
configuration instead.

On 2026-12-03, public evidence showed:

- The [workflows] API listed `CodeQL` at
  `dynamic/github-code-scanning/codeql`, created on 2026-11-27. All 38 of
  its runs since then had succeeded, on pushes to `main` and on pull
  requests.
- The [CodeQL run on main] at `505c196` ran the jobs `Analyze (actions)` and
  `Analyze (python)`, and both succeeded. They cover the workflows and the
  Python code under `scripts/` and `tests/`, the only languages in the
  repository.
- On pull request #57, the `CodeQL` check from the GitHub Advanced Security
  app reported no new alerts in the changed code. The `Analyze (actions)`
  and `Analyze (python)` checks come from the GitHub Actions app.

The [default setup configuration], the [organization security configuration],
the [code scanning analyses], and the alert list required authentication. The
query suite, the analyzed files, open alerts, and dismissals were not
verified. A maintainer can check them in **Settings > Advanced Security >
CodeQL analysis** and **Security and quality > Code scanning**, including
the **Tool status** page for the analyzed files. Record the result here.

## Licensing

The repository is distributed under the [MIT License](../LICENSE) with the
notice `Copyright (c) 2026 Marek Cingel`. Contributors keep the copyright in
their contributions. GitHub detected the license as `MIT` on
2026-11-27. The repository contains no third-party material. Record the
provenance and license of any external material when it is added.

[adoption guide]: https://github.com/OpenTLV/.github/blob/main/docs/adoption.md
[governance baseline]: https://github.com/OpenTLV/.github/blob/main/docs/governance.md
[secret protection procedure]: https://github.com/OpenTLV/.github/blob/main/docs/adoption.md#secret-scanning-and-push-protection
[private reporting routes]: https://github.com/OpenTLV/.github/blob/main/docs/adoption.md#private-reporting-routes-and-verification
[community profile]: https://api.github.com/repos/OpenTLV/opentlv-workspace/community/profile
[repository labels]: https://github.com/OpenTLV/opentlv-workspace/labels
[repository ruleset]: https://github.com/OpenTLV/opentlv-workspace/rules/28227255
[ruleset inventory including organization rules]: https://api.github.com/repos/OpenTLV/opentlv-workspace/rulesets?includes_parents=true
[effective rules for main]: https://api.github.com/repos/OpenTLV/opentlv-workspace/rules/branches/main
[workflows]: https://api.github.com/repos/OpenTLV/opentlv-workspace/actions/workflows
[dependency graph export]: https://api.github.com/repos/OpenTLV/opentlv-workspace/dependency-graph/sbom
[private vulnerability reporting]: https://api.github.com/repos/OpenTLV/opentlv-workspace/private-vulnerability-reporting
[CodeQL run on main]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/47093324376
[default setup configuration]: https://api.github.com/repos/OpenTLV/opentlv-workspace/code-scanning/default-setup
[organization security configuration]: https://api.github.com/repos/OpenTLV/opentlv-workspace/code-security-configuration
[code scanning analyses]: https://api.github.com/repos/OpenTLV/opentlv-workspace/code-scanning/analyses
[#111]: https://github.com/OpenTLV/opentlv-workspace/issues/111
[#115]: https://github.com/OpenTLV/opentlv-workspace/issues/115
[#117]: https://github.com/OpenTLV/opentlv-workspace/issues/117
