<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: 2026 Miha Kralj -->

# Governance

VyOS Frontier is a maintainer-led community project. It is not affiliated with
VyOS Networks, NXP, or Mono. This document describes who can change what,
how decisions are made, and how the project continues if a maintainer becomes
unavailable.

## Roles and responsibilities

| Role | Members | Access | Responsibilities |
|---|---|---|---|
| Lead maintainer | [@mihakralj](https://github.com/mihakralj) | GitHub `admin` | Sets technical direction; merges into `main`; dispatches and publishes releases; manages repository settings, rulesets, Actions secrets, signing keys, and the self-hosted build runner; handles private vulnerability reports and Code of Conduct reports. |
| Collaborator | [@Daegara](https://github.com/Daegara), [@HAHermsen](https://github.com/HAHermsen) | GitHub `write` | Reviews pull requests, triages issues, and may push to `rolling` and `trixie`. Cannot change settings, secrets, or rulesets. Does not push to `main`: changes reach `main` only through the lead maintainer's promotion. |
| Contributor | Anyone | Fork and pull request | Proposes changes under [CONTRIBUTING.md](CONTRIBUTING.md) with a DCO sign-off. |

All participants follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Members with access to sensitive resources

| Resource | Who has access |
|---|---|
| Repository administration, rulesets, branch and tag protection | Lead maintainer |
| GitHub Actions secrets (`MINISIGN_PRIVATE_KEY`, `MOK_KEY`, `AZURE_CREDENTIALS`, `RUNNER_PAT`, scanner and Discord tokens) | Lead maintainer |
| Release signing key (minisign key ID `982AD6F93125C828`) and kernel module signing key (`MOK.key`) | Lead maintainer |
| Self-hosted ARM64 build runner and its Azure VM | Lead maintainer |
| Publishing to `main`, GitHub Releases, and the update feeds (`version.json`, `version-trixie.json`) | Lead maintainer, and CI through the release workflow |
| Push to `rolling` and `trixie` | Lead maintainer and collaborators |

## Decision making

Technical discussion happens in public GitHub issues, pull requests, and on the
[Discord server](https://discord.gg/QvbbwX3a6Y). The lead maintainer makes the
final decision when there is no consensus and records the reasoning in the
issue, pull request, or commit message. Design rules live in [specs/](specs/);
the roadmap and live task list is
[plans/FDO-MASTER-PLAN.md](plans/FDO-MASTER-PLAN.md).

## Granting and removing access

- New collaborators start with the lowest GitHub role needed (`read` or
  `triage`). GitHub does not grant repository access by default; every
  permission is assigned manually by the lead maintainer.
- `write` access is granted only after the lead maintainer has reviewed the
  person's history of accepted contributions to this project and confirmed that
  their GitHub account uses two-factor authentication.
- `admin` access, Actions secrets, signing keys, and the build runner stay with
  the lead maintainer unless this document is updated to name another person.
- Access that is no longer needed, or that belongs to an inactive account, is
  removed. A suspected credential compromise is handled as a security incident
  under [SECURITY.md](SECURITY.md): revoke, rotate, then review.

## Secrets and credentials

- Secrets live only in GitHub Actions encrypted secrets or offline with the
  lead maintainer. They are never committed. Gitleaks runs in CI, and GitHub
  secret scanning with push protection is enabled.
- Workflows declare least-privilege `permissions`, and only the ISO build job
  receives the signing secrets.
- A secret is rotated after suspected exposure, when someone with access to it
  leaves the project, and when its provider requires rotation. Rotating the
  minisign key means publishing the new public key in
  [data/vyos-ls1046a.minisign.pub](data/vyos-ls1046a.minisign.pub) and
  [README.md](README.md) together with the first release signed by it.

## Continuity

The source code, history, issues, and release artifacts are public, and the
GPL lets anyone continue the project from a fork. To keep interruptions short
if the lead maintainer becomes unavailable:

- Collaborators keep `write` access and can continue development on `rolling`
  and `trixie`.
- The lead maintainer designates a GitHub account successor, who can take over
  repository administration.
- Building and releasing needs only this repository, a GitHub-hosted or
  self-hosted ARM64 runner, and a signing key. A successor who cannot recover
  the existing keys creates new keys and announces the new minisign public key
  through this repository and the release notes.
