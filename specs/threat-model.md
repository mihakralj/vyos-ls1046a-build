<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: 2026 Miha Kralj -->

# Threat model and security assurance case

This document covers threats to the VyOS Frontier build pipeline, its release
artifacts, and the software this repository adds to a VyOS image. It explains
why the project's design, process, and tooling address them, and lists the risks
that remain. Upstream VyOS, Debian, and NXP components are in scope only where
this repository builds, patches, or distributes them.

Review this document when a trust boundary changes, for example a new release
channel, signing key, CI runner, external service, or network-facing
component, and at least once a year.

## Assets

| Asset | Why it matters |
|---|---|
| Release ISOs and their update feeds (`version.json`, `version-trixie.json`) | Routers install them unattended, often with only serial access for recovery |
| Release signing key (minisign `982AD6F93125C828`) | Its signature is what proves an ISO came from this project |
| Kernel module signing key (`MOK.key`) | The kernel loads only modules signed by it (`CONFIG_MODULE_SIG_FORCE=y`) |
| Source, patch stack, and pinned upstream revisions | Define what goes into every image |
| CI secrets and the self-hosted ARM64 runner | Have access to the signing keys during the build |
| Router configuration and traffic on deployed devices | What users ultimately protect |

## Actors

- Maintainers and collaborators listed in [GOVERNANCE.md](../GOVERNANCE.md).
- External contributors who submit pull requests from forks.
- Upstream projects: VyOS (`vyos-build`, `vyos-1x`), Debian mirrors, the
  Linux kernel, NXP firmware, and GitHub Actions.
- Operators who download images and install them on boards.
- Network attackers on the path to GitHub or on a router's networks.

## Trust boundaries and data flow

```mermaid
flowchart LR
    contributor[External contributor] -->|pull request, DCO check only| repo[(GitHub repository)]
    maintainer[Maintainer] -->|push, workflow_dispatch| repo
    upstream[Upstream sources: vyos-build, vyos-1x, Debian, kernel, NXP] -->|pinned revisions over HTTPS| runner
    repo -->|workflow_dispatch only| runner[Self-hosted ARM64 runner]
    secrets[(Actions secrets: minisign, MOK)] --> runner
    runner -->|ISO, manifest, minisig| publish[Publish job on GitHub-hosted runner]
    publish -->|SBOM and provenance attestation| releases[(GitHub Releases and update feeds)]
    releases -->|HTTPS, minisign verification| router[Router running VyOS Frontier]
    lan[Router networks] -->|management and dataplane traffic| router
```

Pull requests never run on the self-hosted runner and never receive secrets.
The only workflow that pull requests trigger, `dco.yml`, uses
`pull_request_target` with a read-only token, and it checks out only the trusted
base branch.

## Threats and mitigations

| Threat | Mitigations |
|---|---|
| Malicious pull request steals CI secrets or poisons a build | Builds start only via `workflow_dispatch` by a maintainer. Pull requests run only the read-only DCO check against base-branch code. A maintainer reviews external pull requests before merging them. |
| Compromised or mutable GitHub Action | Every action is pinned by commit SHA. Dependabot proposes updates after a 7-day cooldown. zizmor and Scorecard audit the workflows. |
| Compromised Python tooling in CI | Tooling installs from hash-pinned lock files in `.github/requirements/` with `--require-hashes`. |
| Tampered upstream source or package | Upstream sources are fetched over HTTPS. `trixie` builds from the pins in `versions.lock`; `rolling` follows upstream VyOS rolling by design. Each signed release manifest records the exact input revisions and package versions. Debian packages are verified by APT's signed repository metadata. |
| Stolen or misused signing key | The keys exist only as Actions secrets and are exposed only to the ISO build job. Workflows use least-privilege `permissions`. Rotation is described in [GOVERNANCE.md](../GOVERNANCE.md#secrets-and-credentials). |
| Tampered ISO in transit or on the mirror | Releases are served over HTTPS. The ISO and manifest are minisign-signed, `add system image` verifies the signature, and a SHA-256 sidecar, an SPDX SBOM, and a GitHub build-provenance attestation are published with every release. |
| Secret committed to the repository | Gitleaks runs in CI, and GitHub secret scanning with push protection is enabled. |
| Unsafe C in the patch stack and FDO kernel modules | Patches must pass the fixup count gates and build without new warnings. KUnit and KASAN debug images cover kernel code. CodeQL, Semgrep, and SonarQube Cloud analyse the tree. The kernel accepts only signed modules. |
| Unprivileged local user or remote packet reaches FDO control | Every FDO generic-netlink operation requires `CAP_NET_ADMIN` (`GENL_ADMIN_PERM`). FDO receives flows through the kernel's netfilter flowtable offload, so only connections the firewall has already added to a flowtable are offloaded. |
| Unauthorized management access on a deployed router | VyOS controls SSH, the HTTPS API, and authentication. The optional MCP endpoint stays disabled until it is configured. |

## Residual risks

- Factory configuration profiles intentionally enroll the public
  `vanityssh@vyos` SSH key, whose private key is published (see
  [INSTALL.md](../INSTALL.md#ssh-access)). A router running a factory profile
  must be kept on an isolated management network until the operator replaces
  that key.
- U-Boot loads the kernel, initrd, and device tree without verifying them (see
  [pq7-boot-chain-signing-roadmap.md](pq7-boot-chain-signing-roadmap.md)).
  Anyone with physical or root access can replace the boot files.
- Release builds rely on a single self-hosted runner and a single maintainer
  who holds the signing keys. A compromised maintainer account or runner
  compromises releases. Required two-factor authentication and
  provenance attestations reduce, but do not remove, this risk.
- Builds are not bit-for-bit reproducible, so a third party cannot
  independently rebuild an ISO and compare it with the published one.
- NXP firmware and FMan microcode are binary blobs whose behaviour can only be
  checked on live hardware.
