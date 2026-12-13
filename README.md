<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# OpenTLV Workspace

OpenTLV Workspace will provide a shared development environment for OpenTLV
repositories. This repository is being set up. Each managed repository is a
Git submodule under `repos/`, declared in `.gitmodules` and pinned to a
reviewed commit by its Gitlink, and `opentlv.code-workspace` opens them
together in VS Code. `scripts/check_layout.py` validates the
[submodule layout](docs/layout.md#submodule-layout) and the editor
workspace, and `scripts/check_integration.py` verifies the checkouts at the
pinned revisions and writes a provenance report.
`scripts/run_full_integration.py` runs that check for both checkout
scenarios, fails unless both pass with consistent reports, states the
coverage of each repository, can run the Core smoke as well, and writes an
aggregated report of the outcomes, coverage, and durations.
`scripts/run_core_smoke.py` builds, installs, and runs the examples of the
pinned Core revision with the commands that its README documents. The
manually started [Full integration workflow](docs/ci.md#full-integration)
runs full integration on hosted Linux, Windows, and macOS runners.
`scripts/release_snapshot.py` writes and verifies the release snapshot
that binds a release candidate commit to its pins and to passed Full
integration reports of that commit. The [release gate](docs/ci.md#release-gate)
of the Release workflow runs Full integration of a dispatched candidate on
`main` and, with `scripts/release_gate.py`, accepts it only with complete
evidence of exactly that commit. The [maintainer release procedure](docs/releasing.md)
covers candidate review, publication, retries and independent verification.
[Pinned integration](docs/integration.md) defines the pins, the checkout
scenarios, and every report.

To set up the workspace, clone this repository and initialize the
submodules:

```sh
git clone https://github.com/OpenTLV/opentlv-workspace.git
cd opentlv-workspace
git submodule update --init
```

The source archives of a GitHub Release, and other archives that
GitHub generates, contain only this repository and none of the submodule
content, so clone the repository instead of downloading an archive. The
[development guide](docs/development.md#set-up-the-submodules)
explains how to use SSH, how to work inside a submodule, and how to move
the submodules to new pins without losing local work. The
[repository layout and Python support](docs/layout.md) document defines
where workspace files belong, who owns `.gitmodules` and each submodule,
which Python versions are supported, and which dependencies the scripts and
contributor tools may use. Workspace 0.2 replaced the sibling checkouts of
0.1; see the [migration guide](docs/migration-0.2.md).

## Development

The [development guide](docs/development.md) describes how to set up a clean
checkout, install the pinned contributor tools, and run the local quality
checks. [Contributor tooling](docs/tooling.md) lists every check and how to
update the tool pins.

## Contributing

For a bug, proposal, or maintenance task, start with the
[issue chooser](https://github.com/OpenTLV/opentlv-workspace/issues/new/choose).
Follow the shared [contribution guidelines] for branch names, commit messages,
pull requests, labels, and changelog entries. The [code of conduct] applies
to project discussions and reviews.

For usage questions, consult the [support guide].
Report a suspected vulnerability privately through the [security policy].

The [repository governance record](docs/governance.md) describes how changes
reach `main` and which GitHub settings maintainers have verified.
Notable changes are listed in the [changelog](CHANGELOG.md).

## License

OpenTLV Workspace is distributed under the [MIT License](LICENSE). Each
file carries SPDX copyright and license metadata, as described in
[licensing metadata](docs/licensing.md).

[contribution guidelines]: https://github.com/OpenTLV/.github/blob/main/CONTRIBUTING.md
[code of conduct]: https://github.com/OpenTLV/.github/blob/main/CODE_OF_CONDUCT.md
[support guide]: https://github.com/OpenTLV/.github/blob/main/SUPPORT.md
[security policy]: https://github.com/OpenTLV/opentlv-workspace/security/policy
