# Unified Install Plan: Any OS on the Mono Gateway

Goal: one signed installer puts VyOS, OpenWrt or OPNsense on the Mono Gateway, switches between them, and always leaves a working recovery path. Each OS keeps its own upgrade tool.

Status: proposal. No code is written. Items marked **Decide** need an owner's answer before the stage that uses them.

## 1. Summary

- Unify four things: the rules for the eMMC firmware zone, the release manifest, the installer, and the rollback behaviour.
- For a single system, keep its native partition layout and upgrade tool. A board shared by two or three systems uses the shared layout in [`MONO-EFI-FIRMWARE.md`](MONO-EFI-FIRMWARE.md).
- Run the installer from the recovery Linux already in NOR. A USB stick is the second route, for boards without a network or with old firmware.
- Start with the U-Boot already on the boards. UEFI and multi-system boot are specified in [`MONO-EFI-FIRMWARE.md`](MONO-EFI-FIRMWARE.md).

```mermaid
flowchart TD
    FW["NOR: TF-A, U-Boot, recovery Linux"] --> INST["mono-install (from recovery or USB)"]
    IDX["Signed manifests: VyOS, OpenWrt, OPNsense"] --> INST
    INST --> EMMC["eMMC: one OS in its native layout"]
    INST --> ENV["U-Boot settings for that OS"]
    EMMC --> UP["Native upgrades: add system image, owut, opnsense-update"]
    ENV --> FB["Boot failure: previous version, then recovery"]
```

## 2. Current state

Read from the boards' firmware binaries and the three source trees.

| | VyOS | OpenWrt (`we-are-mono/openwrt`, `mono`) | OPNsense (`opnsense-deps`) |
|---|---|---|---|
| Install today | `install image` from USB, or `INSTALL-DIRECT.md` | Two `dd` commands from recovery | Raw disk image |
| GPT entries | 4 | 8 | Not checked |
| First partition | 64 MiB | 32 MiB | 32 MiB |
| Layout | p1 BIOS boot, p2 EFI, p3 ext4 with all images | p1/p2 slot A, p3/p4 slot B, p5 data | FAT boot partition, ZFS root |
| Kernel start | `booti`, driven by `/boot/vyos.env` | extlinux through `sysboot` | `booti` of `kernel.img` from FAT |
| Upgrade | `add system image` | `sysupgrade` / `owut` | OPNsense updates plus `mono-upgrade` |
| Rollback | `vyos_try` in the U-Boot settings | `bootcount`, `upgrade_available`, `altbootcmd` | Record on the eMMC at `0x7FF000` |
| Boot switch | NOR | eMMC in the vendor guide | eMMC settings are the ones edited |

Firmware facts:

- `CONFIG_BOOTCOUNT_LIMIT` is compiled into both bench boards' U-Boot (2025.04 and 2026.04). The counter lives in the U-Boot settings, counts only while `upgrade_available=1`, and does nothing until `bootlimit` is set.
- The U-Boot settings are one 8 KiB copy at `0x300000` of the medium selected by the boot switch. There is no second copy.
- The U-Boot watchdog is off. The boot counter alone cannot recover a hang, only a reset.
- UEFI boot is compiled in. VyOS starts through it on a board when U-Boot loads the files; EFI programs cannot yet load files from eMMC.
- Recovery Linux 2026.09.2 has `curl`, `openssl`, `mkfs.ext4`, `resize2fs`, `parted`, SSH and `fw_setenv`. It has no `sgdisk`, `zstd`, `minisign`, squashfs or ZFS. Version 2026.08.2 also lacks SSH and `fw_setenv`.
- NOR has 32 MiB unused at `0x2000000`.

## 3. Decisions

### 3.1 Protect the firmware zone; keep native layouts

A shared layout starting at 64 MiB was considered and rejected for the first version. OpenWrt's `sysupgrade` accepts only slots at fixed sectors counted from 32 MiB and refuses anything else, so a move to 64 MiB would break its upgrades until OpenWrt changes. OPNsense also starts at 32 MiB. With one OS on the eMMC, a shared layout gains nothing. Sharing a board needs the EFI layout and changes to each upgrade tool.

The rules every image and tool must follow:

1. The primary GPT, including its entry array, ends at or before 4 KiB. That allows at most 24 entries.
2. Nothing but Mono's firmware tool, or an agreed boot record (§3.5), writes between 4 KiB and 32 MiB.
3. The first partition starts at 32 MiB or later. New layouts should use 64 MiB.
4. The backup GPT exists at the end of the disk and matches the primary.
5. Never create a table on the eMMC with `parted mklabel`, U-Boot `gpt write`, or `sgdisk` without `-S`. Their 128-entry table runs to 17 KiB and overwrites the eMMC boot loader at 4 KiB.

