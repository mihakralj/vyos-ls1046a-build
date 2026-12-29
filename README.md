[![Release](https://img.shields.io/github/v/release/hw-offload/vyos-ls1046a-build?label=release&display_name=tag)](https://github.com/hw-offload/vyos-ls1046a-build/releases/latest)
[![Published](https://img.shields.io/github/release-date/hw-offload/vyos-ls1046a-build?display_date=published_at&label=published)](https://github.com/hw-offload/vyos-ls1046a-build/releases/latest)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/hw-offload/vyos-ls1046a-build/badge)](https://scorecard.dev/viewer/?uri=github.com/hw-offload/vyos-ls1046a-build)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18501/badge)](https://www.bestpractices.dev/projects/18501)

[![Code Quality](https://app.codacy.com/project/badge/Grade/f926f1e51c9541c08b9c6e2452d19f10)](https://app.codacy.com/gh/hw-offload/vyos-ls1046a-build/dashboard)
[![Security Rating](https://sonarqube.us/api/project_badges/measure?project=mihakralj_vyos-ls1046a-build&metric=security_rating)](https://sonarqube.us/summary/new_code?id=mihakralj_vyos-ls1046a-build)
[![Reliability Rating](https://sonarqube.us/api/project_badges/measure?project=mihakralj_vyos-ls1046a-build&metric=reliability_rating)](https://sonarqube.us/summary/new_code?id=mihakralj_vyos-ls1046a-build)
[![Maintainability Rating](https://sonarqube.us/api/project_badges/measure?project=mihakralj_vyos-ls1046a-build&metric=sqale_rating)](https://sonarqube.us/summary/new_code?id=mihakralj_vyos-ls1046a-build)

[![Discord](https://img.shields.io/badge/Discord-join%20chat-5865F2?logo=discord&logoColor=white)](https://discord.gg/QvbbwX3a6Y)

# VyOS for LS1046A board (NXP LS1046A)

> [!IMPORTANT]
> **Independent Community Project — Not Affiliated With or Supported by Mono**
>
> This repository is an **independent, community-maintained build** of VyOS 1.5.x for the aarch64 LS1046A board.
> * It is **not** endorsed, warranted, or commercially supported by Mono (`we-are-mono`).
> * It implements **FDO** (FMan DPAA1 Offload, formerly ASK2; `fdo.ko`, an out-of-tree kernel module paired with the in-kernel FMan PCD subsystem) for FMan/QMan hardware offload via nftables flowtables alongside VPP/AF_XDP, rather than NXP's legacy ASK1/CDX stack.
> * If you are looking for Mono's official, vendor-maintained VyOS build using their standard `we-are-mono/ASK` (NXP ASK) board support package, see **[we-are-mono/vyos](https://github.com/we-are-mono/vyos)** instead.
> * Please report non-security issues with this build **only** in [this repository's issue tracker](https://github.com/hw-offload/vyos-ls1046a-build/issues) — do not file support requests with Mono or upstream VyOS (`vyos.dev`). Report vulnerabilities privately using the [security policy](SECURITY.md).
>
> **Community & Discussion:** Join the **[VyOS Frontier Discord server](https://discord.gg/QvbbwX3a6Y)** for build discussions, benchmarks, and development updates.

This repo builds VyOS for the aarch64 LS1046A board based on the newest upstream [VyOS rolling sources](https://vyos.net/get/nightly-builds/), shipped as the Frontier release. Frontier comes in two channels: **rolling** (Debian 12, with the kernel and package versions upstream VyOS rolling has at build time) and **trixie** (Debian 13, with the newest kernel and packages). Images are named `vyos-<date>-<HHMM>-rolling-arm64.iso` and `vyos-<date>-<HHMM>-trixie-arm64.iso`.

The `trixie` branch builds the config backend natively from upstream's
overlayfs change ([vyos/vyatta-cfg#155](https://github.com/vyos/vyatta-cfg/pull/155),
merged), pinned in `bin/ci-build-vyatta-cfg.sh`.
Its overlayfs sessions replace the Bookworm-only unionfs-fuse, Boost 1.74 and
libapt dependencies. CI requires both rebuilt packages in the staged repository
and verifies that their exact versions are installed in the ISO.

**This is the first and only VyOS build for bare-metal aarch64 networking hardware targeting support for both ASIC HW-offload *and* VPP.**

**The hardware earns the effort.** The LS1046A board is built around the [NXP LS1046A](https://www.nxp.com/docs/en/data-sheet/LS1046A.pdf) SoC - four Cortex-A72 cores at 1.6 GHz, with a hardware ASIC alongside which chews through packets before the CPU even notices they've arrived. The LS1046A board further adds 8 GB of ECC DDR4, three RJ45 ports, and two SFP+ cages - an ideal package for HW-offloaded, wire-speed networking on aarch64.

**Nothing in this class exists for use as a home router,** and that gap is an opportunity. Historically, NXP sold the LS1046A SoC to telecoms carriers and switch vendors, alongside a generalised [Application Solutions Kit (ASK)](https://www.nxp.com/design/design-center/software/embedded-software/software-for-industrial-networking/gateway-ask:VORTIQA-ASK) to control the HW-offload network accelerator functions. In developing the Gateway Development Kit, Mono purchased and with permission, [released the NXP ASK source](https://github.com/we-are-mono/ASK) under GPL v2.0. 

The LS1046A SoC uses the Data Path Acceleration Architecture (DPAA1), which defines the ASIC functions, and how they interoperate. 

**VyOS enables pushing this hardware to its full potential now that aarch64 is becoming a first-class citizen in `1.5.x`.**  This repo documents the development of DPAA1 hardware offloading rebuilt to modern standards as **FDO** (formerly ASK2), and the complement this can provide to Vector Packet Processing (VPP) on this HW.

## Build Comparison: Community (`FDO`) vs. Official Mono (`ASK1`)

| Aspect | `hw-offload/vyos-ls1046a-build` (This Repo) | `we-are-mono/vyos` (Official Vendor Repo) |
| ------ | ----------------------------------------- | ----------------------------------------- |
| **Maintainer & Support** | Independent community R&D (best-effort, no SLA) | Maintained by Mono (`we-are-mono`) |
| **HW Offload Engine** | **FDO** (`fdo.ko` out-of-tree module + in-kernel FMan PCD; nftables flowtable) | **ASK1** — legacy NXP ASK / CDX flowtable stack |
| **Dataplane Architecture** | Dual-dataplane: FDO HW offload + VPP (`AF_XDP` overlay) | Standard vendor NXP ASK BSP (`we-are-mono/ASK`) |
| **Intended Audience** | Enthusiasts, homelabs, and DPAA1/VPP researchers | Users seeking Mono's official vendor-supported image |

## Overview & Getting Started

| **I want to...**                                   | **Go to...**                                                                                                                                                      |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Discuss builds, benchmarks & development**       | **[Discord Server](https://discord.gg/QvbbwX3a6Y)**: Community chat (`VyOS Frontier`)                                                                            |
| **Use VyOS** on the LS1046A board                   | **[INSTALL.md](INSTALL.md)**: Start here                                                                                                                          |
| **Understand the HW**                              | [HARDWARE.md](HARDWARE.md): Physical HW, boot-chain and known quirks                                                                                              |
| **Update the Firmware**                            | [FIRMWARE.md](FIRMWARE.md): A *'how-to'* guide                                                                                                                    |
| **Control HW & diagnose issues**                   | [HWCTL.md](HWCTL.md):  Control the main LEDs with `led` & diagnose issues with the seven built-in `*-check` scripts                                               |
| **Look up every added CLI command & bundled tool** | **[CLI-AND-TOOLS.md](CLI-AND-TOOLS.md)**: `offload`, ingress-policer, MCP, `show offload/hardware` commands, `*-check` scripts, third-party packages in the image |
| **Understand HW-Offloading**                       | [HW-OFFLOADING.md](HW-OFFLOADING.md): Overview of the DPAA1/FDO network architecture                                                                              |
| **See measured performance**                       | **[benchmarks.md](benchmarks.md)**: FDO (formerly ASK2) throughput, packet rate, latency, connections and flow scaling                                           |
| **Manage VyOS via a web UI**                       | [VYMANAGER.md](VYMANAGER.md): Manage VyOS using the Vymanager SDN controller & web GUI                                                                            |
| **See how this started**                           | [STARTING-GATE.md](STARTING-GATE.md): Getting mainline VyOS to work (at all)                                                                                      |
| **See what's changed**                             | [plans/CHANGELOG.md](plans/CHANGELOG.md): Per-build changelog                                                                                                     |
| **Download a signed image**                        | [GitHub Releases](https://github.com/hw-offload/vyos-ls1046a-build/releases): ISO, signature, checksum and release notes                                          |
| **Report a bug or request a feature**              | [GitHub Issues](https://github.com/hw-offload/vyos-ls1046a-build/issues)                                                                                          |
| **Report a vulnerability**                         | [SECURITY.md](SECURITY.md): Private reporting; never in a public issue                                                                                            |
| **Contribute**                                     | [CONTRIBUTING.md](CONTRIBUTING.md): Pull requests, coding requirements, test policy and DCO sign-off                                                              |

> Review the [open issues](https://github.com/hw-offload/vyos-ls1046a-build/issues) before installing. Some limitations are permanent hardware constraints. Better to know before you're three hours into a rack installation.
## Architecture & Design

The design specs and deep-dives behind the build. Start here to understand *how* it works, not just how to run it.

| Document                                                                           | What's inside                                                                                                                                                                                                                   |
| ---------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [specs/dpaa1-afxdp-modernization-spec.md](specs/dpaa1-afxdp-modernization-spec.md) | **DPAA1 AF_XDP driver modernization** — the flavor-ops abstraction, XSK-backed BMan pools, per-CPU NAPI on dedicated QMan channels, the four FMan HW offloads (CC / HM / Policer / CEETM), and the per-milestone status tracker |
| [plans/NETWORKING-DEEP-DIVE.md](plans/NETWORKING-DEEP-DIVE.md)                     | **DPAA1 networking internals** — FMan architecture, QBMan portal allocation, the three-driver split (`fsl_dpaa_mac` / `fsl_dpa` / `fsl_dpaa_eth`), and how packets flow before the CPU sees them                                |
| [plans/DUAL-DATAPLANE.md](plans/DUAL-DATAPLANE.md)                                 | **Single-image dual-dataplane model** — one ISO ships every datapath; the silicon mode state machine (mainline/RSS ↔ FDO offload, with VPP as an AF_XDP overlay), runtime switching, and the reversibility contract             |
| [plans/FDO-MASTER-PLAN.md](plans/FDO-MASTER-PLAN.md)                               | **Understand work towards FDO** — what NXP ASK 1.x did right, what changed in FDO, and why                                                                                                                                      |
| [specs/fdo-rewrite-spec.md](specs/fdo-rewrite-spec.md)                             | **FDO hardware accelerator** — the FMan/QMan offload engine: out-of-tree `fdo.ko`, the in-kernel FMan PCD subsystem, and independent per-interface IPv4/IPv6 controls (`set interfaces ethernet eth<n> offload ipv4 / ipv6`)       |
| [specs/vpp-dpaa1-ls1046a-spec.md](specs/vpp-dpaa1-ls1046a-spec.md)                 | **VPP AF_XDP overlay** — kernel-bypass dataplane on the 10G SFP+ ports, thermal constraints, and the kernel↔VPP coexistence model                                                                                               |
| [plans/PORTING.md](plans/PORTING.md)                                               | **Porting postmortem** — driver archaeology, the boot-flow rework, and what broke (and why) bringing mainline VyOS up on the LS1046A                                                                                            |
| [plans/README.md](plans/README.md)                                                 | **Complete `plans/` index** — every active FDO capability plan, performance matrix, VPP zero-copy plan, build/patch procedure, and historical [`plans/archive/`](plans/archive/README.md) record                                |
| [specs/README.md](specs/README.md)                                                 | **Complete `specs/` index** — all design specifications, FMan KeyGen/table contracts, Frontier multi-board schemas, kernel/VPP feature spikes, and post-quantum security specs                                                  |

## Build and Release Assets

Built on demand via GitHub Actions (`workflow_dispatch` — trigger "VyOS LS1046A build (self-hosted)"; no schedule).

[OpenSSF Scorecard](.github/workflows/scorecard.yml) checks repository and CI/CD hygiene on pushes to `main`, weekly, and when branch protection rules change. It publishes results to the Scorecard API and uploads SARIF to GitHub code scanning.

The [assembled verification workflow](.github/workflows/verify-assembled.yml) uploads Python and C line coverage and local ShellCheck/Ruff findings to Codacy on `main` runs that generate host coverage. The uploads and Codacy findings are advisory; they do not change any release gate.

To enable uploads, create a [Codacy repository API token](https://docs.codacy.com/codacy-api/api-tokens/#repository-api-tokens) and save it as the GitHub Actions repository secret `CODACY_PROJECT_TOKEN` (run `gh secret set CODACY_PROJECT_TOKEN --repo hw-offload/vyos-ls1046a-build` and paste the token at the prompt). If that secret is absent, CI accepts an account API token in `CODACY_API_TOKEN` with permission to upload to this repository. For local findings, also enable **Run analysis on your build server** in the Codacy repository's general settings. Check the Actions run summary for upload status.

| File                                      | Description                                                                                                                                    |
| ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `*-arm64.iso`                     | **Hybrid ISO** — boot from USB (`dd if=...iso of=/dev/sdX bs=4M`) for live install, or `add system image <url>` to upgrade an installed system |
| `*-arm64.iso.minisig`             | ISO minisign signature ([verify key](data/vyos-ls1046a.minisign.pub))                                                                          |
| `*-arm64.iso.sha256`              | ISO SHA256 checksum sidecar                                                                                                                    |
| `*-arm64.release-manifest.json`   | Pinned input revisions, key package versions, and post-ISO handler/module audit (signed with `.minisig`)                                       |
| `*-arm64.{packages,modules}.txt`  | Exact installed package list, kernel module list, and `.dpkg-status` snapshot extracted from the ISO                                           |
| `*-arm64.spdx.json`               | SPDX 2.3 software bill of materials for every Debian package installed in the image                                                           |
| `vyos-packages.tar`                       | Built kernel + vyos-1x `.deb` packages                                                                                                         |

### Verifying a Release

Every release ISO and its `.release-manifest.json` are signed with minisign public key ID **`982AD6F93125C828`** ([`data/vyos-ls1046a.minisign.pub`](data/vyos-ls1046a.minisign.pub)):

```text
RWQoyCUx+dYqmHM24TcYg31sZvu0v6pYRkkq9cmPVrmurl/iV4ILyYOL
```

On a clean machine, verify both the checksum and the signature before installing:

```bash
sha256sum -c vyos-<version>-arm64.iso.sha256
minisign -Vm vyos-<version>-arm64.iso \
  -P RWQoyCUx+dYqmHM24TcYg31sZvu0v6pYRkkq9cmPVrmurl/iV4ILyYOL
minisign -Vm vyos-<version>-arm64.release-manifest.json \
  -P RWQoyCUx+dYqmHM24TcYg31sZvu0v6pYRkkq9cmPVrmurl/iV4ILyYOL
```

Releases published after build provenance was introduced also carry a GitHub
build provenance attestation for the ISO, the release manifest, and the SBOM.
Verify it with the GitHub CLI:

```bash
gh attestation verify vyos-<version>-arm64.iso --repo hw-offload/vyos-ls1046a-build
```

### Paired rolling/trixie candidates

For a paired release candidate, dispatch the build workflow once on `rolling`
and once on `trixie`, passing the same unused `build_version` stamp
(`YYYY.MM.DD-HHMM`) to both and leaving `publish` disabled. Each build derives
its channel-suffixed image version and is retained for up to 90 days. The
workflow rejects a reused stamp and gates candidate builds on the assembled
static scans. CodeRabbit is opt-in (`coderabbit=true`): request it once per
release, on the final rolling candidate or on a `rolling` scan before the merge
to `main`. It reviews everything this repository changed, patches included,
against the previous commit on GitHub, and starts only when a free review is
left. A review that ran but did not complete cannot satisfy the promotion gate.
Complete an exact-ISO
qualification record for each ISO, then run the read-only pair validator
against the exact ISO and scan artifact IDs, their source commits, and those
qualification records.

Use a fresh stamp for every candidate attempt; do not rebuild or retry under a
stamp that has already produced an ISO. The update checker compares these
version stamps, so a replacement ISO with the same ID would not appear newer.

```bash
bin/ci-validate-release-candidates.py \
  --release-id 2026.12.20-1957 \
  --rolling-dir work/candidates/rolling \
  --rolling-qualification work/qual/rolling.qual.json \
  --rolling-run-id <run-id> --rolling-run-attempt <attempt> \
  --rolling-artifact-id <iso-artifact-id> \
  --rolling-scan-report work/candidates/rolling-scan/verify-results.json \
  --rolling-scan-artifact-id <scan-artifact-id> --rolling-commit <full-sha> \
  --trixie-dir work/candidates/trixie \
  --trixie-qualification work/qual/trixie.qual.json \
  --trixie-run-id <run-id> --trixie-run-attempt <attempt> \
  --trixie-artifact-id <iso-artifact-id> \
  --trixie-scan-report work/candidates/trixie-scan/verify-results.json \
  --trixie-scan-artifact-id <scan-artifact-id> --trixie-commit <full-sha>
```

The validator verifies both ISO and manifest signatures, their checksums and
build provenance, the exact source scan, and
passing exact-ISO qualifications. Its JSON summary records each channel's run,
attempt, ISO and scan artifact IDs, source SHA, ISO digest, and qualification
digest. It only prints that summary; it does not publish releases or modify
the candidate artifacts.

For a complete dry-run, `bin/ci-prepare-release.py` re-fetches those artifacts
by their recorded immutable IDs on a hosted non-ARM runner, revalidates the
pair, and writes a local promotion plan, tag-pinned ISO assets, both feed JSONs,
and release notes. No ISO build runs. The plan always has `publish: false`; it
never creates a tag, release, or Git change. Bench logs and qualification
evidence files are not included in the generated public asset list.

```bash
python3 bin/ci-prepare-release.py \
  --repo hw-offload/vyos-ls1046a-build \
  --release-id 2026.12.20-1957 \
  --rolling-run-id <run-id> --rolling-run-attempt <attempt> \
  --rolling-artifact-id <iso-artifact-id> \
  --rolling-scan-artifact-id <scan-artifact-id> \
  --rolling-commit <full-sha> \
  --rolling-qualification work/qual/rolling.qual.json \
  --trixie-run-id <run-id> --trixie-run-attempt <attempt> \
  --trixie-artifact-id <iso-artifact-id> \
  --trixie-scan-artifact-id <scan-artifact-id> \
  --trixie-commit <full-sha> \
  --trixie-qualification work/qual/trixie.qual.json \
  --notes release-candidates/2026.12.20-1957.md \
  --output-dir work/promotion-plan
```

Write the release notes first, in `release-candidates/<release_id>.md`: every
user-visible change since the previous release, under `## Highlights` (short
bullets, up to 1024 characters) and `## What's New in This Build`, optionally
followed by `## Upstream Changes`. They become the top of the release page, the
images and checksums follow, and Discord shows the Highlights. Nothing is
published without them.

After validation, save the JSON report as
`release-candidates/<release_id>.json` and merge that immutable report and the
notes to `main` with the corresponding rolling source. The shadow job
checks the report against both channel source commits and rejects changes to
build inputs made after either ISO was built. Later changes to docs, tests,
the bench harness (`bin/qual-*`, `bin/testrig-*`) and CI or release tooling
(`.github/`, `bin/ci-*` except `bin/ci-setup-*`) are allowed and listed in
the shadow summary; the ISO bytes are still re-verified by digest and
signature. Everything else, including `kernel/`, `data/`, `board/` and the
pin files, must match the ISO source exactly. It also waits for the exact
`main` push's assembled verification and Sonar quality gate. The main scan
reuses the upstream source and kernel revisions from the digest-checked
rolling build scan, not the current lockfile or upstream HEADs. Keep both
verification workflows enabled for the promotion push. The shadow job does
not publish or update feeds.

The separate publish job stays off unless the repository variable
`FRONTIER_PAIRED_PUBLISH` is `true`. Before enabling it, configure the
`frontier-release` environment with a required reviewer and restrict it to
`main`. Keep the legacy ISO dispatcher manually disabled and drain existing
builds before approving the job. For the first cutover, enable the variable
only after a successful shadow run, then re-run that reviewed merge's
workflow; do not make another build to publish.

Promotion uses one new pairing record and publishes one Latest release tagged
to the reviewed merge. It checks uploaded asset digests before taking the
draft public. Both JSON feeds are release assets and point to tag-pinned ISOs.
Only after verifying the public feeds does it mirror them to `main` and
`trixie` for older clients. A retry never overwrites a release asset; if an
upload left a corrupt draft asset, inspect and resolve it before retrying.
The first successful publish sends one Discord message for both channels.
If the notification or a post-publish feed check fails, verify the release
and send any missing announcement manually after the mirrors are current.

## What This Build Actually Delivers

This is, as far as anyone can tell, the only VyOS build targeting bare-metal ARM64 networking hardware with HW offload and VPP. Some highlights from the wreckage:

- **10G SFP+ with VPP kernel bypass.** With eth3 and eth4 in VPP (AF_XDP zero-copy), one VPP core forwards 5.4 to 9.3 Gbit/s TCP at MTU 1500, measured on the test build `2026.12.10-0229-frontier`. VPP on older images, including release `2026.12.07-2151-frontier`, can crash the kernel under load; wait for the next release. See [plans/VPP.md](plans/VPP.md).
- **CAAM hardware crypto & WireGuard fast path (WGFP).** IPsec uses the CAAM crypto engine through the kernel: AES-GCM reaches `1.61` Gbit/s up / `1.03` down on one tunnel and `2.44` / `1.23` on four. IPsec forwarding itself still runs on the CPU. WireGuard (ChaCha20-Poly1305) cannot use CAAM, so WGFP pairs DPAA1 zero-copy fast-path forwarding with multi-core ARM64 NEON SIMD: on one tunnel, a single TCP stream reaches `1.32` Gbit/s up / `3.24` Gbit/s down, while 4 parallel streams saturate all four cores at `4.70` up / `4.77` down (`4.53-4.75` Gbit/s across 1-4 IPv4/IPv6 tunnels, best of 5; [benchmarks.md](benchmarks.md)).
- **DPAA1 Frame Manager.** Five-port hardware packet engine handles parsing, core distribution, and buffer management before the CPU sees a single byte. Jumbo frames at 9578 MTU on RJ45. A port in VPP is limited to MTU 1766 with default buffers; kernel and FDO ports are not affected.
- **PTP hardware timestamping.** Nanosecond precision via `ptp_qoriq` on `/dev/ptp0`.
- **U-Boot direct boot.** `vyos.env` on the ext4 partition selects the active image. No GRUB, no OOM, no overhead. Image upgrades write the file automatically.
- **~80s cold boot to login prompt.** Single boot, no kexec double-reboot. `CONFIG_DEBUG_PREEMPT` suppressed saves ~20s of cosmetic scheduler spam.
- **HW-accelerated AF_XDP datapath.** The DPAA1 driver is modernized into a single shared kernel binary with `ndo_xsk_wakeup`, XSK-backed BMan pools, per-CPU NAPI on dedicated QMan channels, and FMan HW offloads (CC / HM / Policer / CEETM). The earlier DPDK DPAA PMD path was abandoned (RC#31: `dpaa_bus` probe globally disrupts kernel FMan interfaces); AF_XDP is the production kernel+VPP coexistence path. Design and milestone status: [specs/dpaa1-afxdp-modernization-spec.md](specs/dpaa1-afxdp-modernization-spec.md).
- **FMan hardware routing offload (FDO).** Routed IPv4 **and** IPv6 TCP/UDP unicast flows, NAT44/NAT66/PAT, 802.1Q VLAN pop/push/translate, PPPoE, L2 bridging/IRB, and CEETM hardware QoS (hierarchical shaping, DSCP/mark priority, WRED, WBFS, ingress policer) run in the Frame Manager and QMan — the CPU is bypassed for established flows while nftables conntrack stays authoritative. Enable per interface and per family: `set interfaces ethernet eth<n> offload ipv4` / `offload ipv6`. Measured (best of 5 TCP / best of 3 TRex, [benchmarks.md](benchmarks.md)) up to `9.42 / 9.90 Gbit/s` unidirectional (`18.4 / 18.9 Gbit/s` bidirectional at MTU 1500 / 9000), `6.08 Mpps` at 64 B (`19.60 Gbit/s` L2 / `99.3%` of 20G wire speed at 1518 B), and 3 Mpps hardware scaling up to `303,104` active flows at `0.0044%` loss (`<= 0.01%` criterion). Unsupported traffic (ICMP, fragments, helpers, NAT46/NAT64, unresolved neighbours) falls back to software automatically. Design: [specs/fdo-rewrite-spec.md](specs/fdo-rewrite-spec.md); full results: [benchmarks.md](benchmarks.md).

## Why VyOS?

**Zone-based firewall with nftables.** Interfaces join zones; policy applies per zone-pair. `set firewall zone DMZ from LAN firewall name LAN-DMZ-v4` replaces dozens of per-interface rules that multiply combinatorially as you add ports. Anyone who has managed large iptables rule sets knows exactly what that cost feels like.

**VPP userspace dataplane.** VyOS 1.5 ships VPP (Vector Packet Processing): a kernel-bypass data plane that batches 256 packets per poll cycle, reads hardware queues directly, and treats the Frame Manager as a co-processor. Critically, VPP is not all-or-nothing: only interfaces explicitly assigned to VPP use the VPP forwarding path. eth3/eth4 (10G SFP+) go to VPP; eth0-eth2 (RJ45) stay with the kernel for management and routing. VPP is off by default. See [plans/VPP.md](plans/VPP.md). The CAAM crypto engine accelerates the kernel's IPsec encryption.

**Native containerization via Podman.** Containers are first-class config-tree citizens: image, network, environment variables, volumes, ports, memory limits, all defined with `set container name ...` and committed alongside routing and firewall config. Run AdGuard, a monitoring agent, or a DDNS updater directly on the router. Roll it back if you regret it.

**CLI-first, text-based config.** The entire router state lives in `config.boot`: hierarchical, human-readable, diffable. A diff between two VyOS configs reads like plain English. No GUI-only system can match that at 2 AM when something is on fire.

**Transactional atomic commits.** Stage multiple changes, review with `compare`, apply with `commit`. If commit fails, nothing changes. `commit-confirm` provides automatic rollback on a timer. The number of network outages this design has prevented is unquantifiable. Use it.

**Full FRRouting integration.** BGP, OSPF, IS-IS, BFD, MPLS, VXLAN, segment routing, PIM: all in the config tree with proper dependency resolution at commit time. Full stack, no glue scripts, no surprises.

## License

VyOS Frontier is licensed under the
[GNU General Public License, version 2 or later](LICENSE)
(`GPL-2.0-or-later`), the same license as upstream vyos-1x and vyos-build.
Kernel sources and patches are `GPL-2.0-only` like the Linux kernel, and
individual files and imported material keep their own terms. See
[LICENSING.md](LICENSING.md) for the component map, provenance and unresolved
release-compliance questions. The full texts of identified SPDX licenses are
in [LICENSES/](LICENSES/).

**Disclaimer:** This project is provided *"as is"*, without warranty of any
kind, to the extent permitted by law. No affiliation with or endorsement by
Mono, NXP or VyOS is claimed.