# The Starting Gate: Bringing Mainline VyOS Up on LS1046A Silicon

Drop a generic ARM64 VyOS ISO onto an NXP LS1046A board and you get a quiet serial cable and dark RJ45 LEDs. Thirteen separate assumptions broke out of the box.

Loud crashes are polite; they hand you a stack trace and go home. Embedded bring-up bugs prefer stealth. Several defects below let the router boot to a cheerful prompt while running all four Cortex-A72 cores at `700 MHz`, dropping `eth2` link negotiation, or scrambling front-panel port order without a single complaint in `dmesg`.

| # | Symptom on First Contact | Root Cause | Surviving Engineering Fix |
| :--- | :--- | :--- | :--- |
| **1** | **No eMMC storage (`mmcblk0` absent)** | Generic VyOS ARM64 defconfig omitted `CONFIG_MMC_SDHCI_OF_ESDHC` | Built `CONFIG_MMC_SDHCI_OF_ESDHC=y` into kernel config fragments |
| **2** | **Zero Ethernet interfaces** | Mainline DPAA1 complex (`FMan`, `QMan`, `BMan`, XGMAC MDIO) disabled | Enabled `FSL_FMAN=y`, `FSL_DPAA=y`, `FSL_DPAA_ETH=y`, `FSL_BMAN=y`, `FSL_QMAN=y`, `FSL_XGMAC_MDIO=y` |
| **3** | **Dead serial console** | Stock ARM64 image assumed SBSA `ttyAMA0` (PL011) instead of `ttyS0` (8250 DUART) | Patched VyOS console defaults (`vyos-1x-001`) and added `earlycon=uart8250,mmio,0x21c0500` |
| **4** | **CPU stuck at `700 MHz` (instead of `1.6 GHz`)** | `CONFIG_QORIQ_CPUFREQ=m` loaded too late after clock gating | Built `CONFIG_QORIQ_CPUFREQ=y` with `CONFIG_CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y` |
| **5** | **`eth2` (right RJ45) refuses link** | Generic PHY driver lacked MaxLinear SGMII autonegotiation errata handling | Built `CONFIG_MAXLINEAR_GPHY=y` for the three `GPY115C` copper PHYs |
| **6** | **Both 10G SFP+ cages dark** | Missing `phylink`, SFP cage bus state machine, and Lynx SerDes PCS/CDR drivers | Built `CONFIG_SFP=y`, `CONFIG_PHYLINK=y`, `CONFIG_PHY_FSL_LYNX_28G=y`, `CONFIG_PHY_FSL_LYNX_10G_CDR=y` and wired `sfp-xfi0`/`sfp-xfi1` in DTS |
| **7** | **Scrambled front-panel port names** | FMan MACs probe in CCSR hex address order (`e2000`, `e8000`, `ea000` -> `1, 2, 0, 3, 4`) | Deterministic FMan DT unit-address sort in `ifname_store.py` (`vyos-1x-027`) mapping `eth0..eth4` left-to-right |
| **8** | **Installed system fails to auto-boot** | Stock `install image` writes x86/EFI GRUB configs (`bootefi` OOMs on DPAA1 reserved memory) | Added [`board/scripts/vyos-postinstall`](board/scripts/vyos-postinstall) writing `/boot/vyos.env` + NOR `fw_setenv` for direct `booti` |
| **9** | **Jumbo frames rejected above 1500 MTU** | Kernel cmdline used wrong module prefix (`fman.` instead of `KBUILD_MODNAME`) | Set `fsl_dpaa_fman.fsl_fm_max_frm=9600` in U-Boot `bootargs` (unlocking up to `9578` MTU on kernel ports) |
| **10** | **Installed router thinks it is a Live USB** | `is_live_boot()` checked for GRUB-injected `BOOT_IMAGE=` | Patched live-boot check (`vyos-1x-009`) to match `vyos-union=/boot/` |
| **11** | **Reboot triggers `kexec` hang on DPAA1 portals** | `live-build` overwrote `/dev/null` mask symlink, re-enabling `kexec-load` | Chroot hook removes SysV/systemd `kexec` units so every reboot runs a clean U-Boot hardware init |
| **12** | **No QSPI NOR flash access (`/proc/mtd` empty)** | `CONFIG_SPI_FSL_QUADSPI` unset, breaking `fw_printenv` / `fw_setenv` | Built `CONFIG_SPI_FSL_QUADSPI=y` and mapped all 8 `mt25qu512a` partitions in [`mono-gateway-dk.dts`](board/dtb/mono-gateway-dk.dts) |
| **13** | **VPP ports reject jumbo MTUs** | `AF_XDP` zero-copy frames must fit inside a single contiguous VPP/XSK buffer | Enforced `1766` MTU guard on VPP-assigned ports (`vyos-1x-069`) while keeping `9000+` MTU on kernel/FDO ports |

For the full architectural postmortem, driver archaeology, and kernel config invariants behind each row, read **[`plans/PORTING.md`](plans/PORTING.md)**.
