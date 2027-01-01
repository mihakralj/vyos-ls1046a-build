# EFI Firmware for the Mono Gateway: Strategy, Specification and Plan

Goal: firmware that starts any operating system through standard UEFI, so VyOS, OpenWrt and OPNsense can each be the only system on a Mono Gateway or all share one.

Status: proposal. VyOS has started through EFI on a board running the current Mono firmware, and all three systems start in an emulator (§3). Two firmware faults must be fixed first: EFI programs cannot load files from eMMC, and the board does not restart promptly after an EFI boot (§3.3). Installing and signing payloads is covered by [`UNIFIED-INSTALL-PLAN.md`](UNIFIED-INSTALL-PLAN.md).

## 1. Summary

- The U-Boot already on the boards contains a UEFI implementation. It needs configuration changes, one watchdog patch and new default settings, not a replacement. Two changes are essential: `CONFIG_EFI_LOADER_BOUNCE_BUFFER`, and a `psci` node in U-Boot's own device tree.
- One EFI partition on the eMMC holds a small shared menu, systemd-boot, and one directory per system.
- The firmware knows nothing about any particular system. Adding, removing or upgrading one changes only files on the EFI partition.
- Each system ships its own device tree. U-Boot adds the board-specific values before the kernel starts.
- Failed upgrades return to the previous version of the same system. If nothing starts, the board falls back to recovery Linux in NOR.
- The work outside the firmware is larger than the work inside it: OpenWrt needs EFI enabled in its kernel, and all three need their upgrade tools to write EFI boot entries.

```mermaid
flowchart TD
    ROM["Boot ROM, TF-A"] --> UB["U-Boot: UEFI, watchdog on"]
    UB -->|"BootNext or BootOrder"| SDB["systemd-boot menu on the EFI partition"]
    UB -->|"no EFI entry starts"| LEG["Old boot command, during migration"]
    LEG -->|fails| REC["Recovery Linux in NOR"]
    SDB --> V["VyOS kernel"]
    SDB --> W["OpenWrt kernel, slot A or B"]
    SDB --> F["FreeBSD loader.efi"]
    F --> O["OPNsense kernel from ZFS"]
```

## 2. Strategy

### 2.1 Principles

1. **Standard interfaces.** Follow UEFI and Arm's EBBR rules, so a system that boots on other EFI boards needs little Mono-specific work.
2. **No system-specific firmware settings.** Mono's `firmware update` resets the U-Boot settings unless `--preserve-env` is given. Today that removes a custom `bootcmd`. With this design the factory settings are enough to boot.
3. **Always a way back.** Recovery stays in NOR, outside every system's reach, and is the last step of the boot command.
4. **Old installs keep working.** New firmware must still start today's VyOS, OpenWrt and OPNsense disks.
5. **Upstream first.** Board changes go to `meta-mono`; general fixes go to U-Boot, OpenWrt and FreeBSD.

### 2.2 Choices

| Question | Choice | Reason |
|---|---|---|
| Firmware base | Keep U-Boot | It already initialises the board and has UEFI. An EDK2 port would need new drivers for this SoC and gives little more |
| Boot menu | systemd-boot | Calls U-Boot's device-tree fixup, counts failed boots, and can start both Linux and FreeBSD's loader |
| Why not GRUB | Rejected as the shared menu | Upstream GRUB does not call the fixup, so its `devicetree` command loses MAC addresses and other board values |
| Why not U-Boot's own menu | Kept as a backup only | Its entries live in EFI variables, which a running system cannot save (§4.3) |
| Device tree | One per system | The systems use different network drivers and bindings. VyOS's and OPNsense's files differ on hundreds of lines |
| Boot switch | NOR | Keeps the firmware off the disk being repartitioned |

## 3. Evidence

### 3.1 What the current firmware has

Source: Mono firmware 2026.09.2, U-Boot 2026.04 at NXP commit `6eeef838dac4`, with Mono's patches.

