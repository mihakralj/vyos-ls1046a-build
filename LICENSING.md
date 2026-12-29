<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
<!-- SPDX-FileCopyrightText: 2026 Miha Kralj -->

# Licensing and provenance

## Project license

VyOS Frontier is licensed under the GNU General Public License, version 2 or
(at your option) any later version (`GPL-2.0-or-later`). The full text is in
[LICENSE](LICENSE). This applies to project-owned material, including build and
CI scripts, tooling, tests, configuration and documentation, unless a file or
its origin states otherwise.

The project license follows the projects that this repository builds and patches:

| Upstream | License | Fit with `GPL-2.0-or-later` |
| --- | --- | --- |
| Linux kernel | `GPL-2.0-only` with `Linux-syscall-note` | Kernel-tree material is `GPL-2.0-only` (see below). `GPL-2.0-or-later` code can be combined with it and distributed under GPLv2. |
| [vyos-1x](https://github.com/vyos/vyos-1x) | `GPL-2.0-or-later`; `python/vyos/{config,configsession,configtree,opmode}.py` are `LGPL-2.1-or-later` | Same license as most vyos-1x files |
| [vyos-build](https://github.com/vyos/vyos-build) | `GPL-2.0-or-later` | Same license |

Project-owned code uses `GPL-2.0-or-later` rather than `GPL-2.0-only`
because it matches VyOS, can be distributed under GPLv2 with the kernel,
and permits combination with GPLv3 material. The kernel
community's `GPL-2.0-only` convention governs kernel code.

Kernel-specific material is licensed as follows:

- New files in the kernel tree, including [kernel/](kernel/), the FDO module
  and files that become kernel sources, should use `GPL-2.0-only`, or
  `GPL-2.0-or-later` where the target file already uses it, following the
  [kernel licensing rules](https://www.kernel.org/doc/html/latest/process/license-rules.html).
- A patch to an upstream file is licensed under that file's terms.
  Do not change the target file's SPDX line.
- Existing file-level identifiers, alternatives (`OR`) and exceptions are
  preserved as they are.

## SPDX license texts

The [LICENSES/](LICENSES/) directory contains the full SPDX license texts
identified in repository headers, including the deprecated `GPL-2.0` identifier
still used by kernel-style sources. It is not a declaration that all files
have been classified or that the repository is REUSE compliant.

## Component map

| Material | Evidence and current treatment |
| --- | --- |
| Linux kernel and [kernel/common/](kernel/common/) | The kernel as a whole is GPL-2.0-only, with an exception for the syscall interface. Individual files can carry different, compatible terms. For example, `dpaa_ceetm.c` is `GPL-2.0-only OR BSD-3-Clause`, while `dpaa_flavor.c` is `BSD-3-Clause OR GPL-2.0-or-later`. Preserve existing alternatives, notices and exceptions. |
| [FDO module](kernel/fdo/oot-modules/fdo/) | Files such as `fdo_main.c` identify `GPL-2.0`; its `MODULE_LICENSE("GPL")` is not a substitute for source licensing. Review each file and its history; do not convert the whole tree to a new expression. |
| [FDO UAPI header](kernel/fdo/oot-modules/fdo/include/uapi/linux/fdo/fdo.h) and [YNL schema](kernel/fdo/uapi/fdo.yaml) | Both currently say `GPL-2.0`; neither declares `Linux-syscall-note`. Their authorship, userspace reuse and the authority for any additional exception require separate review. |
| [VyOS integration](data/) | New project-owned files, such as those in [data/vyos-1x-files/](data/vyos-1x-files/), use `GPL-2.0-or-later` with the VyOS-style notice. A patch is licensed under the target upstream file's terms. For example, current upstream `vyos.config` and `vyos.configtree` identify LGPL-2.1-or-later; that does not classify every importing script or patch. |
| [Tests](tests/) | [tests/LICENSE](tests/LICENSE) contains GPLv2, and [tests/README.md](tests/README.md) records imported NXP ASK test scenarios from Mono's ASK repository. Other tests may have different origins or explicit notices. Check files individually rather than assigning one license to the whole directory. |
| Build scripts, standalone userspace, documentation and configuration | `GPL-2.0-or-later`. Imports, embedded code and existing file notices may impose different terms. |
| [strongSwan patches](data/strongswan-patches/), [libcli patches](patches/libcli/) and other imports | Preserve upstream authorship and notices. Trace each patch, target file and dependency to its actual source and terms; a patch can touch files with different licenses. |
| [decomp/](decomp/) and derived reference material | This area records firmware analysis and contains tracked derived listings. [Acquisition notes](decomp/00-acquisition.md) describe restrictions on the firmware blob, while [decomp/README.md](decomp/README.md) cautions against publishing derived disassembly listings. Distribution rights and the status of the tracked material need legal review. Do not assume that documentation or generated output is automatically independent or redistributable. |
| Binary and generated files | Audit origin, license, redistribution permission and corresponding source where applicable, including the tracked DTB, bytecode, generated patches and release contents. A binary's presence in Git does not establish redistribution permission. |

SPDX `OR` offers alternatives; `AND` requires compliance with all indicated
terms. Do not replace an `-or-later` or dual-license grant with `-only`, remove
copyright notices, or add an exception without establishing the necessary
rights. New kernel contributions should use GPLv2-compatible terms appropriate
to the actual target. The Linux syscall boundary does not by itself determine
the license of userspace code that incorporates or combines other material.

New files use `SPDX-License-Identifier: GPL-2.0-or-later`, except new kernel
files, which follow the kernel rules above. Project-owned code uses only
GPLv2-compatible terms. Commercial
relicensing requires the necessary rights from all relevant copyright holders.

## Metadata coverage

The current REUSE scan reports many files without copyright or license
metadata. It also interprets SPDX text emitted by two
[YNL tools](board/ynl/lib/) as invalid expressions, even though those
occurrences are inside Python strings. Review the actual origin of each file
and use suitable inline notices, sidecars or `REUSE.toml` entries; do not
invent copyright holders or assign licenses merely to make the scan pass.

## Provenance and open questions

- The repository's initial README identifies
  [huihuimoe/vyos-arm64-build](https://github.com/huihuimoe/vyos-arm64-build)
  as its origin. Contributions from that origin are licensed under
  `GPL-2.0-or-later`.
- [tests/README.md](tests/README.md) identifies the imported ASK test snapshot
  and distinguishes adapted harness code. This evidence does not establish
  ownership or the exact license of every test.
- [FDO Kconfig](kernel/fdo/oot-modules/fdo/Kconfig) calls the module a
  clean-room reimplementation. The repository also contains vendor references,
  imported tests and firmware analysis. Those facts alone neither prove nor
  disprove the Kconfig claim; review the actual development record before
  repeating it as a legal conclusion.
- The kernel ML-KEM-768 library
  ([mlkem.c](kernel/common/files/lib/crypto/mlkem.c)) is `GPL-2.0-only`. Its
  lattice arithmetic is ported from the
  [pq-crystals reference](https://github.com/pq-crystals/kyber) (commit
  `3edd5af5`, dedicated to the public domain under CC0 or Apache-2.0), and its
  Keccak-f[1600] round comes from the kernel's `GPL-2.0-or-later` SHA-3 code.
  The file header records both sources.
- Review contributor and employer rights, existing file-level grants, imported
  patches, the UAPI, firmware-derived material and the binary artifacts above.
  Git authorship, a sign-off, or a license identifier alone does not establish
  ownership or the right to relicense.

## Release source and notices

The build takes kernel source from Linux stable, applies repository patches
and fixups, resolves upstream VyOS sources, and installs packages from multiple
sources. The inputs and channel behavior are described in [versions.lock](versions.lock),
[the build workflow](.github/workflows/auto-build.yml),
[the kernel setup](bin/ci-setup-kernel.sh) and
[the VyOS setup](bin/ci-setup-vyos1x.sh). Rolling resolves some upstream
inputs at build time; a current branch name alone does not identify an old
release's exact source.

The publishing workflow lists the ISO, signatures, manifest and package/module
inventories as release assets, not a corresponding-source bundle. Inspection
of the `2026.12.19-0114-rolling` and `2026.12.19-0225-trixie` releases found
the same asset categories and no source bundle or source link in their release
notes. Their published package inventories include FDO modules, strongSwan,
OpenSSH, Squid, FRRouting, nftables and WireGuard tools in addition to the
kernel and vyos-1x; the trixie inventory includes `+vyos0` builds of several
packages. Their exact source packages and local modifications need separate
tracing. This observation does not establish whether source is available
elsewhere or whether a particular distribution violates a license.

Before representing a release as compliant, audit the exact image and all
distributed packages, firmware and notices. Establish the applicable license
terms, exact corresponding source and build/install scripts, access or written
offer and retention requirements; verify links and availability for both
channels. Check whether GPLv3 installation-information conditions apply to any
particular product and transaction. A package list, SBOM, source repository or
manifest alone does not prove that the complete corresponding source is
available. Obtain legal review of unresolved rights and distribution questions.

The intended destination for verified source bundles is the matching GitHub
release. The present build is not yet a complete source-bundle pipeline:

- The kernel and vyos-1x caches can replay binaries without retaining their
  assembled source trees. The strongSwan and OpenSSH builds also use temporary
  source trees or cached binary packages. Capture or reconstruct and verify
  the exact source for cache hits as well as fresh builds. For kernel and
  vyos-1x, require a matching source snapshot with each cached binary bundle;
  rebuild old binary-only cache entries. This cache change is not yet
  implemented.
- The sampled ISO `dpkg-status` files contain hundreds of installed packages.
  Resolve each relevant binary package to its exact source package and version,
  including local changes and required build/install scripts; a package name
  alone is insufficient.
- This branch removes automatic cleanup of old ISO releases so source can
  remain with its matching ISO. Existing deployed workflows may still remove
  old releases until updated; build artifacts also expire. Verify release
  retention for the full applicable period before relying on GitHub Releases.
- Do not publish private keys, firmware blobs, restricted derived material or
  third-party sources without verified redistribution rights. A blind archive of
  the workspace is not an acceptable source bundle.

The first planned bundle is limited to kernel and vyos-1x inputs and must be
explicitly marked incomplete; it cannot establish compliance for the full ISO.

### Stock VPN packages

The [ARM64 package pins](data/vpn-packages.json) identify the exact vendor
Headscale DEB and the Tailscale source commit, toolchain and
[patch series](data/tailscale/series) the build uses. Both upstream projects
are BSD-3-Clause; the Frontier Tailscale patches inherit that license. The
image retains Headscale's packaged copyright file, and the source-built
Tailscale package ships upstream's `LICENSE` (as `copyright`), `PATENTS` (as
`copyright.PATENTS`) and dependency inventory (as `copyright.licenses.md`),
named so VyOS's rootfs excludes, which keep only `copyright*` and `README*`
under `/usr/share/doc`, retain them. All three are verified in the image.
The [Tailscale dependency inventory](https://github.com/tailscale/tailscale/blob/bd219a1824803eebe7d61aa7454d94c684f2d22d/licenses/tailscale.md)
and the [Headscale release](https://github.com/juanfont/headscale/releases/tag/v0.29.9)
are starting points for reviewing the bundled dependency terms and notices,
not proof that redistribution of the full image is cleared.

## Contributions

See [CONTRIBUTING.md](CONTRIBUTING.md) for the Developer Certificate of Origin
check and its limitations. The check applies to future pull requests, not as a
retroactive certification of existing history.

## References

- [Linux kernel licensing rules](https://www.kernel.org/doc/html/latest/process/license-rules.html)
- [GNU GPL version 2](https://www.gnu.org/licenses/old-licenses/gpl-2.0.html)
- [GNU license compatibility list](https://www.gnu.org/licenses/license-list.html)
- [REUSE specification](https://reuse.software/spec-3.3/)
