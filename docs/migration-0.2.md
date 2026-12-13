<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Migrating from 0.1 to 0.2

Workspace 0.2 manages the OpenTLV repositories as Git submodules under
`repos/` instead of sibling checkouts next to the host. This is a breaking
change. 0.2 keeps no compatibility with the 0.1 layout, files, commands, or
evidence. This guide explains what changed and how to move an existing 0.1
setup.

The published 0.1 tags and GitHub Releases stay as they are. To work with
or verify 0.1, check out the `v0.1.0` tag and follow the documents in that
tag.

## What changed

| 0.1 | 0.2 |
| --- | --- |
| Managed checkouts next to the host, `<parent>/<directory>` | Submodules inside the host, `repos/<name>` |
| `repositories.toml` lists the managed repositories | `.gitmodules` lists them; see [submodule layout](layout.md#submodule-layout) |
| `integration.toml` pins their revisions | The Gitlinks of the host commit pin them |
| `python scripts/bootstrap.py` clones the checkouts | `git submodule update --init` |
| `python scripts/checkout_pinned_siblings.py` checks out the pinned commits | `git submodule update --init`, which checks out the Gitlinks |
| `python scripts/check_inventory.py` | `python scripts/check_layout.py` |
| The `sibling` scenario | The `existing` scenario, which uses the initialized submodules |
| The `check-inventory` pre-commit hook | The `check-layout` hook, which runs on every commit |
| Editor roots `../<directory>` | Editor roots `repos/<name>` |
| Reports and snapshots of schema version `1` | Schema version `2`; see [report versioning](integration.md#report-versioning) |
| Release jobs and artifacts named `sibling` | Named `existing`, for example `snapshot-existing.json` |

`docs/bootstrap.md` and `docs/inventory.md` were removed. Their remaining
rules, such as [repository identity](layout.md#repository-identity), are in
[repository layout](layout.md).

## Move a 0.1 workspace

These steps keep every sibling checkout until you decide to remove it.

1. Push or otherwise save any work in the sibling checkouts that you want to
   keep. The workspace no longer reads them.
2. Update the host checkout to 0.2, for example with
   `git pull --no-recurse-submodules` on `main`,
   or clone it again as described in
   [set up a clean checkout](development.md#set-up-a-clean-checkout).
3. Initialize the submodules from the host checkout. To clone over SSH,
   follow [clone over SSH](development.md#clone-over-ssh) instead.

   ```sh
   git submodule update --init
   ```

4. To continue a local branch of a sibling checkout inside its submodule,
   fetch it from the sibling path. From the host checkout:

   ```sh
   git -C repos/opentlv fetch ../../../opentlv my-branch
   git -C repos/opentlv switch --create my-branch FETCH_HEAD
   ```

   The path is relative to `repos/opentlv`, so `../../../opentlv` is the
   sibling checkout next to the host.
5. Reopen `opentlv.code-workspace` in VS Code. Its roots now point into
   `repos/`.
6. Install the new pre-commit hook configuration with `pre-commit install`
   from the activated environment, and run the
   [local checks](development.md#run-the-local-checks).
7. Remove the sibling checkouts by hand once you no longer need them. No
   workspace command removes them.

## Commands and automation

Update scripts, aliases, and CI configuration that call the 0.1 commands:

- Replace the scenario argument `sibling` with `existing` in
  `scripts/check_integration.py`, `scripts/run_core_smoke.py`, and the
  `core-smoke` input of the Full integration workflow.
- The existing scenario uses only initialized submodules and never
  initializes or changes one. Initialize them first as
  [set up the submodules](development.md#set-up-the-submodules)
  describes: all of them only in a fresh clone, and later each missing
  one by its path. Move initialized submodules to new pins only as
  [synchronize the pins](development.md#synchronize-the-pins) describes.
  The remote scenario needs no initialized submodules.
- Tools that read the 0.2 reports reject reports of schema version `1`.
  Verify 0.1 evidence with the tools of the `v0.1.0` tag.
- Automation that downloads a source archive of the repository gets no
  submodule content; see
  [verify the public source ZIP](release-verification.md#verify-the-public-source-zip).
  Clone the repository and initialize the submodules instead.
- Do not add `git submodule update` or `--recurse-submodules` to
  automation that runs in a development workspace. They move initialized
  submodules to their pins and detach the branches you work on; see
  [synchronize the pins](development.md#synchronize-the-pins).