| Item | State | Effect |
|---|---|---|
| `bootefi`, EFI boot manager, `eficonfig` | Present | EFI can start today |
| Device-tree fixup protocol | Present, classic identifier | Matches systemd-boot |
| EFI variables | File `ubootefi.var` on the EFI partition | Survive reboot when U-Boot writes them |
| FAT rename | Present | Needed for boot counting |
| `CONFIG_EFI_LOADER_BOUNCE_BUFFER` | Off | EFI programs cannot load files from eMMC (§3.3) |
| `efidebug` | Missing | Entries cannot be created from scripts |
| Heap | `0x102000`, about 1 MiB | Small; enough in the emulator |
| Settings | One 8 KiB copy at `0x300000` | A power cut while writing loses them |
| Watchdog | Off; the driver option depends on i.MX | A hang needs a power cycle |
| Recovery image signature | Not checked at boot | Only checksums protect it |

### 3.2 Emulator tests

U-Boot from the same source was built for an emulated ARM64 machine. One disk held a 24-entry GPT, one EFI partition with systemd-boot 252, and a FreeBSD partition.

| Test | Result |
|---|---|
| VyOS kernel and initramfs from the current rolling image | Starts; reaches the live-boot scripts (no root disk was provided) |
| OpenWrt 25.12.7 generic ARM64 | Starts; reaches its console prompt |
| FreeBSD 15.1, through systemd-boot and `loader.efi` | Starts; reaches user space |
| Device tree from the EFI partition | Used by Linux (marker visible); FreeBSD reports the EFI-provided tree |
| 1 MiB and 32 MiB heap | VyOS and FreeBSD start with both; OpenWrt was tested with 1 MiB |
| One-time start with `BootNext` | Works |
| New entry that crashes, limited to two attempts | Third start uses a working entry |
| Same, with the default limited to one system | Third start uses the older version of that system, not another system |

Limits: the emulator has none of the board's network, eMMC or CAAM hardware. FreeBSD was the standard release, not OPNsense's `GATEWAY` kernel. OpenWrt was the generic build, not Mono's.

### 3.3 Board tests

Board: Mono Gateway, firmware 2026.09.2, VyOS `2026.12.31-2221-rolling`, warm reboots. Nothing was saved in the U-Boot settings.

**Through systemd-boot: fails.** The menu appears, then loading the kernel stops with repeated `Cannot use 64 bit addresses with SDMA`, and the board hangs until a power cycle.

- Cause: the board has memory above 4 GiB, and U-Boot's EFI code hands out the highest free memory first. The eMMC driver (`fsl_esdhc.c`) uses a DMA mode limited to 32-bit addresses. It prints the message and continues with a cut-off address, so data goes to the wrong place in memory.
- Fix: `CONFIG_EFI_LOADER_BOUNCE_BUFFER=y` copies disk data through a buffer below 4 GiB. NXP sets it for its own LS1046A reference board (`ls1046ardb_tfa_defconfig`); Mono's configuration does not. The fix compiles but has not been run on a board.
- Until it is fixed, do not let EFI programs write to eMMC on this board. The same limit could write wrong data.

**Kernel started directly by `bootefi`: works.** U-Boot loaded the kernel, initramfs and device tree itself, below 4 GiB:

```
load mmc 0:2 0xa0000000 /efitest/Image
load mmc 0:2 0xa8000000 /efitest/initrd.img
load mmc 0:2 0x88000000 /efitest/test.dtb
bootefi 0xa0000000:<size> 0xa8000000:<size> 0x88000000
```

| Check | Result |
|---|---|
| Device tree compared with `booti` | Same, except the test marker, `/chosen` and the initramfs reservation |
| Memory | Both banks present; BMan, QMan, `usdpaa-mem` and `ramoops` regions reserved with the same sizes |
| CPUs | 4 online |
| Network | 5 ports, MAC addresses present |
| `fdo-check` | 46 of 46 |

**Restart after an EFI boot: does not work.** Linux shut down cleanly and printed `reboot: Restarting system`, then nothing for more than 100 seconds. The board was later found in U-Boot, probably reset by the hardware watchdog, which Linux sets to 128 seconds at shutdown.

