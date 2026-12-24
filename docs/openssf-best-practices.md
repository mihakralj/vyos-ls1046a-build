<!-- SPDX-License-Identifier: GPL-2.0-or-later -->

# OpenSSF Best Practices badge: form answers

This guide explains how to fill in the [OpenSSF Best Practices](https://www.bestpractices.dev/en/projects/18501)
entry for VyOS Frontier (project 18501). Every answer below has a justification
URL you can paste into the form, and each URL points at evidence in this
repository.

The links use the `main` branch. Files added for the badge (`GOVERNANCE.md`,
`CODE_OF_CONDUCT.md`, `specs/threat-model.md`, the SECURITY.md disclosure
targets, the SBOM, and the provenance attestation) exist on `main` only after
`rolling` is merged and a release has been published. Fill in those criteria
after that.

`R` below stands for `https://github.com/mihakralj/vyos-ls1046a-build`.

## Realistic targets

| Level | Outlook | What blocks it |
|---|---|---|
| Passing | Achievable now | Nothing. Answer the form. |
| Baseline 1 | Blocked by one change | Block direct pushes to `main` (`osps_ac_03_01`). The release jobs commit the update feed to `main`, so they need a bypass first; on a personal repository that means a deploy key or moving to an organization. See [Protecting `main`](#protecting-main). |
| Baseline 2 | Blocked until Baseline 1 plus two changes | 1. A pull-request check that every promotion can pass. Today the only one is `DCO sign-off`, and `rolling` commits are not signed off. 2. That check marked required on `main` (`osps_qa_03_01`, `osps_qa_06_01`). |
| Silver | Achievable with effort | `test_statement_coverage80` (MUST) and `assurance_case`. |
| Baseline 3 | Hard | `osps_qa_07_01` needs non-author approval on every `main` change; `osps_vm_04_02` needs VEX. |
| Gold | Not realistic yet | Needs two unassociated significant contributors, two-person review, reproducible builds, and 90% statement coverage. |

## Fix these first

These answers are wrong in the current entry.

1. **Basics → License**: change `Apache-2.0` to `GPL-2.0-or-later`. Justification: `R/blob/main/LICENSE`, `R/blob/main/LICENSING.md`.
2. **Change control → `release_notes`**: change Unmet to **Met**. Justification: `R/releases`. Every release has generated notes listing the merged changes.

## Manual steps outside the form

Some answers depend on GitHub settings that cannot be changed from the
repository.

| Step | Unlocks | How |
|---|---|---|
| Dependabot alerts and security updates | `dependency_monitoring`, `osps_vm_05_*` | Already enabled. |
| Require 2FA | `require_2FA`, `osps_ac_01_01` | For a personal-account repository GitHub cannot enforce 2FA for collaborators. Confirm that @mihakralj, @Daegara and @HAHermsen have 2FA on, and say so in the justification. Moving the repository to an organization with **Require two-factor authentication** makes this enforceable. |
| Account successor | `access_continuity` | GitHub **Settings → Account → Successor settings**: name a successor for the account. |
| Protect `main` | `osps_ac_03_01` | See [Protecting `main`](#protecting-main). |
| Required check on `main` | `osps_qa_03_01`, `osps_qa_06_01` | See [Protecting `main`](#protecting-main), step 4. |
| Non-author approval | `osps_qa_07_01`, `two_person_review` | Require one approving review in the `main` ruleset. This needs a second active reviewer (@Daegara or @HAHermsen). |

## Protecting `main`

`osps_ac_03_01` requires an enforcement mechanism that prevents direct
commits to the primary branch. The "Main branch integrity" ruleset (id
`30177092`) blocks deletion and force pushes only, so anyone with write
access can still push straight to `main`. That does not meet the control.

Two automated jobs also push to `main` as `github-actions[bot]`:

- The publish job in `.github/workflows/auto-build.yml` (step "Release
  publishing: create autocommit and tag") commits `version.json` and
  `versions.lock`.
- `bin/ci-publish-release-pair.py` in the paired-promotion workflow writes
  `version.json` through the contents API.

Any rule that blocks direct pushes (**Restrict updates** or **Require a pull
request**) also blocks these jobs. A personal-account repository cannot list
the GitHub Actions app as a bypass actor: the API rejects it with "Actor
GitHub Actions integration must be part of the ruleset source or owner
organization". This is why the `update` rule was removed from the ruleset
again: it would have rejected the next `main` publish.

Do these in order:

1. **Promote through a pull request.** Stop running `git push origin main`.
   Keep the `--no-ff` merge commit and the headline subject that the release
   notes depend on:

   ```bash
   gh pr create --base main --head rolling \
     --title "Merge rolling: <headline changes>" \
     --body "$(git log --oneline --no-merges origin/main..origin/rolling | head -200)"
   gh pr merge <number> --merge --subject "Merge rolling: <headline changes>"
   ```

2. **Give the release jobs a way past the rule.** Pick one:
   - Move the repository to a GitHub organization. Then the GitHub Actions app
     can be a bypass actor with mode **Always**, and `osps_ac_03_01` is Met
     with a stated exception: "Humans can change `main` only through pull
     requests; the only direct writer is the release feed commit by
     `github-actions[bot]`."
   - Or switch both release writers to push with a deploy key, and add that
     deploy key as a bypass actor (rulesets accept `DeployKey` bypass on
     personal repositories). `ci-publish-release-pair.py` then has to use
     `git push` instead of the contents API for `main`.
3. **Then close the branch.** In **Settings → Rules → Rulesets → Main branch
   integrity**, add **Require a pull request before merging** (0 required
   approvals) and **Restrict updates**, and change the Repository admin
   bypass from **Always** to **For pull requests only**. Do this only after
   step 2, or the next `main` publish fails at the feed commit.
4. **Required check (Baseline 2).** The `DCO sign-off` check runs on every pull
   request, but most `rolling` commits have no `Signed-off-by` trailer. The
   check also refuses pull requests with more than 250 commits. Before
   requiring it:
   - Sign off every commit on `rolling` and `trixie` (`git commit -s`, or a
     `prepare-commit-msg` hook).
   - Promote while `origin/main..origin/rolling` holds fewer than 250 commits.
   - Open the next promotion pull request and confirm the check passes.
   - Only then add **Require status checks to pass → `DCO sign-off`** to
     "Main branch integrity". Do not add it to "Release branch integrity",
     because direct work happens on `rolling` and `trixie`.

   `osps_qa_06_01` also needs an automated test suite that runs before the
   change is accepted. Today `verify-assembled.yml` runs on push to `main`,
   which is after the change is accepted. Answer `osps_qa_06_01` Met only
   after a test job runs on `pull_request` to `main` and is required as
   well. Otherwise, justify it with the CI build and qualification gates that
   run on `rolling` before every promotion, and expect the reviewer to
   question it.

Check the result:

```bash
gh api repos/mihakralj/vyos-ls1046a-build/rulesets/30177092 \
  --jq '{bypass: .bypass_actors, rules: [.rules[].type]}'
gh api repos/mihakralj/vyos-ls1046a-build/rules/branches/main --jq '[.[].type]'
```

After step 3 the bypass list must show admin with `"bypass_mode": "pull_request"`.
`rules` must include `pull_request`, and after step 4, `required_status_checks`.

## Release signing tool

Releases are signed with `minisign` installed from the Debian package on the
build host (`bin/ci-install-deps.sh`, `bin/local-build.sh`). The repository
used to carry a prebuilt `bin/minisign`; it was byte-for-byte identical to
`/usr/bin/minisign` from Debian 12's `minisign_0.11-1_arm64.deb` (same SHA-256
and GNU build ID), and was removed so that no executable is kept in version
control.

## Passing

| Criterion | Answer | Justification |
|---|---|---|
| `description_good` | Met | `R#readme` |
| `interact` | Met | README explains how to download images, report issues, and contribute: `R#readme`, `R/blob/main/CONTRIBUTING.md` |
| `contribution` | Met | `R/blob/main/CONTRIBUTING.md` |
| `contribution_requirements` | Met | `R/blob/main/CONTRIBUTING.md` (license, DCO sign-off, tests, review) |
| `floss_license` | Met | GPL-2.0-or-later: `R/blob/main/LICENSE` |
| `floss_license_osi` | Met | GPL-2.0-or-later is OSI approved. |
| `license_location` | Met | `R/blob/main/LICENSE` |
| `documentation_basics` | Met | `R/blob/main/INSTALL.md`, `R#readme` |
| `documentation_interface` | Met | The external interface is the VyOS CLI, documented upstream at `https://docs.vyos.io`. Frontier additions are in `R/blob/main/specs/fdo-vlan-cli-grammar.md`. |
| `sites_https` | Met | GitHub and bestpractices.dev are HTTPS only. |
| `discussion` | Met | GitHub Issues (`R/issues`) and Discord (`https://discord.gg/QvbbwX3a6Y`). |
| `english` | Met | |
| `maintained` | Met | `R/commits/main` |
| `repo_public` | Met | `R` |
| `repo_track` | Met | Git history on GitHub. |
| `repo_interim` | Met | Work in progress lives on `rolling` and `trixie` between releases. |
| `repo_distributed` | Met | Git. |
| `version_unique` | Met | Each release has a unique `YYYY.MM.DD-HHMM-<channel>` version: `R/releases` |
| `version_semver` | Unmet | Date-stamped versions are used deliberately, to match VyOS rolling. SUGGESTED only. |
| `version_tags` | Met | Every release is a git tag: `R/tags` |
| `release_notes` | Met | `R/releases` |
| `release_notes_vulns` | N/A | No publicly known vulnerability in project-owned code has been fixed. When one is, it will be listed in the release notes and a GitHub Security Advisory (`R/blob/main/SECURITY.md`). |
| `report_process` | Met | `R/issues`, `R/blob/main/CONTRIBUTING.md` |
| `report_tracker` | Met | `R/issues` |
| `report_responses` | Met | The maintainer responds to issues; see closed issues at `R/issues?q=is%3Aissue+is%3Aclosed`. |
| `enhancement_responses` | Met | As above. |
| `report_archive` | Met | `R/issues?q=is%3Aissue` |
| `vulnerability_report_process` | Met | `R/blob/main/SECURITY.md` |
| `vulnerability_report_private` | Met | GitHub private vulnerability reporting: `R/security/advisories/new` |
| `vulnerability_report_response` | Met | No vulnerability reports were received in the last 6 months. SECURITY.md commits to acknowledging within 14 days. |
| `build` | Met | `R/blob/main/.github/workflows/self-hosted-build.yml`, `R/blob/main/plans/DEV-LOOP.md` |
| `build_common_tools` | Met | Debian live-build, make, Kbuild, dpkg-buildpackage. |
| `build_floss_tools` | Met | All build tools are FLOSS. |
| `test` | Met | `R/tree/main/tests`, KUnit suites in `R/tree/main/kernel/fdo/oot-modules/fdo/tests` |
| `test_invocation` | Met | `R/blob/main/CONTRIBUTING.md#tests` (pytest), `R/blob/main/tests/README.md` |
| `test_most` | Met | The host suite covers the build, release, and config scripts; KUnit and hardware tests cover FDO. |
| `test_continuous_integration` | Met | `R/blob/main/.github/workflows/verify-assembled.yml` runs on every push to `main` and weekly. |
| `test_policy` | Met | `R/blob/main/CONTRIBUTING.md#tests` |
| `tests_are_added` | Met | Recent changes add tests, for example `R/commits/main/tests`. |
| `tests_documented_added` | Met | `R/blob/main/CONTRIBUTING.md#tests` |
| `warnings` | Met | Ruff, ShellCheck, Semgrep, actionlint, and kernel build warnings: `R/blob/main/.github/workflows/verify-assembled.yml` |
| `warnings_fixed` | Met | New findings must be fixed, and kernel changes must build without new warnings: `R/blob/main/CONTRIBUTING.md#requirements-for-acceptable-contributions` |
| `warnings_strict` | Met | Same as above. |
| `know_secure_design` | Met | The maintainer knows the secure design principles (least privilege, fail-safe defaults, complete mediation); see `R/blob/main/specs/threat-model.md`. |
| `know_common_errors` | Met | The maintainer knows the common vulnerability classes for C kernel code and CI pipelines (memory safety, injection, credential exposure). These are mitigated by KASAN, Semgrep, and the threat model. |
| `crypto_published` | Met | The project uses only published algorithms: Ed25519 (minisign), SHA-256, and RSA module signing. VPN cryptography comes from upstream strongSwan, WireGuard, and OpenSSH. |
| `crypto_call` | Met | The project calls existing implementations (minisign, OpenSSL, the kernel crypto API) and implements no cryptography itself. |
| `crypto_floss` | Met | All of them are FLOSS. |
| `crypto_keylength` | Met | Ed25519 for release signing (128-bit security); upstream VyOS defaults for VPN and SSH keys. Confirm the MOK module-signing key is RSA-2048 or larger before answering. |
| `crypto_working` | Met | No broken algorithms are used for security. |
| `crypto_weaknesses` | Met | No SHA-1 or MD5 is used for security purposes. |
| `crypto_pfs` | Met | SSH, IKEv2, and WireGuard use ephemeral key exchange. |
| `crypto_password_storage` | Met | Login passwords are stored with salted SHA-512 crypt by upstream VyOS; the project does not change this. |
| `crypto_random` | Met | Keys come from the kernel CSPRNG through upstream tools. |
| `delivery_mitm` | Met | Releases are served over HTTPS and signed with minisign: `R#verifying-a-release` |
| `delivery_unsigned` | Met | The ISO and the release manifest (which records the ISO hash) are signed with minisign; the public key is published in the repository. |
| `vulnerabilities_fixed_60_days` | Met | No medium or higher vulnerabilities are open (`R/security`). |
| `vulnerabilities_critical_fixed` | Met | As above. |
| `no_leaked_credentials` | Met | Secret scanning and push protection are on. The factory `vanityssh` key is intentionally public and documented: `R/blob/main/INSTALL.md`, `R/blob/main/specs/threat-model.md` |
| `static_analysis` | Met | Semgrep, SonarQube Cloud, CodeRabbit, Ruff, ShellCheck: `R/blob/main/.github/workflows/verify-assembled.yml` |
| `static_analysis_common_vulnerabilities` | Met | Semgrep and SonarQube security rules. |
| `static_analysis_fixed` | Met | `R/blob/main/SECURITY.md#scanner-findings` |
| `static_analysis_often` | Met | Runs on every push to `main`, weekly, and before every release. |
| `dynamic_analysis` | Met | KASAN debug kernels and KUnit: `R/tree/main/kernel/fdo/kasan-config` |
| `dynamic_analysis_unsafe` | Met | KASAN covers the C kernel modules. |
| `dynamic_analysis_enable_assertions` | Met | KUnit and KASAN builds keep `WARN_ON` and lockdep enabled. |
| `dynamic_analysis_fixed` | Met | KASAN and KUnit findings in FDO are fixed before the change is released. |

## Silver

| Criterion | Answer | Justification |
|---|---|---|
| `achieve_passing` | Met | Set automatically. |
| `contribution_requirements` | Met | `R/blob/main/CONTRIBUTING.md` |
| `dco` | Met | `R/blob/main/CONTRIBUTING.md`, `R/blob/main/.github/workflows/dco.yml` |
| `governance` | Met | `R/blob/main/GOVERNANCE.md` |
| `code_of_conduct` | Met | `R/blob/main/CODE_OF_CONDUCT.md` |
| `roles_responsibilities` | Met | `R/blob/main/GOVERNANCE.md` |
| `access_continuity` | Met | `R/blob/main/GOVERNANCE.md#continuity`. Requires the GitHub account successor (Manual steps). |
| `bus_factor` | Unmet | One maintainer writes nearly all changes. SHOULD only. |
| `documentation_roadmap` | Met | `R/blob/main/plans/FDO-MASTER-PLAN.md` |
| `documentation_architecture` | Met | `R/blob/main/specs/fdo-rewrite-spec.md`, `R/blob/main/arch/README.md` |
| `documentation_security` | Met | `R/blob/main/SECURITY.md`, `R/blob/main/specs/threat-model.md` |
| `documentation_quick_start` | Met | `R/blob/main/INSTALL.md` |
| `documentation_current` | Met | Specs and plans are kept current; superseded material moves to `R/tree/main/plans/archive`. |
| `documentation_achievements` | Met | `R#readme` (badges, benchmarks) |
| `accessibility_best_practices` | N/A | The project ships no user-facing GUI; the CLI is upstream VyOS. |
| `internationalization` | N/A | Upstream VyOS CLI is English only. |
| `sites_password_security` | N/A | The project sites are GitHub and Discord; the project stores no passwords. |
| `maintenance_or_update` | Met | Releases are continuous on `rolling` and `trixie`; `add system image` upgrades in place: `R/blob/main/INSTALL.md` |
| `report_tracker` | Met | `R/issues` |
| `vulnerability_report_credit` | Met | `R/blob/main/SECURITY.md` (reporters are credited). Nothing to credit yet. |
| `vulnerability_response_process` | Met | `R/blob/main/SECURITY.md` |
| `coding_standards` | Met | `R/blob/main/CONTRIBUTING.md#requirements-for-acceptable-contributions` (ShellCheck, Ruff, Semgrep rules, kernel patch rules) |
| `coding_standards_enforced` | Met | `bin/verify-assembled.sh` runs before every build and on every push to `main`: `R/blob/main/.github/workflows/verify-assembled.yml` |
| `build_standard_variables` | Met | Kbuild honours `CC`, `CFLAGS`, and `LDFLAGS`. |
| `build_preserve_debug` | Met | Debug symbols are kept in the build tree; KUnit/KASAN ISOs are built with `-f kunit=true`. |
| `build_non_recursive` | Met | Kbuild handles cross-directory dependencies. |
| `build_repeatable` | Met | Inputs are pinned in `R/blob/main/versions.lock` and recorded in each signed release manifest. |
| `installation_common` | Met | `add system image <url>`: `R/blob/main/INSTALL.md` |
| `installation_standard_variables` | N/A | The project ships a bootable image, not an installable package. |
| `installation_development_quick` | Met | `R/blob/main/plans/DEV-LOOP.md` |
| `external_dependencies` | Met | `R/blob/main/versions.lock`, the release manifest, and the SBOM (`*.spdx.json`) on every release. |
| `dependency_monitoring` | Met | Dependabot (`R/blob/main/.github/dependabot.yml`), the weekly patch-rot check, and the daily upstream version sync. |
| `updateable_reused_components` | Met | Debian packages update through the feed; pins live in one file (`versions.lock`). |
| `interfaces_current` | Met | Deprecated interfaces are removed in the same change (no `if (0)` dead code). |
| `automated_integration_testing` | Met | `R/blob/main/.github/workflows/verify-assembled.yml`, plus hardware tests in `R/blob/main/tests/testing.md` |
| `regression_tests_added50` | Met | Bug fixes must add a failing test first (`R/blob/main/CONTRIBUTING.md#tests`). |
| `test_statement_coverage80` | Unmet (risk) | Check SonarQube Cloud. Host Python coverage alone is below 80%, and kernel C has no line coverage in CI. Raising it means adding gcov for KUnit or narrowing the measured scope. |
| `test_policy_mandated` | Met | `R/blob/main/CONTRIBUTING.md#tests` |
| `tests_documented_added` | Met | `R/blob/main/CONTRIBUTING.md#tests` |
| `warnings_strict` | Met | Ruff and ShellCheck failures block verification. |
| `implement_secure_design` | Met | `R/blob/main/specs/threat-model.md` (least privilege CI, admin-only netlink, signed releases). |
| `crypto_weaknesses` | Met | No SHA-1 or MD5 is used for security. |
| `crypto_algorithm_agility` | Met | The VPN algorithms are configurable in the VyOS CLI. |
| `crypto_credential_agility` | Met | Keys are stored separately from code (GitHub secrets, `/config/auth` on the device) and can be rotated (`R/blob/main/GOVERNANCE.md`). |
| `crypto_used_network` | Met | Management is SSH or HTTPS; VPNs use IKEv2 or WireGuard. |
| `crypto_tls12` | Met | Inherited from upstream VyOS and Debian OpenSSL defaults; the project does not lower them. Check the HTTPS API configuration before answering. |
| `crypto_certificate_verification` | Met | `add system image` and the build scripts download over HTTPS with certificate verification on. |
| `crypto_verification_private` | Met | Same tools; certificates are verified before any request is sent. |
| `signed_releases` | Met | `R#verifying-a-release` (minisign and provenance attestation) |
| `version_tags_signed` | Unmet | Tags are not signed yet. SUGGESTED only. |
| `input_validation` | Met | VyOS validates config values against XML schemas; FDO netlink attributes are checked with `nla_policy` (`R/blob/main/kernel/fdo/oot-modules/fdo/fdo_genl_attr.c`). |
| `hardening` | Met | Signed kernel modules (`CONFIG_MODULE_SIG_ALL`) and `CONFIG_STACKPROTECTOR_STRONG`. Check the built `.config` for the full list before answering. |
| `assurance_case` | Met | `R/blob/main/specs/threat-model.md`. Expand it with an explicit argument that the mitigations address each threat before claiming Met. |
| `static_analysis_common_vulnerabilities` | Met | Semgrep and SonarQube. |
| `dynamic_analysis_unsafe` | Met | KASAN. |

## Gold

| Criterion | Answer | Note |
|---|---|---|
| `achieve_silver` | Unmet | Needs Silver first. |
| `bus_factor` | Unmet | Needs a second regular maintainer. |
| `contributors_unassociated` | Unmet | Needs two significant unassociated contributors. |
| `copyright_per_file` | Unmet | SPDX headers are in about 13% of files. Add `SPDX-FileCopyrightText` to every project-owned file. |
| `license_per_file` | Unmet | Same as above, with `SPDX-License-Identifier`. |
| `repo_distributed` | Met | Git. |
| `small_tasks` | Met | Issues labelled `good first issue`: `R/labels/good%20first%20issue` (create the label first). |
| `require_2FA` | Unmet | Needs an organization that enforces 2FA (Manual steps). |
| `secure_2FA` | Met | Only if every account uses a passkey or TOTP rather than SMS. |
| `code_review_standards` | Met | `R/blob/main/CONTRIBUTING.md` |
| `two_person_review` | Unmet | 50% of changes need a second reviewer. |
| `build_reproducible` | Unmet | ISO builds are not bit-for-bit reproducible. |
| `test_invocation` | Met | `R/blob/main/CONTRIBUTING.md#tests` |
| `test_continuous_integration` | Met | `R/blob/main/.github/workflows/verify-assembled.yml` |
| `test_statement_coverage90` | Unmet | |
| `test_branch_coverage80` | Unmet | |
| `crypto_used_network` | Met | |
| `crypto_tls12` | Met | |
| `hardened_site` | Met | GitHub sends HSTS, CSP, and X-Content-Type-Options. |
| `security_review` | Unmet | Needs a security review within the last 5 years. |
| `hardening` | Met | As Silver. |
| `dynamic_analysis` | Met | KASAN and KUnit before releases. |
| `dynamic_analysis_enable_assertions` | Met | |

## Baseline

Baseline controls are on the same form under the **Baseline** tabs.

### Level 1

| Control | Answer | Justification |
|---|---|---|
| `osps_ac_01_01` | Met | GitHub requires authentication for write access; confirm 2FA for all collaborators (Manual steps). |
| `osps_ac_02_01` | Met | Collaborators are added with explicit permission levels: `R/blob/main/GOVERNANCE.md` |
| `osps_ac_03_01` | Unmet until [Protecting `main`](#protecting-main) steps 1–3 are done | Then Met: "The `main` ruleset requires a pull request and restricts updates; the admin bypass is PR-only." If GitHub Actions keeps a bypass for the release auto-commit, add that exception to the justification. |
| `osps_ac_03_02` | Met | The "Main branch integrity" ruleset blocks deletion and force pushes. |
| `osps_br_01_01` | Met | No workflow interpolates untrusted event fields into shell commands. |
| `osps_br_01_03` | Met | Pull requests run only `dco.yml`, which checks out base-branch code and reads PR metadata through the API. |
| `osps_br_03_01` | Met | All project URLs are HTTPS. |
| `osps_br_03_02` | Met | Releases are signed: `R#verifying-a-release` |
| `osps_br_07_01` | Met | Secret scanning, push protection, and `.gitignore` for keys. |
| `osps_do_01_01` | Met | `R/blob/main/INSTALL.md` |
| `osps_do_02_01` | Met | `R/blob/main/CONTRIBUTING.md` |
| `osps_gv_02_01` | Met | `R/issues`, Discord. |
| `osps_gv_03_01` | Met | `R/blob/main/CONTRIBUTING.md` |
| `osps_le_02_01` | Met | GPL-2.0-or-later. |
| `osps_le_02_02` | Met | Same license; third-party components and their licenses are covered in `R/blob/main/LICENSING.md`. |
| `osps_le_03_01` | Met | `R/blob/main/LICENSE` |
| `osps_le_03_02` | Met | `R/blob/main/LICENSE` |
| `osps_qa_01_01` | Met | `R` |
| `osps_qa_01_02` | Met | `R/commits/main` |
| `osps_qa_02_01` | Met | `R/blob/main/versions.lock`, `R/tree/main/.github/requirements` |
| `osps_qa_04_01` | Met | `R/blob/main/AGENTS.md` lists the upstream and companion repositories. |
| `osps_qa_05_01` | Met | No generated executables are tracked. Release signing uses the Debian `minisign` package; see [Release signing tool](#release-signing-tool). |
| `osps_qa_05_02` | Met | The remaining binary, `board/dtb/mono-gw.dtb`, has its device-tree source in the repository; say so in the justification. |
| `osps_vm_02_01` | Met | `R/blob/main/SECURITY.md` |

### Level 2

| Control | Answer | Justification |
|---|---|---|
| `osps_ac_04_01` | Met | Every workflow declares top-level `permissions`. |
| `osps_br_02_01` | Met | `R/releases` |
| `osps_br_04_01` | Met | `R/releases` |
| `osps_br_05_01` | Met | APT, pip with hashed locks, and Dependabot. |
| `osps_br_06_01` | Met | minisign-signed ISO and release manifest, plus provenance. |
| `osps_do_06_01` | Met | `R/blob/main/versions.lock` and `R/blob/main/.github/dependabot.yml` describe dependency selection and updates. |
| `osps_do_07_01` | Met | `R/blob/main/plans/DEV-LOOP.md`, `R/blob/main/.github/workflows/AGENTS.md` |
| `osps_gv_01_01` | Met | `R/blob/main/GOVERNANCE.md` |
| `osps_gv_01_02` | Met | `R/blob/main/GOVERNANCE.md` |
| `osps_gv_03_02` | Met | `R/blob/main/CONTRIBUTING.md` |
| `osps_le_01_01` | Met | DCO sign-off: `R/blob/main/.github/workflows/dco.yml` |
| `osps_qa_03_01` | Unmet until [Protecting `main`](#protecting-main) step 4 is done | Then Met: "`DCO sign-off` is a required status check on `main`." |
| `osps_qa_06_01` | Unmet until a test job runs on pull requests to `main` and is required | See [Protecting `main`](#protecting-main), step 4. |
| `osps_sa_01_01` | Met | `R/blob/main/specs/fdo-rewrite-spec.md` |
| `osps_sa_02_01` | Met | `R/blob/main/specs/README.md` and the VyOS CLI docs. |
| `osps_sa_03_01` | Met | `R/blob/main/specs/threat-model.md` |
| `osps_vm_01_01` | Met | `R/blob/main/SECURITY.md` (14/30/60/90-day timeline). |
| `osps_vm_03_01` | Met | `R/security/advisories/new` |
| `osps_vm_04_01` | Met | GitHub Security Advisories: `R/security/advisories` |

### Level 3

| Control | Answer | Justification |
|---|---|---|
| `osps_ac_04_02` | Met | Job-level permissions are minimal; `id-token` and `attestations` only on the publish job. |
| `osps_br_01_04` | Met | `workflow_dispatch` inputs go through environment variables, not inline expressions. |
| `osps_br_02_02` | Met | Every asset carries the release version in its name. |
| `osps_br_07_02` | Met | `R/blob/main/GOVERNANCE.md#secrets-and-credentials` |
| `osps_do_03_01` | Met | `R#verifying-a-release` |
| `osps_do_03_02` | Met | `gh attestation verify`: `R#verifying-a-release` |
| `osps_do_04_01` | Met | `R/blob/main/README.md` (channels and release cadence). |
| `osps_do_05_01` | Met | `R/blob/main/SECURITY.md#supported-releases` |
| `osps_gv_04_01` | Met | `R/blob/main/GOVERNANCE.md` |
| `osps_qa_02_02` | Met | `*.spdx.json` on each release published after the SBOM step. |
| `osps_qa_04_02` | N/A | Single repository. |
| `osps_qa_06_02` | Met | `R/blob/main/CONTRIBUTING.md#tests`, `R/blob/main/tests/testing.md` |
| `osps_qa_06_03` | Met | `R/blob/main/CONTRIBUTING.md#tests` |
| `osps_qa_07_01` | Unmet | Needs non-author approval on `main` (Manual steps). |
| `osps_sa_03_02` | Met | `R/blob/main/specs/threat-model.md` |
| `osps_vm_04_02` | Unmet | No VEX documents yet. |
| `osps_vm_05_01` | Met | `R/blob/main/SECURITY.md#scanner-findings` |
| `osps_vm_05_02` | Met | `R/blob/main/SECURITY.md#scanner-findings` |
| `osps_vm_05_03` | Met | Dependabot and Semgrep supply-chain checks. |
| `osps_vm_06_01` | Met | `R/blob/main/SECURITY.md#scanner-findings` |
| `osps_vm_06_02` | Met | Semgrep and SonarQube run on every change to `main`. |
