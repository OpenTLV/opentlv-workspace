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
before merging. Use a regular merge commit to preserve the branch history.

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
- Required status checks are not configured because the repository has no
  workflows. When project CI first reports on a pull request, verify the
  exact check names and source app IDs, then require the applicable checks
  and an up-to-date branch under the [governance baseline].

The `PR` workflow reports the `quality` check on pull requests, and the
`Main` workflow reports the `smoke` check on pushes to `main`. The `Tests`
and `Workflow analyzers` workflows report the `tests` and
`workflow-analyzers` checks on both. See
[continuous integration](ci.md). No check is required yet. Record the
verified check names and app ID here when the required checks are activated.

On 2026-11-27, every commit on `main` had a verified signature, including
the regular merge commit `bab14aa` and the commit it introduced, `01320d7`.

## Actions and dependency security

| Control | Setting | Evidence |
| --- | --- | --- |
| Allowed actions | Organization policy; actions pinned to full commit SHAs | Reported by the maintainer on 2026-11-27 |
| Default `GITHUB_TOKEN` | Read access; Actions cannot create or approve pull requests | Reported by the maintainer on 2026-11-27 |
| Fork workflows | Approval required for external contributors | Reported by the maintainer on 2026-11-27 |
| Workflows | `PR`, `Main`, `Tests`, and `Workflow analyzers`; see [continuous integration](ci.md) | On 2026-12-03, the [workflows] API listed them with the `CodeQL` and `Dependency Graph` workflows that GitHub manages |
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