- Cause, from the source: after an EFI boot, Linux restarts through U-Boot's EFI reset call. That call uses PSCI only if U-Boot found a `psci` node in its own device tree. Mono's U-Boot tree has none, so the call does nothing and loops forever. Power-off uses the same path.
- Fix: add the standard `psci` node (`method = "smc"`) to `mono-gateway-dk.dts` in U-Boot. Not built or tested yet.
- Workaround on current firmware: the kernel option `efi=noruntime`, which makes Linux call PSCI itself. Not tested.

### 3.4 Mono firmware build

The board's U-Boot was also built with the options in §4.1. It compiles. `u-boot.bin` grows from 945,888 to 1,059,184 bytes. The firmware package holding it is 1,002,888 bytes today in a 2 MiB window, so it still fits. This build has not been started on a board.

### 3.5 Open question: FreeBSD's loader

The OPNsense build file says `loader.efi` is "broken on this SoC" and gives no reason or log. The eMMC fault in §3.3 is a likely cause, because `loader.efi` also reads the disk through U-Boot's EFI calls. This is an inference: `loader.efi` has not been run on the board. Stage 3 must retest it with the fixed firmware before changing anything in FreeBSD.

## 4. Firmware specification

"Must" marks a requirement for calling a firmware release EFI-ready.

### 4.1 U-Boot configuration

| Option | Value | Purpose | Level |
|---|---|---|---|
| `CONFIG_EFI_LOADER_BOUNCE_BUFFER` | `y` | Lets EFI programs read and write eMMC (§3.3) | Must |
| `CONFIG_SYS_MALLOC_LEN` | `0x2000000` | 32 MiB heap for FAT and EFI work | Must |
| `CONFIG_CMD_EFIDEBUG`, `CONFIG_CMD_NVEDIT_EFI` | `y` | Create and inspect boot entries | Must |
| `CONFIG_ENV_REDUNDANT` | `y` | Two copies of the settings | Must |
| `CONFIG_ENV_OFFSET_REDUND` | `0x310000` | Second copy, in the next erase block of the existing 1 MiB window | Must |
| `CONFIG_EFI_RT_VOLATILE_STORE` | `y` | Lets a running system set variables in RAM | Should |
| `CONFIG_BOOTSTD_FULL`, `CONFIG_CMD_BOOTMENU` | `y` | Backup menu and diagnosis | Should |
| `CONFIG_EFI_SET_TIME` | `y` | Standard clock call | Should |
| `CONFIG_ZSTD` | `y` | Compressed payloads | May |
| `CONFIG_EFI_HTTP_BOOT`, `CONFIG_CMD_WGET` | `y` | Start an installer from the network | May |

The two-copy format differs from the current one-copy format. The release must therefore convert existing settings (`CONFIG_ENV_REDUNDANT_UPGRADE` exists for this and needs testing), and `fw_env.config` must change in recovery and in every system at the same time. A system still using the old file could write a copy that U-Boot ignores or rejects.

U-Boot's own device tree must also contain a `psci` node, so that restart and power-off work after an EFI boot (§3.3).

### 4.2 Default boot command

The logic, in order:

1. If a legacy choice is set (`mono_legacy=1`), run the old command.
2. Start the EFI boot manager: `BootNext`, then `BootOrder`, then `\EFI\BOOT\BOOTAA64.EFI`.
3. If it returns, run the old boot command when one exists.
4. If that returns, run `recovery`.

```
bootcmd=if test "${mono_legacy}" = 1; then run legacy_boot; fi; bootefi bootmgr; run legacy_boot; run recovery
```

`legacy_boot` must detect today's three layouts: `/boot/vyos.env`, `/boot/extlinux/extlinux.conf`, and `kernel.img` with `dtb/`. The command above is a design, not yet tested. USB must not be tried automatically, so a forgotten stick cannot replace the installed system.

### 4.3 EFI variables

U-Boot saves variables to a file on the EFI partition. A running system can read them but cannot save changes. Tools such as `efibootmgr` and `bootctl set-default` therefore do not work permanently from Linux or FreeBSD.

