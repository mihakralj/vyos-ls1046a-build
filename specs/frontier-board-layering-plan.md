# T-FR-P1: Frontier Multi-Board Layering Plan

## Goal

Separate board-specific hardware support (DTB, boot chain, SerDes/PHY quirks, fan/thermal control, and SoC kernel fragments) from the shared VyOS Frontier core (kernel build pipeline, `vyos-1x` patches, userland packages, VPP/DPDK, PQ crypto gates, VyView, and CI/release evidence) so a second platform can select its own support layer without copying or forking the core.

All platforms other than LS1046A remain **candidates, not supported platforms** until they pass board-specific boot, network, and offload qualification on real hardware.

## Layer split

```mermaid
flowchart TD
    Core["Frontier Core (arch-neutral / shared)"]
    Core --> KPipe["Kernel pipeline (resolved inputs, common patches, roundtrip/fixup gates)"]
    Core --> User["Userland & vyos-1x (PQ SSH/IPsec/WG, VPP, FRR, Suricata, VyView)"]
    Core --> CI["CI & Evidence (release-manifest, PQ8 crypto inventory, minisign)"]

    Core --> BoardSel{"BOARD=<id> selector"}
    BoardSel --> LS["boards/ls1046a/ (reference, qualified)"]
    BoardSel --> BPI["boards/bpi-r4/ (candidate, MT7988A PPE)"]
    BoardSel --> LX2K["boards/lx2160a/ (candidate, DPAA2)"]
    BoardSel --> X86["boards/x86-e810/ (candidate, AF_XDP/DPDK)"]
```

## Ownership boundary table

| Subsystem | Current path (LS1046A) | Target layer | Notes |
|---|---|---|---|
| Trixie build inputs (kernel, vyos-build, vyos-1x, packages) | `bin/ci-resolve-trixie-inputs.py` | **Core** | Resolved per build and shared across boards on the channel |
| Generic `vyos-1x` patches (PQ1–PQ3, VPP 26.10 plugins, DNS, HAProxy, update-check) | `data/vyos-1x-*.patch` | **Core** | Must not hardcode `fsl_dpa`, `/dev/mmcblk0`, or LS1046A port names |
| Board-specific `vyos-1x` patches (port order `027`, MOTD `012`, U-Boot `vyos.env` `011`/`021`/`028`, eMMC default `007`, DPAA1 MTU `069`) | `data/vyos-1x-*.patch` | **Board layer** (`boards/<id>/vyos-1x/`) | Applied only when `BOARD=<id>` is selected; `069` already guards on driver `fsl_dpa` |
| Kernel base fragments (`00-filesystems`, `02-module-signing`, netfilter/nft/WireGuard) | `kernel/common/vyos-base/` | **Core** | Arch-neutral VyOS runtime invariants |
| SoC/board kernel fragments (DPAA1/FMan/CAAM, SerDes, SFP, thermal/EMC2305) | `kernel/common/configs/` & `kernel/common/patches/board/` | **Board layer** (`boards/<id>/kernel/`) | Board selects its own `series`, config fragments, and OOT module list |
| Device trees, U-Boot boot scripts, `vyos.env`, MOK certs | `board/` | **Board layer** (`boards/<id>/boot/`) | U-Boot `booti` vs UEFI GRUB/systemd-boot selected by board manifest |
| Dataplane offload backend (`fdo.ko` + FMan PCD vs upstream `nf_flowtable` / PPE / DPAA2 / AF_XDP) | `kernel/fdo/` | **Backend module** (selected by board) | Core CLI/VyView reads the T-FR-P2 capability contract, never backend internals |
| Hardware daemons (EMC2305 fan PID, SFP LEDs) | `data/hooks/` & `data/vyos-1x-files/` | **Board layer** | Installed by board hook list; omitted on boards without those sensors |
| CI orchestration & release evidence (`ci-build-iso.sh`, `ci-verify-iso-manifest.py`, `ci_crypto_inventory.py`) | `bin/` & `.github/workflows/` | **Core** | Reads board-declared `REQUIRED_KMODS`, `REQUIRED_PACKAGES`, and boot-partition builder from `boards/<id>/board.env` |

## Board manifest contract (`boards/<id>/board.env`)

Each board layer provides a declarative manifest consumed by `bin/ci-*.sh`:

- `BOARD_ID` (e.g. `ls1046a`)
- `BOARD_ARCH` (`arm64` or `amd64`)
- `BOOT_MODEL` (`uboot-vyos-env`, `uboot-extlinux`, or `uefi-grub`)
- `KERNEL_CONFIG_DIR`, `KERNEL_PATCH_SERIES`, `OOT_MODULES` (e.g. `fdo` on LS1046A; empty on upstream-only boards)
- `VYOS1X_BOARD_PATCHES` (glob or list of board-only `vyos-1x` patches)
- `OFFLOAD_BACKEND` (`fdo-dpaa1`, `mtk-ppe`, `dpaa2-eth`, `xdp-generic`, or `none`)
- `REQUIRED_KMODS`, `REQUIRED_ROOTFS_FILES` (passed to `bin/ci-verify-iso-manifest.py`)

## Migration sequence (non-breaking)

1. **Extract `boards/ls1046a/board.env`** pointing at the existing paths (`kernel/common/patches/board/series`, `board/dtb/`, `kernel/fdo/`) with zero file moves so the LS1046A build remains byte-identical.
2. **Parameterize `bin/ci-verify-iso-manifest.py` and `bin/ci-build-iso.sh`** to read `BOARD_ID` (defaulting to `ls1046a`) for required kmods, DTB/FAT32 hybrid layout, and MOTD/boot hooks.
3. **Split `data/vyos-1x-*.patch`** into core vs `boards/<id>/` only when a second candidate board enters bring-up (`T-FR-P3`).
4. **Gate every candidate board** on its own hardware qualification record (`bin/qualify-iso.py`) before adding a CI release target.
