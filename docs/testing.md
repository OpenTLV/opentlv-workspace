<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Workspace tests across platforms

This document records which platform assumptions the workspace tests make,
why some tests are skipped on some platforms, and on which platforms and
Python versions the suite has been run. It covers only the tests under
`tests/`. Managed repositories have their own test suites, which the
workspace never runs.

The [development guide](development.md#run-the-local-checks) describes the
everyday local checks. The supported Python versions are defined in
[Python support](layout.md#python-support).

## Running the suite

The tests use only the standard library `unittest` module and need no
virtual environment. From the repository root, run:

```sh
python -m unittest discover --start-directory tests --top-level-directory .
```

Add `-v` to list every test with its result and skip reason. To run the
suite with a specific interpreter, call it directly:

| Platform | Example |
| --- | --- |
| Windows | `py -3.11 -m unittest discover --start-directory tests --top-level-directory . -v` |
| Linux and macOS | `python3.11 -m unittest discover --start-directory tests --top-level-directory . -v` |

A successful run ends with `OK`, followed by the number of skipped tests,
for example `OK (skipped=5)`. Compare the skipped tests with the
[expected skips](#expected-skips). Any other skip means that a prerequisite
is missing.

## Prerequisites

- A supported CPython release.
- Git on `PATH`. The tests that run Git are skipped with the reason
  `Git is not installed` if `git` cannot be found, so a run without Git
  passes but checks much less. Install Git before recording a validation.
- No network access. The tests create every repository and remote in a
  temporary directory, ignore the contributor's Git configuration and
  `GIT_*` variables, and refuse remotes other than local paths. See
  [run the local checks](development.md#run-the-local-checks).

## Platform assumptions

The tests and the code under test handle these platform differences:

| Area | Behavior | Where it is tested |
| --- | --- | --- |
| Git executable name | `git.exe` on Windows, `git` elsewhere | `test_git.py`, with every platform name |
| `PATH` entries | Windows strips surrounding double quotes from an entry. Elsewhere a quoted entry is not an absolute directory and is ignored | `test_git.py`, one test per platform |
| Execute permission | Linux and macOS require the execute bit. Windows has none, so any regular file named `git.exe` qualifies | `test_git.py`, on Linux and macOS only |
| Symbolic links | A checkout path that is a symbolic link is reported as an alias | `test_checkouts.py`. On Windows the test runs only if the account may create symbolic links |
| Junctions | A Windows directory junction is reported as an alias | `test_checkouts.py`, on Windows only |
| Case-insensitive file systems | A checkout whose name differs from the inventory only in case is reported as a conflict where the file system finds it, and as missing where it does not | `test_checkouts.py` checks whichever applies. The default file systems of Windows and macOS are case-insensitive; Linux file systems are usually case-sensitive |
| Temporary directory aliases | On macOS, the temporary directory is under `/var`, a symbolic link to `/private/var`. Tests resolve their temporary directory before use, so it is not mistaken for an alias | Every test that inspects checkouts |
| Line endings and encoding | Fixtures are written as UTF-8 with LF line endings, and Git output is read as UTF-8 | `tests/support.py` |
| Fake SSH command and Git hook | Both run through Git, which on Windows uses its bundled shell, so the same fixtures work on every platform | `test_bootstrap.py`, `test_support.py` |

## Expected skips

A test is skipped only for the reasons below. The reason in the table is
the one `unittest -v` prints.

| Test | Skipped on | Reason |
| --- | --- | --- |
| `test_checkouts.InspectCheckoutTest.test_junction` | Linux, macOS | `junctions exist only on Windows` |
| `test_git.FindGitTest.test_quoted_path_entry_on_windows` | Linux, macOS | `PATH quoting is Windows only` |
| `test_git.FindGitTest.test_quoted_path_entry_is_not_absolute_elsewhere` | Windows | `Windows strips quotes from PATH` |
| `test_git.FindGitTest.test_skips_file_without_execute_permission` | Windows | `Windows has no execute permission bit` |
| `test_git.FindGitTest.test_explicit_path_without_execute_permission` | Windows | `Windows has no execute permission bit` |
| `test_checkouts.InspectCheckoutTest.test_symbolic_link` | Windows without the symbolic link privilege | `cannot create symbolic links: ...` |
| `test_checkouts.InspectCheckoutTest.test_dangling_symbolic_link` | Windows without the symbolic link privilege | `cannot create symbolic links: ...` |
| Every test that runs Git | Any platform without Git | `Git is not installed` |

Windows grants the symbolic link privilege to administrators and, with
[Developer Mode] enabled, to every account. Without it, both symbolic link
tests are skipped, so a typical Windows run reports five skips and a Linux
run reports two.

## Validation record

Each run used the command from [running the suite](#running-the-suite) with
`-v`, offline, from a clean checkout that contains this document.
The suite has 193 tests.

| Date | Platform | Python | Git | Result |
| --- | --- | --- | --- | --- |
| 2026-12-03 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.1 | 193 passed, 5 skipped as expected |
| 2026-12-03 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.14.10 | 2.56.1.windows.1 | 193 passed, 5 skipped as expected |
| 2026-12-03 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.15.2 | 2.56.1.windows.1 | 193 passed, 5 skipped as expected |
| 2026-12-03 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.11.18 | 2.53.0 | 193 passed, 2 skipped as expected |
| 2026-12-03 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 193 passed, 2 skipped as expected |

The Windows runs had no symbolic link privilege, so the symbolic link
tests ran only on Linux. On Linux the checkout was on the Windows drive and
the test fixtures in the Linux temporary directory `/tmp`, a tmpfs.

### Not yet verified

These combinations have not been run. They are expected to work, because
the code uses only the standard library and handles the differences above,
but they are not validated:

| Combination | Gap | Follow-up |
| --- | --- | --- |
| macOS, any supported Python | No macOS system was available. The case-insensitive file system and the `/private/var` temporary directory are handled but untested | Hosted test matrix, [#8] |
| CPython 3.12 and 3.13, any platform | Not installed on the validation systems. The oldest and newest supported releases passed | Hosted test matrix, [#8] |
| Windows with the symbolic link privilege | Symbolic link tests were skipped on Windows; junctions were tested | Hosted Windows runners run as administrators, [#8] |
| Linux natively, outside WSL | WSL 2 runs a real Linux kernel, but a native installation was not used | Hosted Linux runners, [#8] |

Until the hosted matrix exists, record a new row in the
[validation record](#validation-record) when the suite is run on another
platform or Python version, and remove the matching gap.

[Developer Mode]: https://learn.microsoft.com/windows/apps/get-started/enable-your-device-for-development
[#8]: https://github.com/OpenTLV/opentlv-workspace/issues/8