Consequence: running systems must use files on the EFI partition, never EFI variables, to change boot behaviour. Moving variables into secure storage through OP-TEE would remove this limit, but adds a trusted component and is not needed.

### 4.4 Device tree

1. Each entry names its own tree with `devicetree`.
2. systemd-boot passes it to U-Boot's fixup before starting the kernel.
3. The fixed tree must match the one `booti` produces today, apart from `/chosen` and values that change on every boot.

U-Boot fills in MAC addresses, both memory banks, the FMan microcode, the CPU start method, SFP port modes, stream IDs, and BMan/QMan portal versions. Losing any of these breaks networking or leaves one CPU running.

BMan and QMan memory nodes have a size but no address, so U-Boot does not reserve them. Linux places them itself, as it does with `booti`.

### 4.5 Watchdog

| Phase | Who keeps it running |
|---|---|
| U-Boot, menu, kernel load | U-Boot, 120 seconds (hardware limit 128) |
| Kernel start | Kernel driver |
| Running system | The system's own service |

- U-Boot's `IMX_WATCHDOG` driver already contains code for this chip family, but Kconfig allows it only on i.MX. A small patch is needed.
- VyOS is ready: the driver is built in, continues a running watchdog, and systemd refreshes it.
- OpenWrt's board kernel has the driver built in. Continuing a running watchdog must be checked.
- OPNsense is not ready. FreeBSD's driver is in the 32-bit ARM tree and was not found in the ARM64 build list. Its handling of this chip's register byte order must also be checked.

Until all three pass, the watchdog must stay a setting that is off by default. A watchdog nobody refreshes would reboot a healthy router about every two minutes.

### 4.6 Recovery

Recovery Linux needs these additions. Its image uses 94% of its 24 MiB window.

- `mono-install` and `mono-boot` (§5.4).
- Read and write access to the EFI partition (FAT).
- `fw_env.config` for two settings copies.
- NVMe support, if space allows.

If it outgrows the window, 32 MiB of NOR above `0x2000000` is unused.

### 4.7 Security

The first release does not include Secure Boot. EFI variables sit in an ordinary file, so any system could replace the keys and the check would prove nothing. Real protection has to start in the chip's boot ROM and needs a separate decision, because fuses cannot be undone. Stage 6 covers it, starting with a signed recovery image.

## 5. Disk specification

### 5.1 Rules for every layout

- At most 24 GPT entries, so the table ends by 4 KiB and does not overwrite the eMMC boot loader.
- Nothing but Mono's firmware tool writes between 4 KiB and 32 MiB. OPNsense's boot record at `0x7FF000` is a known exception until it moves to EFI entries.
- New layouts start at 64 MiB.
- Partitions are found by name, never by number or sector.

### 5.2 Shared layout for three systems

The eMMC has 62,160,896 sectors (29.6 GiB).

| Name | Size | Content |
|---|---:|---|
| `mono-esp` | 512 MiB | FAT32: menu, entries, Linux kernels, device trees |
| `vyos` | 10 GiB | ext4 with all VyOS images |
| `openwrt-a` | 1 GiB | OpenWrt slot A |
| `openwrt-b` | 1 GiB | OpenWrt slot B |
| `openwrt-data` | 2 GiB | OpenWrt settings and data |
| `opnsense` | 14 GiB | ZFS pool |
| Unused | About 1 GiB | Reserve |

One VyOS image needs about 73 MB on the EFI partition, because EFI needs the unpacked 41 MB kernel. Three VyOS images, two OpenWrt kernels and the FreeBSD loader fit in 512 MiB.

A user who wants one or two systems gets the same layout without the unused partitions, and the remaining space goes to the chosen system. Adding a system later is possible only if space was left free, because ZFS and a mounted ext4 cannot simply be shrunk. The installer must say so before writing.

An NVMe drive can hold any system's data partition later. U-Boot has an NVMe driver built in, but starting from NVMe has not been tested.

### 5.3 EFI partition contents

