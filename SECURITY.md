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

Use GitHub's [private vulnerability reporting form](https://github.com/mihakralj/vyos-ls1046a-build/security/advisories/new).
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

Maintainers review reports on a best-effort basis. There is no guaranteed
response or remediation deadline. Coordinate public disclosure with the
maintainers through the private report so affected users can receive a fix
or mitigation first.
