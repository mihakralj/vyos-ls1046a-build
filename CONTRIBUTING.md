<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- SPDX-FileCopyrightText: 2026 Miha Kralj -->

# Contributing

Before contributing, check the relevant file's license and preserve existing
copyright and attribution notices. A file's directory does not necessarily
determine its license. For uncertain provenance or license compatibility, raise
the question before submitting the change.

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