```
/EFI/BOOT/BOOTAA64.EFI              systemd-boot, the default start file
/EFI/mono/systemd-bootaa64.efi      the same file, for a named entry
/EFI/opnsense/loader.efi            FreeBSD loader
/loader/loader.conf                 default system and timeout
/loader/entries/vyos-<image>.conf   one file per VyOS image
/loader/entries/openwrt-a.conf      one file per slot
/loader/entries/openwrt-b.conf
/loader/entries/opnsense.conf
/vyos/<image>/                      Image, initrd.img, board.dtb
/openwrt/a/  /openwrt/b/            Image, board.dtb
/opnsense/                          board.dtb
```

Ownership:

- A system writes only its own directory and its own `<name>-*` entries.
- `loader.conf` and the menu are changed only by `mono-boot` or `mono-install`.
- New files are written under a temporary name, flushed, then renamed. The entry file is written last.
- The partition is mounted only while it is being changed.

Example entries:

```
title      VyOS 2026.12.31-2221-rolling
sort-key   vyos
version    2026.12.31-2221
linux      /vyos/2026.12.31-2221-rolling/Image
initrd     /vyos/2026.12.31-2221-rolling/initrd.img
devicetree /vyos/2026.12.31-2221-rolling/board.dtb
options    <the options VyOS uses today>
```

```
title      OPNsense
sort-key   opnsense
efi        /EFI/opnsense/loader.efi
devicetree /opnsense/board.dtb
```

### 5.4 Choosing a system: `mono-boot`

One small script with the same commands in every system and in recovery.

| Command | Action |
|---|---|
| `mono-boot list` | Show systems, versions and remaining attempts |
| `mono-boot default <system>` | Set `default <system>-*` in `loader.conf` |
| `mono-boot next <system>` | Start another system once |
| `mono-boot confirm` | Mark the running version as good |

`next` writes a request file to the EFI partition. U-Boot reads it, deletes it, and sets `BootNext`. The request must be deleted before the start, so a failure cannot repeat. `BootNext` is tested; the request file is not.

The menu is also available on the serial console. It waits three seconds.

### 5.5 Rollback

1. An upgrade adds an entry named with three attempts, for example `vyos-<image>+3.conf`.
2. systemd-boot lowers the number before every start.
3. After a successful start, the system runs `mono-boot confirm`, which removes the number.
4. At zero, systemd-boot sorts the entry last and starts the previous version of the same system.

| System | "Successful" means | Previous version |
|---|---|---|
| VyOS | Configuration loaded without errors | Previous image |
| OpenWrt | Boot finished and network is up | Other slot |
| OPNsense | Configuration loaded and web service is up | Previous ZFS boot environment |

OPNsense differs. Its kernel is inside ZFS, so its loader file rarely changes and systemd-boot cannot choose the kernel. A counted entry must therefore pass the boot environment to use. How to do that is open; FreeBSD's one-time boot environment is the first candidate. OPNsense keeps its existing record until this is proven.

A crash is counted at once. A hang is counted only after a power cycle or a watchdog reset.

## 6. Changes per project

| Project | Change | Size |
|---|---|---|
| `meta-mono` U-Boot | Options and `psci` node (§4.1), boot command (§4.2), watchdog patch (§4.5) | Small |
| `meta-mono` recovery | Tools, FAT access, new settings file | Small |
| VyOS (this repository) | Write entries on image add, delete, rename and default change; copy kernel options; replace `vyos_try` with `mono-boot confirm` | Medium |
| OpenWrt | Enable `CONFIG_EFI` and `CONFIG_EFI_STUB` in the board kernel; find slots by name in `sysupgrade`, which now checks fixed sectors; write entries | Medium |
| OPNsense | Diagnose `loader.efi`; build an EFI image; ship the device tree on the EFI partition; watchdog driver; rollback with ZFS | Large |
| Shared repository | `mono-boot`, `mono-install`, emulator tests | Medium |

VyOS already requires a hook here: it stores kernel options in GRUB's files, which this boot path never reads. The same hook that fills `/boot/vyos.env` today can write the EFI entry.