Checked on a file: `sgdisk -S 24` leaves the zone untouched, and later edits with `sgdisk -e` and `sfdisk --part-label` keep the small table. A default `sgdisk` table does overwrite it.

### 3.2 One installer, two ways to start it

`mono-install` is a shell script that uses only tools present in recovery Linux.

| Route | When | How |
|---|---|---|
| Recovery (main) | Network available, firmware 2026.09.2 or later | `run recovery`, then fetch and verify `mono-install` |
| USB (second) | No network, or older firmware | Same script and payloads on a FAT32 stick, run from recovery |
| VyOS live USB | Existing VyOS users | `install image`, unchanged |

Recovery is the main route because it runs from RAM, never mounts the eMMC and is already on every board. The VyOS live image is not the base: it would tie the other systems to VyOS releases and to the USB boot path, which has known stalls on this SoC.

### 3.3 Release manifest

Each project publishes its payload and a signed `mono-manifest.json`. The installer contains no per-OS version numbers.

```json
{
  "schema": 1,
  "os": "vyos",
  "version": "2026.12.31-2221-rolling",
  "board": ["mono,gateway-dk"],
  "min_firmware": "2026.09.2",
  "boot_medium": "qspi",
  "disk_sectors": 62160896,
  "gpt": { "head": "gpt-head.bin", "tail": "gpt-tail.bin" },
  "payloads": [
    { "file": "root.ext4.gz", "start_sector": 657408, "size": 0, "sha256": "...", "grow": "ext4" }
  ],
  "uboot_env": { "bootcmd": "run vyos || run recovery" },
  "uboot_env_clear": ["altbootcmd", "bootlimit", "bootcount", "upgrade_available"]
}
```

- The values above are an example; `size` is the unpacked size in bytes.
- `disk_sectors` must match the board's eMMC. The ready-made GPT head (4 KiB) and tail avoid needing a partition tool in recovery.
- `grow` is `ext4` when the installer extends the file system, or `self` when the OS does it on first boot (OpenWrt, OPNsense).
- `uboot_env` may set only names on an allow-list in the installer.
- OPNsense's ZFS pool is written as a raw partition image, so recovery needs no ZFS support.

### 3.4 Signing

Use minisign (Ed25519), which this repository already uses. Recovery has no `minisign`, but `openssl` can check the signature. This was tested on the build host (OpenSSL 3.0) with a throwaway key: the genuine file passes, and a changed file or another key fails. It has not been run in recovery, which has OpenSSL 3.5.

- The installer carries one public key per project. A key can sign only its own `os` value.
- The manifest signature covers the SHA-256 of every payload. The installer checks the manifest before downloading, and each payload before writing.
- Downgrades need an explicit option.
- **Decide:** who holds each key, and who signs `mono-install`.

### 3.5 Rollback: same behaviour, native storage

Contract for every OS:

1. An upgrade writes the new version next to the old one, then arms a trial.
2. The trial version gets at most three starts.
3. The OS confirms the trial once its configuration has loaded and it can be managed.
4. Without confirmation, U-Boot starts the previous version. If that fails to load, it starts recovery.

| OS | Storage | Change needed |
|---|---|---|
| OpenWrt | `bootcount` and `altbootcmd` | None; this is the reference |
| VyOS | Own `vyos_try` counter | None now; EFI boot counting replaces it |
| OPNsense | eMMC record at `0x7FF000` | None; the record is reserved by this plan |

Limits to state plainly:

- A kernel hang is not recovered until the watchdog is enabled in U-Boot and kept running by the OS (§3.7). Until then it needs a power cycle, which counts as a failed start.
- Counting writes the only copy of the U-Boot settings. A power cut during that write can lose them. Only trial starts write; normal starts do not.

### 3.6 Saving configuration

The systems' configurations are not interchangeable, so a saved configuration is restored only to the same OS.

- Before writing, the installer offers to save the current configuration to USB or over SSH. It reads VyOS and OpenWrt directly. OPNsense uses ZFS, so its configuration must be exported from the running system first.
- A shared configuration partition is not used, because it would change every native layout.
- **Decide:** whether to also keep an encrypted copy in the unused 32 MiB of NOR. It survives any eMMC write, but configurations contain secrets and NOR is readable from every OS.

### 3.7 Firmware changes to request from Mono

None of these blocks stages 0 to 3.

