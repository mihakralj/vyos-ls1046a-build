# Security Policy

## Supported releases

Security fixes target the latest published VyOS Frontier image in each channel:

| Channel | Supported image |
| --- | --- |
| rolling | Latest published rolling image, released from `main` |
| trixie | Latest published trixie image |

Older images do not have a separate security-backport commitment. Upgrade to
the latest image for your channel. Development builds are not qualified
releases.

This is an independent community project, not a security-support service from
Mono, NXP, or upstream VyOS.

## Reporting a vulnerability

Use GitHub's [private vulnerability reporting form](https://github.com/hw-offload/vyos-ls1046a-build/security/advisories/new).
Do not disclose vulnerabilities, credentials, or sensitive router
configuration in public issues, pull requests, or Discord.

Include:

- The affected image version, channel, and hardware.
- The affected component and security impact.
- Minimal reproduction steps and any required configuration.
- Sanitized logs or a proposed fix, if available.

Remove private keys, passwords, tokens, and identifying network information
from reports. Do not test against systems you do not own or have permission
to assess.

Report vulnerabilities in this repository's integration, patches, build
pipeline, or published images here. For an upstream-only issue, also follow
the affected upstream project's private reporting policy; do not disclose it
publicly while coordination is in progress.

## Response and disclosure

This is a volunteer project, but reports get these targets:

- Acknowledgement within 14 days of the report.
- An initial assessment (accepted, needs information, or out of scope) within
  30 days.
- A fixed image, or a published mitigation, within 60 days of the
  assessment for an accepted vulnerability of medium severity or higher.

Coordinate public disclosure with the maintainers through the private report
so affected users can receive a fix or mitigation first. The default embargo
ends when a fixed image is published, or after 90 days, whichever comes first.

Fixed vulnerabilities are published as
[GitHub Security Advisories](https://github.com/hw-offload/vyos-ls1046a-build/security/advisories)
(with a CVE when one applies) and mentioned in the release notes of the image
that fixes them. Reporters are credited in the advisory unless they ask to stay
anonymous.

## Scanner findings

CI runs CodeQL, Semgrep, Gitleaks, zizmor, ShellCheck, Ruff, and SonarQube
Cloud before every ISO build and on every push to `main`. Dependabot and OpenSSF
Scorecard monitor dependencies. New static-analysis findings must be fixed before merging, unless
they are verified false positives that are suppressed with a written reason
(see [CONTRIBUTING.md](CONTRIBUTING.md)). A known vulnerability of high or
critical severity in a dependency this repository pins must be fixed, or
documented as not exploitable in the image, before the next release.
