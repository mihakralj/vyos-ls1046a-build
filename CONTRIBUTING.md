<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: 2026 Miha Kralj -->

# Contributing

Contributions are accepted under the license of the file they change. New
project-owned files and changes to files with no SPDX identifier are licensed
under `GPL-2.0-or-later`, the project license (see [LICENSING.md](LICENSING.md)).
New kernel files use `GPL-2.0-only`, following the Linux kernel rules.

Before contributing, check the relevant file's license and preserve existing
copyright and attribution notices. A file's directory does not necessarily
determine its license. For uncertain provenance or license compatibility, raise
the question before submitting the change.

## Getting the software and giving feedback

- Download signed images from
  [GitHub Releases](https://github.com/hw-offload/vyos-ls1046a-build/releases)
  and install them with [INSTALL.md](INSTALL.md).
- Report bugs and request features in
  [GitHub Issues](https://github.com/hw-offload/vyos-ls1046a-build/issues).
  Include the image name (`show version`), channel, board, steps to reproduce,
  and sanitized logs. Issues are public and searchable.
- Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md),
  never in a public issue.
- General discussion happens in issues and on the
  [Discord server](https://discord.gg/QvbbwX3a6Y).
- Participation follows the [Code of Conduct](CODE_OF_CONDUCT.md). Roles,
  decision making, and access rules are in [GOVERNANCE.md](GOVERNANCE.md).

## Submitting changes

Changes are submitted as GitHub pull requests from a fork:

- Target `rolling` (Debian 12 channel and default development branch). Target
  `trixie` only for a change specific to the Debian 13 channel; a change that
  applies to both channels goes to `rolling` first and is carried to `trixie`
  by a maintainer.
- Do not target `main`. It only receives qualified `rolling` builds.
- Keep one logical change per pull request. The commit message states why the
  change is needed, not only what changed.
- Every commit carries a `Signed-off-by` trailer (see below).
- A maintainer reviews the change and the CI results before merging.

## Requirements for acceptable contributions

- Shell scripts pass [ShellCheck](https://www.shellcheck.net/), Python passes
  [Ruff](https://docs.astral.sh/ruff/), and all code passes the repository
  [Semgrep rules](.semgrep/). `bin/verify-assembled.sh` runs these checks; CI
  runs it before every build and on every push to `main`, and the results
  appear in GitHub Code Scanning. New findings must be fixed, not suppressed,
  unless they are verified false positives with a written reason.
- Kernel changes are patches applied with `git apply --3way` or count-gated
  fixups (`bin/kernel-fixups/mutate.py`). `bin/test-fixups.sh` and
  `bin/kernel-roundtrip.sh verify` must pass, and the kernel must build without
  new warnings. Do not use `patch -p1` or `sed -i` on kernel C, and delete dead
  code instead of disabling it with `if (0)`.
- VyOS CLI changes are `data/vyos-1x-NNN-*.patch` files that apply with
  `git apply --3way --check` to the upstream `vyos-1x` revision used by the build.
- New files carry an SPDX license identifier (`GPL-2.0-or-later`, or
  `GPL-2.0-only` for kernel files) and a copyright notice.
- Never commit secrets, private keys, passwords, or private network addresses.

## Tests

New functionality and bug fixes must include an automated test that fails
without the change: a host test in [tests/](tests/), a KUnit case, a static
assertion, or a fixup count assertion. Changes that only affect hardware
behavior must include the command and output of a reproduction on the board.
Documentation-only changes and pure refactors are exempt.

Run the host test suite from the repository root:

```sh
python3 -m venv tests/.venv
tests/.venv/bin/python -m pip install -r tests/requirements.txt
cd tests && FDO_INCLUDE_NON_FDO=1 .venv/bin/python -m pytest -m host
```

Hardware tests and the test rig are described in
[tests/testing.md](tests/testing.md).

## Developer Certificate of Origin

By adding a `Signed-off-by` trailer, the signer certifies the
[Developer Certificate of Origin 1.1](https://developercertificate.org/).
Use your name and email address, for example with `git commit -s`. Each person
who needs to certify their part of a contribution should add their own sign-off.

The DCO pull-request check requires each commit to have a sign-off matching
its Git author or committer. It checks trailer syntax and matching metadata, not
the signer's identity, ownership, or the truth of the certification. No bot
accounts are automatically exempt. For an imported commit without a matching
sign-off, an integrator who can truthfully make the DCO certification can
cherry-pick it with `git cherry-pick -s`, preserving the original authorship
and notices. An unsigned bot change can similarly be incorporated by a
maintainer in a signed commit, retaining any required attribution.

The GitHub API exposes at most 250 commits through the pull-request commit
endpoint; split larger pull requests. The check fails if the commit list is
incomplete or the pull request changes while it is being checked; rerun it
against the current head.

The workflow runs against the trusted base branch and does not execute
pull-request code. Repository administrators must enable the `DCO sign-off`
required status check in branch protection or rulesets after the workflow is
available on the target branch. Until then, a failing check does not by itself
prevent a merge. Existing history is not retroactively certified.
