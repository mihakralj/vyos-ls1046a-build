# Board Boot Diagnostics (`board/BOOT-DIAGNOSTICS.md`)

Serial consoles during ARM64 bring-up love dramatic phrasing. Many messages scrolling past `ttyS0` at `115200` baud are harmless artifacts of generic Debian units probing buses absent on an NXP LS1046A; a few others tell you immediately why `eth3` vanished.

Use this triage table before chasing ghosts in kernel code. For the full boot chain from Reset Configuration Word (RCW) to `vyos-router.service`, see [`../plans/BOOT-PROCESS.md`](../plans/BOOT-PROCESS.md) and [`../INSTALL.md`](../INSTALL.md).

## Safe to Ignore (Expected or Cosmetic Messages)

| Serial / `dmesg` Line | Why It Appears on LS1046A |
| :--- | :--- |
| `smp_processor_id() in preemptible code: python3` | Production kernels set `# CONFIG_DEBUG_PREEMPT is not set` (`08-dpaa1.config`, saving ~20 s of boot spam); seeing this on a local kernel simply means `CONFIG_DEBUG_PREEMPT=y` was left enabled. |
| `could not generate DUID ... failed!` | Expected on stateless `nopersistence` USB live-boot sessions before `/config` exists. |
| `mount: /live/persistence/ failed: No such device` | Expected transient probe step during eMMC boot right before `live-boot` locates and mounts `mmcblk0p3` (`vyos-persistence`). Only investigate if `mmcblk0p3` never mounts afterward. |
| `WARNING failed to get smmu node: FDT_ERR_NOTFOUND` | U-Boot probes for an SMMU node omitted in the board DTB; harmless on our physical-DMA DPAA1 setup. |
| `PCIe: no link` / `disabled` | Normal whenever the right M.2 Key-E PCIe 3.0 x1 wireless slot (`pcie3`) is empty. |
| `bridge: filtering via arp/ip/ip6tables is no longer available` | Informational kernel banner; `br_netfilter` loads only on demand, and VyOS uses `nftables`. |
| `nfct v1.4.7: netlink error: Invalid argument` | Transient early-boot `conntrack` helper probe during TFTP/live init before netfilter modules settle. |
| `binfmt_misc.mount` `FAILED` | Stock Debian unit looking for `binfmt_misc` during minimal early boot; zero router impact. |
| `can't get pinctrl, bus recovery not supported` | `i2c-imx` notes that optional GPIO SDA-recovery pinctrl properties are omitted in `mono-gateway-dk.dts`. |
| `sfp-xfi0: deferred probe pending` | Standard Linux probe deferral while `i2c-mux@70` (`PCA9545`) and SFP cage GPIO lines finish initializing. |
| `fsl-fman-port ... incorrect qman-channel-id` | Non-fatal Offline/Host-Command (`OH`) port DT warning; active front-panel MAC interfaces (`eth0`..`eth4`) are unaffected. |

## Act on These (Real Boot or Build Faults)

| Serial / `dmesg` Line | Root Cause & Required Action |
| :--- | :--- |
| `/init: line 1365: can't open /tmp/custom_mounts.list` | Unpatched `initrd.img` missing chroot hook `data/hooks/92-livescripts-defensive-mount-list.chroot`; rebuild the initrd/ISO through the canonical CI setup script. |
| `Error -ENOENT ... 'net.core.default_qdisc=fq'` | Build-time Kconfig regression: `CONFIG_NET_SCH_FQ=y` was dropped from kernel config fragments (`kernel/AGENTS.md` invariant). |
| `fsl_dpaa_fman` or `fsl_dpa` missing `eth0`..`eth4` after boot | Core DPAA1 drivers were built as `=m` instead of `=y`, or `bman_fbpr` / `qman_fqd` / `qman_pfdr` reserved-memory nodes lost their `fsl,*` compatibles. Run `dpaa1-check` ([`../HWCTL.md`](../HWCTL.md)). |
| `Failed to load '/boot/vyos.env'` at U-Boot prompt | On the initial reboot after a fresh `install image` eMMC format, reboot once (known U-Boot `ext4load` quirk); if persistent, inspect `ext4ls mmc 0:3 /boot` per [`../INSTALL.md`](../INSTALL.md#troubleshooting). |

## Bench & Silicon Safety Rules

- **`eth0` is the SSH lifeline.** Run all dataplane, `AF_XDP`, and `pcd-snapshot` experiments on `eth3` or `eth4`, never `eth0`.
- **`eth3` and `eth4` are the 10G SFP+ test ports.** Use them for FDO (`S1`) and VPP (`S2`) throughput and offload qualification.
- **Warm reboots do not reset FMan silicon.** A soft `sudo reboot` leaves FMan Buffer Manager Interface (BMI) registers and 384 KiB MURAM state intact across Linux restarts. Always **cold-boot** (full power cut) before silicon experiments or paired benchmarks.
- **Verify against live hardware first.** Confirm posture with `sudo fdo-check`, `sudo firmware-check`, and `dpaa1-check` ([`../HWCTL.md`](../HWCTL.md)) before patching kernel code.