## 7. Plan

Firmware and single-system work comes first. Sharing a disk depends on both.

| Stage | Work | Finished when |
|---|---|---|
| 0. Prove on today's firmware | Done: VyOS starts through `bootefi` (§3.3) | Device tree, memory, CPUs, ports and `fdo-check` match `booti` |
| 1. Test firmware | Build §4.1 and §4.2; start it from the eMMC through the boot switch, NOR untouched | Existing systems still start; systemd-boot loads VyOS from eMMC after a cold boot; settings survive a power cut |
| 2. VyOS native EFI | Hook, `mono-boot`, rollback | Upgrade, rollback and rename work three times each |
| 3. OpenWrt and FreeBSD | OpenWrt kernel options and slot names; capture and fix the `loader.efi` failure | Each starts alone through EFI on a board |
| 4. Watchdog | U-Boot patch, FreeBSD driver | A forced hang recovers on all three; no resets in 24 hours idle |
| 5. Three systems | Shared layout and installer | All tests in §8 pass |
| 6. Release and later work | Official Mono firmware; signed recovery image; NVMe | Firmware updates keep every system bootable |

Stages 2 and 3 can run at the same time. If `loader.efi` cannot be fixed, VyOS and OpenWrt can still share a board, and OPNsense stays a single-system install using its current boot method.

### 7.1 Safe firmware testing

- Test firmware goes to the eMMC firmware area only. The boot switch selects it, and NOR keeps the known-good copy with recovery.
- Before the first write, back up the first 32 MiB of the eMMC and the NOR settings.
- Writing test firmware must skip the first 4 KiB, or it destroys the partition table.
- NOR is updated only after stage 1 has passed on two boards.

## 8. Acceptance tests

| # | Test | Where |
|---|---|---|
| 1 | Each system starts from one shared disk | Emulator, then board |
| 2 | Fixed device tree matches `booti` | Board |
| 3 | Memory map keeps both banks and all reserved regions | Board |
| 4 | Changing the default, and one-time start, from every system | Emulator, then board |
| 5 | Broken upgrade returns to the previous version of the same system | Emulator, then board |
| 6 | Power cut while writing an entry, the counter or the settings | Emulator for files, board for settings |
| 7 | EFI partition erased: the board reaches recovery | Emulator, then board |
| 8 | Upgrade of one system leaves the other two unchanged (checksums) | Emulator, then board |
| 9 | `firmware update` without `--preserve-env`: everything still starts | Board |
| 10 | Old VyOS, OpenWrt and OPNsense disks start on new firmware | Board |
| 11 | Forced kernel hang recovers | Board |
| 12 | Restart and power-off work after an EFI start of each system | Board |
| 13 | Network speed and offload match a `booti` start | Board |

The emulator tests should run in CI for every change to the firmware, `mono-boot` or an entry format.

## 9. Risks

| Risk | Likelihood | Handling |
|---|---|---|
| `loader.efi` still fails with fixed firmware | Medium | Stage 3 starts with diagnosis; the other systems do not depend on it |
| EFI partition damaged, so no system starts | Low | Recovery in NOR can rebuild it; it is mounted only for changes |
| Settings format change locks out an old system | Medium | Convert automatically; test old systems on new firmware before release |
| Watchdog resets a healthy router | Medium | Off by default until stage 4 passes |
| One system overwrites another | Low | Name-based ownership and test 8. A root user can still do it; the systems are not isolated from each other |
| eMMC too small or worn by three systems | Medium | Fixed sizes; keep logs small; NVMe later |
| A project does not accept the changes | Medium | Each stage is useful alone; old boot methods remain |

## 10. Decisions needed

1. **Work with Mono on the firmware?** The changes belong in `meta-mono`, and official releases are signed with Mono's key. Recommendation: propose them after stage 1, with board results.
2. **Default partition sizes** (§5.2). Recommendation: as listed.
3. **How many systems by default?** Recommendation: one, with sharing as an explicit choice.
4. **Where `mono-boot` and `mono-install` live.** Recommendation: one neutral repository.