| Change | Reason |
|---|---|
| Two copies of the U-Boot settings | Survive a power cut during a write |
| Watchdog enabled in U-Boot | Recover from hangs |
| U-Boot heap from about 1 MiB to 32 MiB | Reliable UEFI boot |
| `efidebug`, and extlinux fallback usable from `sysboot` | Diagnosis; simpler A/B boot |
| `mono-install` included in recovery | No download needed to start |
| NVMe in the recovery kernel | Install to NVMe |

## 4. Installer sequence

Everything up to step 5 is read-only.

1. **Identify** the board, firmware version, boot medium, eMMC size and current OS.
2. **Verify** the manifest signature, board, minimum firmware and boot medium.
3. **Download and check** every payload in RAM, or read it from USB. Refuse if it does not fit.
4. **Prove recovery works:** the NOR recovery image must pass its checksum. Refuse to continue otherwise.
5. **Save** the current configuration, the U-Boot settings and the first 4 KiB of the eMMC. Show what will be erased and ask the user to type the OS name.
6. **Point U-Boot at recovery** (`bootcmd=run recovery`), so an interrupted install returns to recovery.
7. **Write** the payloads, then the GPT tail, then the GPT head.
8. **Read back** and compare every written range. Confirm the firmware zone's checksum is unchanged.
9. **Set** the U-Boot settings for the new OS and clear the old one's. `bootcmd` is written last.
10. **Reboot**, and print how to return to recovery.

Clearing in step 9 matters: a leftover `altbootcmd` with `upgrade_available=1` from OpenWrt could make U-Boot start a slot that no longer exists.

## 5. Stages

Each stage ends with a result that is useful on its own.

| Stage | Work | Done when |
|---|---|---|
| 0. Agree | Publish §3.1, §3.3 and §3.5 as a specification; agree with the OpenWrt and OPNsense maintainers | Each project accepts the rules, or its exception is written down |
| 1. VyOS payload | CI builds an installed-system ext4 image, GPT blobs and manifest from the ISO | The payload matches the result of `install image`, apart from identifiers and dates |
| 2. Installer | `mono-install` with VyOS, tested in an emulator and then on one bench router | Tests 1 to 8 in §6 pass |
| 3. Other systems | Manifests for the unmodified OpenWrt and OPNsense images | Every OS-to-OS change in test 9 passes |
| 4. Rollback | Test each system's existing rollback after an install; watchdog and second settings copy if Mono ships them | A broken upgrade returns to the old version on all three |
| 5. UEFI | Follow the stages in `MONO-EFI-FIRMWARE.md` | Its stage 4 is complete |
| 6. Shared board | Install two or three systems with the shared layout | Tests in `MONO-EFI-FIRMWARE.md` pass |

## 6. Tests

Each test starts from a recorded state and compares the firmware zone's checksum before and after.

1. Wrong key, changed manifest, changed payload, or another project's key: refused with nothing written.
2. Wrong board, small eMMC, old firmware or wrong boot medium: refused with nothing written.
3. Damaged NOR recovery image: refused with nothing written.
4. Clean install: cold boot, all five ports, correct MAC addresses, FMan microcode present, four CPU cores.
5. Power cut during steps 6, 7 and 9: the board returns to recovery and a second run succeeds.
6. Installed system performs its own native upgrade.
7. Mono's `firmware update` runs after the install: partitions and data are intact.
8. The same install from USB without a network.
9. All six changes from one OS to another, plus a reinstall of each.
10. Upgrade to a deliberately broken version: the previous one starts after three attempts.

Tests 1 to 3 and most of 5 can run against a disk file, so they belong in CI before any board is used. Boards are written only by an operator, or through the `deploy-dut` skill once it covers this installer.

## 7. Risks

| Risk | Handling |
|---|---|
| eMMC boot loader overwritten | GPT rule in §3.1; checksum before and after |
| Both boot media broken | Recovery checked first; the installer never writes NOR firmware |
| U-Boot settings lost | Backed up in step 5; the installer can write them again |
| Boot switch in the wrong position | Manifest states the medium; the installer checks `boot_medium=` |
| A project changes its layout | Layout is in its manifest, not in the installer |
| FreeBSD's EFI loader stays broken | OPNsense keeps `booti`; UEFI is not required |

## 8. Open decisions

1. Boot switch: standardise on NOR for all systems, or support both. Recommendation: NOR. It keeps the firmware apart from the disk being rewritten, but OPNsense's tool edits only the eMMC settings today and needs a change.
2. Home of `mono-install`: a neutral repository. Recommendation: a separate repository, not this one, so the other projects can contribute.
3. Signing keys (§3.4).
4. Configuration copy in NOR (§3.6). Recommendation: not in the first version.
