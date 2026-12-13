<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Removed

- Removed support for verifying 0.1.0 and 0.1.0-rc.1 release evidence, provenance reports, and snapshots with the Workspace tools; verify them with the tools of the `v0.1.0` tag. Published tags, GitHub Releases, source archives, and evidence are unchanged. (#116)
- Removed `scripts/bootstrap.py`, `scripts/checkout_pinned_siblings.py`, `scripts/check_inventory.py`, `repositories.toml`, and `integration.toml`, with their modules and documents; use `git submodule update --init` and `scripts/check_layout.py`. 0.2 keeps no compatibility with the 0.1 layout or evidence; see the migration guide. (#113)

### Changed

- Changed the `Tests` workflow to run the layout check and the workspace tests in a single `tests` job on Ubuntu 24.04 with CPython 3.11, instead of 15 jobs on Windows, Linux, and macOS with CPython 3.11 to 3.15. The required `tests` check keeps its name. Full integration still runs on Linux, Windows, and macOS; the Windows and macOS tests of the suite and CPython 3.12 and newer are now tested only in local runs, and the documentation distinguishes supported from tested Python releases. (#124)
- Consolidated the workspace tests from 516 to 509 by removing cases that only showed native Git behavior, such as a submodule URL override, a linked work tree, and branch switching, and by merging cases that shared a fixture; every Workspace safety and evidence check keeps its coverage. (#124)
- Consolidated the workspace tests from 541 to 516 by removing cases that repeated a failure already tested at a lower level or only showed Git's own behavior, and documented which Git behavior the suite tests; the safety and evidence checks keep their coverage. (#116)
- Documented that GitHub-generated source archives of a release contain only the host repository and no submodule content; clone the tag and run `git submodule update --init` to get the pinned repositories. (#116)
- Documented how to move initialized submodules to new pins after a pull without detaching a development branch, that only a fresh clone runs `git submodule update` without paths, how to clone a later submodule over SSH or restore SSH URLs without moving the others, and that no Workspace tool updates a submodule. (#116)
- Documented the temporary `develop` branch of the 0.2 migration and that releases are published only from `main`. (#116)
- Changed the version of the provenance, Core smoke, aggregated report, and release snapshot formats to 2, which name the existing scenario `existing`; tools reject version 1 evidence. (#114)
- Renamed the `sibling` checkout scenario to `existing`, which verifies the initialized submodules and never initializes or changes one, including the `core-smoke` input of the Full integration workflow and the `full-existing` release job. (#114)
- Changed Full integration and the release snapshot to read the pins from `.gitmodules` and the Gitlinks of `HEAD`, and to fail for a staged Gitlink change that `git status` hides. (#114)
- Changed every managed repository to a Git submodule under `repos/` with `ignore = all`, pinned by its Gitlink, and pointed the VS Code workspace roots at `repos/`. (#112)
- Sorted all VS Code workspace folders by display name, ignoring case. (#108)

### Added

- Added `scripts/check_layout.py` and the `check-layout` pre-commit hook, which validate `.gitmodules`, the Gitlinks, and the editor workspace from the index or a commit, and a guide to migrating from 0.1. (#113)
- Added Corpus, Probe, and TestLab as managed repositories and included their pinned revisions in Full integration reports and release snapshots. (#108)
- Documented how to prepare, publish, verify and retry a Workspace release, rehearse with the published v0.1.0 evidence, and close the milestone. (#100)

## [0.1.0] - 2026-12-11

### Changed

- Promoted OpenTLV Workspace `0.1.0-rc.1` to the first stable release. (#99)

### Added

- Added GitHub provenance attestations for both verified release snapshots before publication, and documented how to verify the signed tag, release notes, Actions artifacts, and public source ZIP independently. (#99)

## [0.1.0-rc.1] - 2026-12-11

### Removed

- Removed the duplicate `Main` workflow. Use `Tests` for post-merge and manual validation of the inventory and workspace test suite. (#89)
- Removed the `verify_checkout` and `path_redactor` wrappers, `Selection.valid`, and `IntegrationPlan.transport` from the workspace scripts package; call `verify` and `make_redactor` directly. (#87)
- Removed the unused `load_inventory`, `load_manifest`, `InventoryError`, and `ManifestError` helpers from the workspace scripts package; use `read_inventory` and `read_manifest`, which return the diagnostics instead of raising. (#86)

### Changed

- Full integration artifacts are now named `full-integration-<core-smoke>-<runner image>`, so one workflow run can call Full integration for both Core smoke scenarios. (#97)
- Corrected stale statements in the contributor documentation, such as the test count, the pinned actions, and the test fixture layout, and replaced repeated setup instructions with links to the development guide. (#90)
- `ScenarioResult` and `SmokeResult` now share the `RunResult` base class, whose `evidence` property returns only accepted reports, and `python -m tests.test_support` now runs every report format test. (#88)
- Recorded the first hosted Full integration runs: the Core smoke passed with GCC 13 on Ubuntu 24.04 and MSVC v143 on Windows Server 2022, and a run with missing reports failed the `full-integration` check. The CI guide now states that macOS gets checkout provenance only. (#75)
- The pre-commit hooks no longer run the workspace tests, so a commit that changes Python takes seconds instead of minutes. Run the tests with `python scripts/run_tests.py`; the required `tests` check still runs them on every pull request. (#81)
- Pull requests to `main` now merge only when the `quality`, `tests`, and `workflow-analyzers` checks and CodeQL pass on a branch that is up to date with `main`. (#54)
- The workspace tests now disable automatic Git maintenance, so a background maintenance run after a fixture commit can no longer fail a test that checks a checkout for changes. (#52)
- The workspace tests now ignore the contributor's Git configuration, credentials, and Git environment variables, refuse live remotes, and no longer inspect the contributor's sibling checkouts. (#43)
- Recorded the active `main` ruleset, the signed merge history, and enabled private vulnerability reporting in the governance record. (#1)

### Added

- Added signed Workspace tag and GitHub Release publication after the exact-commit release gate. The workflow uses the shared OpenTLV tools to validate the candidate's changelog version, prepare notes, verify the approved signer, and retry publication safely. (#98)
- Added the `Release` workflow. Its read-only `release-gate` check accepts a candidate on `main` only with passed Full integration evidence of exactly that commit on every platform, and writes one release snapshot per run. (#97)
- Added `scripts/release_snapshot.py`, which writes and verifies a deterministic release snapshot that binds a Workspace candidate commit to its reviewed pins and to passed Full integration reports of that commit. Tampered pins, another revision, and malformed or ambiguous evidence are rejected. (#96)
- Added the manually started `Full integration` workflow, which runs full integration of the reviewed pins on Linux, Windows, and macOS, with the Core smoke on Linux and Windows, uploads every report also after a failure, and fails the `full-integration` check unless every platform passes. `scripts/checkout_pinned_siblings.py` creates the sibling checkouts at the pinned revisions, so a maintainer can reproduce a run from a fresh clone. (#75)
- `scripts/run_full_integration.py` now writes `full-integration.json`, an aggregated report with the workspace revision, the outcome, exit status, and duration of each run, the pinned and actual revision and coverage of each repository, and every problem. `--core-smoke` also runs the Core smoke and gives Core runtime coverage only when it passes; an unavailable or untrustworthy smoke fails the run. (#74)
- `scripts/run_full_integration.py` now states the coverage of each pinned repository. The community repository `github.com/OpenTLV/.github` is verified as checkout provenance only and nothing from it is ever run, Core gets runtime coverage only from a passed Core smoke, and a repository without a known runtime contract fails the run. (#73)
- Added `scripts/run_core_smoke.py`, which builds and installs the pinned Core revision, builds its examples against the installed package, and checks their documented output, using only the commands that the Core README documents. It writes a report that never counts a smoke without CMake as passed, and it never changes the Core checkout. (#72)
- Added `scripts/run_full_integration.py`, which checks the sibling and the remote pinned integration scenarios in one run and keeps a provenance report for each. It fails unless both scenarios pass, and also when a report is missing, stale, or incomplete, or contradicts its own checks, its exit status, the manifest, or the other scenario. (#71)
- Documented the platform limitations of pinned integration and recorded a passing run of the hosted test matrix. Every provenance report in the tests is now checked against its documented format. (#65)
- Added `scripts/check_integration.py`, which verifies the checkouts of either pinned integration scenario and writes a JSON provenance report with the workspace revision, the pinned and actual revision of each repository, and the outcome of each check. A run that cannot verify the workspace or a checkout still writes its report and exits with a non-zero status. (#64)
- Pinned integration now uses a checkout only if its `origin` identifies the repository, it is at the pinned commit, and it has no uncommitted changes or untracked files, in both checkout scenarios. A checkout that fails is reported and never changed. (#63)
- Pinned integration can now take its checkouts from the existing sibling checkouts, which it only inspects and never changes, or check out the pinned commits into a temporary directory that is removed afterwards. (#62)
- Added `integration.toml`, which pins each managed repository to a reviewed commit for pinned integration. `scripts/check_inventory.py` rejects branch or tag names, abbreviated or malformed SHAs, and pins that do not match the inventory, and the review procedure for changing a pin is documented. (#61)
- Added monthly Dependabot updates for the pinned GitHub Actions and Python tools, documented how to review them without weakening the hash-locked requirements, and recorded the CodeQL and repository security settings in the governance record. (#53)
- Added the `Workflow analyzers` workflow, which checks every GitHub Actions workflow with pinned actionlint and zizmor releases and fails the `workflow-analyzers` check on any error or finding. (#52)
- Added the `Tests` workflow, which runs the inventory check and the offline workspace tests on Windows, Linux, and macOS with CPython 3.11 to 3.15, and `scripts/run_tests.py`, which fails when a test is skipped for an unexpected reason. (#51)
- Added GitHub Actions workflows: `PR` runs every quality check on pull requests, and `Main` runs the inventory check and the offline workspace tests after each merge to `main`. (#50)
- Documented how to run and write the workspace tests, the fixture conventions, the coverage each change must include, and the integration tests that the pinned repository integration work owns. (#45)
- Documented the platform assumptions and expected skips of the workspace tests, and recorded the Windows and Linux Python versions they were validated on. (#44)
- Added a bootstrap guide that covers prerequisites, choosing HTTPS or SSH, what bootstrap never changes, and how to recover from conflicts and failed clones without deleting data. (#35)
- `scripts/bootstrap.py` now clones the missing managed repositories, skips valid checkouts, and reports a result for each repository with a non-zero exit status on conflicts or failed clones. `--dry-run` reports without cloning. (#34)
- Added safe cloning of missing managed repositories with inventory-derived HTTPS or SSH URLs. Clones never overwrite existing paths, are verified against the inventory, and leave data from failed clones in place. (#33)
- `scripts/bootstrap.py` inspects existing managed checkouts without changing them and reports conflicts, such as unrelated directories or mismatched `origin` remotes, with non-destructive fixes. (#32)
- Added remote identity parsing for HTTPS, SSH, and SCP-style remotes, so equivalent forms match the inventory and diagnostics never show credentials. (#31)
- Added `scripts/bootstrap.py`, which resolves the managed sibling checkouts, Git, and remote URLs from the inventory and reports problems before changing any files. (#30)
- Documented the sibling checkout layout, how to clone the managed repositories and open the editor workspace, and how to change the inventory. (#25)
- Added `scripts/check_inventory.py` and pre-commit hooks that validate `repositories.toml` and check that `opentlv.code-workspace` lists the required roots. (#24)
- Added `opentlv.code-workspace`, a portable multi-root VS Code workspace for the host and managed sibling repositories. (#23)
- Added `repositories.toml`, the authoritative inventory of the managed sibling repositories and their checkout directories. (#22)
- Added a development guide, linked from the README, that covers clean checkout setup on Linux, macOS, and Windows, the local quality checks, and the steps for preparing a change. (#16)
- Added SPDX copyright and license metadata to every file, following REUSE 3.3, with a `reuse lint` pre-commit check. (#15)
- Added hash-locked contributor tools and pre-commit checks for file size, merge conflicts, private keys, whitespace, line endings, JSON, TOML, YAML, Markdown, and Python, with commands for local and CI use. (#14)
- Added repository-wide editor settings, LF line-ending normalization with binary file handling, and ignore rules for local environments, caches, and reports. (#13)
- Documented the repository layout, the Python 3.11 minimum for workspace scripts and contributor tooling, and clean checkout setup that separates runtime from contributor dependencies. (#12)
- Documented how to contribute, report vulnerabilities privately, and merge changes under the repository's governance settings. (#1)

[Unreleased]: https://github.com/OpenTLV/opentlv-workspace/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/OpenTLV/opentlv-workspace/compare/v0.1.0-rc.1...v0.1.0
[0.1.0-rc.1]: https://github.com/OpenTLV/opentlv-workspace/releases/tag/v0.1.0-rc.1
