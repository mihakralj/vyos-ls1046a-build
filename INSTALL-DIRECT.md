# Console-Only VyOS Install (Without USB)

> [!WARNING]
> **STATUS: EXPERIMENTAL (RECOVERY DOWNLOAD AND EMMC WRITE VERIFIED; STEPS 3 TO 6 PENDING TESTER SIGN-OFF)**
>
> Every step below ends with a hard **Checkpoint**. If your console output diverges from a checkpoint, stop immediately and file a report using the template at the bottom rather than improvising.
>
> **Hardware verification status (`2026-10-19`):** NOR Recovery DHCP, release feed SHA-256 verification, and Step 2 raw eMMC write plus full sector read-back passed with `2026.10.16-2149-rolling`. Live `toram` boot and self-repartitioning (`Steps 3-6`) await external tester confirmation.

## Overview

Remote racks and bench setups do not always have hands on site to swap USB sticks. This runbook installs a published VyOS Frontier ISO onto an LS1046A board currently running OPNsense or OpenWrt using **only the USB-C serial console, network access on one copper port, and remote power control**. You need no USB drive, no DIP-switch flip, and no workstation disk-imaging step.

| Prerequisite | Why It Matters |
| :--- | :--- |
| **Serial console (`115200 8N1`)** | Drives U-Boot, NOR Recovery Linux, and the VyOS live installer |
| **Power-cycle control** | Enters the U-Boot countdown cleanly between stages |
| **Internet on one 1G RJ45 port (`eth0`..`eth2`)** | Lets NOR Recovery Linux fetch `version.json` and the `.iso` |
| **PCB DIP switch already on `NOR` (RIGHT)** | Mandatory safety invariant checked in Gate 0 before touching eMMC |

**Keep the DIP switch on `NOR` for the entire procedure.** Every command uses stock utilities already baked into NOR Recovery Linux (`udhcpc`, `curl`, `dd`, `sha256sum`, `fdisk`) and NOR U-Boot.

**What gets overwritten:** the entire 32 GB eMMC (`/dev/mmcblk0`), including the previous OPNsense/OpenWrt OS, its local configuration, and the eMMC's lower 32 MiB backup firmware copy. NOR U-Boot, NOR U-Boot environment variables, and NOR Recovery Linux stay untouched until Step 4's `install image` updates `bootcmd` at the end.

---

## How the Mechanism Works

1. **NOR flash owns boot recovery.** Confirming NOR boot in Gate 0 guarantees that wiping `/dev/mmcblk0` never removes your bootloader or `run recovery` safety net.
2. **Recovery Linux runs entirely from RAM.** Typing `run recovery` at the U-Boot prompt boots a ~3.8 GB RAM-backed rootfs with `curl` and `sha256sum`, leaving plenty of room in `/tmp` for a ~571 MiB VyOS ISO.
3. **Writing the hybrid ISO turns eMMC into temporary live media.** The release ISO carries its own MBR with two partitions:

   | Partition | Start | Approximate Size | MBR Type | Contents |
   | :--- | :--- | :--- | :--- | :--- |
   | `p1` | `0 MiB` | `495 MiB` | `0x17` | ISO9660 holding `live/filesystem.squashfs` |
   | `p2` | `495 MiB` | `76 MiB` | `0x0C` (FAT32) | `live/vmlinuz`, `live/initrd.img`, `mono-gw.dtb`, `boot.scr` |

   *(Sizes measured on `2026.10.16-2149-rolling`; later builds vary slightly in byte count while keeping the identical partition geometry.)*

   Streaming the raw ISO onto `/dev/mmcblk0` turns eMMC into the exact block layout U-Boot normally reads from a USB stick in [`INSTALL.md`](INSTALL.md), allowing `fatload mmc 0:2` in Step 3.
4. **Session-only U-Boot variables launch the live kernel.** Because stock Recovery Linux omits `fw_printenv`, `fw_setenv`, and `/etc/fw_env.config`, Step 3 sets temporary addresses in RAM at the U-Boot `=>` prompt without calling `saveenv`.
5. **`toram` detaches the live rootfs from `/dev/mmcblk0` before repartitioning.** Passing `toram` copies `filesystem.squashfs` into DDR4 during `initramfs` boot so `install image` can overwrite the underlying eMMC partition table safely. Note that [`board/scripts/boot.cmd`](board/scripts/boot.cmd) forbids `toram` on USB sticks because 680 MiB sustained USB bulk reads trigger LS1046A DWC3 xHCI stalls; HS200 eMMC (`mmcblk0`) does not traverse the xHCI bus.
6. **`vyos-postinstall` writes the persistent NOR `bootcmd`.** Once `install image` finishes, NOR `bootcmd` switches cleanly to `run vyos || run recovery`.

```mermaid
flowchart LR
  recovery["NOR Recovery Linux (/tmp in RAM)"] -->|"Step 2: dd + SHA-256 readback"| media["eMMC raw ISO (p1 ISO9660 + p2 FAT32)"]
  recovery -->|"Step 3: reboot to U-Boot"| uboot["NOR U-Boot (session vars only)"]
  media -->|"fatload mmc 0:2"| uboot
  uboot -->|"booti + toram"| live["VyOS Live in DDR4 RAM"]
  live -->|"Step 4: install image"| installed["Installed VyOS on eMMC (p3 ext4 > 64 MiB)"]
```

### Why This Differs from Mono's OpenWrt Procedure

The [Mono OpenWrt installation guide](https://docs.mono.si/gateway-development-kit/installing-openwrt/) writes a pre-installed disk image in two split `dd` passes (the first `4 KiB`, then `32 MiB` onward) to preserve the eMMC firmware copy between `4 KiB` and `32 MiB`.

The VyOS artifact is **hybrid live installer media**, not a pre-installed root disk. **Never use OpenWrt's split `dd` commands on a VyOS ISO:** skipping `4 KiB` through `32 MiB` slices 32 MiB straight out of the ISO9660 squashfs payload. Step 2 deliberately writes from byte 0, and you keep the board on **NOR** boot permanently afterward.

---

## Gate 0: Prove the Board Boots from NOR

Verify physically that the PCB DIP switch sits on **NOR** (RIGHT), or confirm the boot source from an explicit early boot banner. Do not guess from `bootcmd` alone, because both NOR and eMMC environments can hold similar strings. Power-cycle the board, **press any key** during the U-Boot countdown, and record `bootcmd`:

```text
=> printenv bootcmd
```

**Checkpoint 0**
- NOR boot is confirmed independently of `bootcmd`, and `bootcmd` includes `run recovery` (or `recovery` exists in `printenv recovery`).
- **STOP if the boot source is uncertain.** If the board actually boots U-Boot from eMMC, Step 2 erases that bootloader and requires opening the chassis to flip the DIP switch to NOR.

---

## Step 0: Back Up Existing Router Configuration

Enable terminal session logging on your workstation, boot your current OPNsense or OpenWrt system one last time, and export its configuration off the box:
- **OPNsense:** Select **`8) Shell`** on serial and capture `cat /conf/config.xml` (or download a backup XML from the web UI).
- **OpenWrt:** Export `sysupgrade -b` off the device over SCP or LuCI. Any file left on `/dev/mmcblk0` disappears in Step 2.

Plan your maintenance window: routing drops offline at Step 2 until VyOS commits its new configuration.

---

## Step 1: Boot Recovery Linux, Download, and Verify the ISO

Power-cycle, interrupt U-Boot, and enter NOR Recovery Linux:

```text
=> run recovery
```

Log in as `root` (no password). Bring up the copper RJ45 port carrying upstream DHCP (note that raw kernel probe order in Recovery Linux differs from VyOS front-panel naming; see [`HARDWARE.md`](HARDWARE.md#3-network-port-layout)):

```sh
ip -br link
ip link set eth0 up
udhcpc -i eth0
ip -4 addr; ip route                           # confirm IPv4 address + default route
date -u                                        # TLS certificate checks require a sane UTC clock
df -h /tmp                                     # confirm >= 600 MB free in RAM tmpfs
```

If `date -u` shows an epoch year in the past (Recovery Linux ships no `ntpd`), set UTC manually (`date -u -s "YYYY-MM-DD HH:MM:SS"`) so GitHub TLS handshakes succeed.

Fetch the latest published ISO URL and version tag from `version.json`:

```sh
cd /tmp
FEED=https://raw.githubusercontent.com/mihakralj/vyos-ls1046a-build/main/version.json
URL=$(curl -fsSL $FEED | sed -n 's/.*"url": *"\([^"]*\)".*/\1/p')
VER=$(curl -fsSL $FEED | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p')
echo "$VER  $URL"
curl -fL -o vyos.iso "$URL"
```

Compare your downloaded file's SHA-256 and byte length against GitHub's release API metadata:

```sh
curl -fsSL https://api.github.com/repos/mihakralj/vyos-ls1046a-build/releases/tags/$VER \
  | grep -E '"name"|"digest"'
sha256sum vyos.iso
wc -c vyos.iso
```

**Checkpoint 1**
- `sha256sum vyos.iso` matches the `sha256:` digest printed under the `.iso` asset name from `$URL` (such as `vyos-<date>-<HHMM>-<channel>-arm64.iso`), and `wc -c vyos.iso` matches the published byte size (`598736896` bytes on `2026.10.16-2149-rolling`, divisible by `512`).

> [!TIP]
> **Optional cryptographic check on a workstation:** Download the `.iso` and `.iso.minisig` on a PC, run `minisign -Vm vyos-*.iso -P RWQoyCUx+dYqmHM24TcYg31sZvu0v6pYRkkq9cmPVrmurl/iV4ILyYOL` ([`data/vyos-ls1046a.minisign.pub`](data/vyos-ls1046a.minisign.pub)), and confirm the PC's SHA-256 matches the board's `sha256sum`.

Nothing on flash or eMMC has changed yet; stopping here leaves the previous OS intact.

---

## Step 2: Stream the ISO to eMMC (Point of No Return)

Run the entire pipeline below in Recovery Linux. BusyBox `1.37.0` in Recovery rejects `dd conv=fsync` and `head -c`, so this block flushes with `sync` and reads back the exact 512-byte sector count under `set -o pipefail`:

```sh
set -o pipefail &&
ISO_BYTES=$(wc -c < /tmp/vyos.iso) &&
[[ "$ISO_BYTES" -gt 0 && "$((ISO_BYTES % 512))" -eq 0 ]] &&
dd if=/tmp/vyos.iso of=/dev/mmcblk0 bs=4M &&
sync &&
READBACK_SHA=$(dd if=/dev/mmcblk0 bs=512 count="$((ISO_BYTES / 512))" | sha256sum) &&
printf '%s\n' "$READBACK_SHA" &&
fdisk -l /dev/mmcblk0
```

**Checkpoint 2**
- `READBACK_SHA` matches the Checkpoint 1 ISO SHA-256 byte for byte (never `e3b0c442...`, which is the SHA-256 of zero bytes), and `fdisk -l /dev/mmcblk0` reports a DOS/MBR label (`0x56594f53`) with `mmcblk0p1` at sector `0` (type `0x17`, ~495 MiB) and `mmcblk0p2` (type `0x0c`, ~76 MiB FAT32).
- **STOP if either check fails.** Do not reboot into Step 3 until the read-back digest and MBR layout match.

*(Hardware benchmark on `2026.10.16-2149-rolling`: `598736896` bytes / `1169408` sectors written and verified at SHA-256 `504ad58f5e562cb8011ecb616a5a4cbe439eb67738e66571c9c712bd629dbedb`, `p1` = `1013760` sectors at `0`, `p2` = `155648` sectors at `1013760`.)*

---

## Step 3: Live-Boot VyOS in RAM (`toram`) from eMMC

Keep the DIP switch on **NOR**. Run `reboot` (or power-cycle) and **interrupt the U-Boot countdown** at `=>` so U-Boot does not execute the old OS's saved `bootcmd`.

Paste these commands **one line at a time**. Do **not** run `saveenv`. Load `initrd.img` last so `${filesize}` holds the exact ramdisk byte count for `booti`:

```text
setenv kernel_addr_r 0x82000000
setenv fdt_addr_r 0x88000000
setenv ramdisk_addr_r 0xa4000000
setenv kernel_comp_addr_r 0x90000000
setenv kernel_comp_size 0x1600000
mmc dev 0 0
mmc rescan
mmc part
fatls mmc 0:2 live
```

Confirm `mmc part` shows DOS partitions `1` (`0x17`) and `2` (`0x0c`) and `fatls` lists `vmlinuz` and `initrd.img`. Then load and boot:

```text
fatload mmc 0:2 ${kernel_addr_r} live/vmlinuz
fatload mmc 0:2 ${fdt_addr_r} mono-gw.dtb
fatload mmc 0:2 ${ramdisk_addr_r} live/initrd.img
setenv bootargs console=ttyS0,115200 earlycon=uart8250,mmio,0x21c0500 boot=live live-media=/dev/mmcblk0p1 toram rootdelay=10 components noeject nopersistence noautologin nonetworking union=overlay net.ifnames=0 fsl_dpaa_fman.fsl_fm_max_frm=9600 panic=60
booti ${kernel_addr_r} ${ramdisk_addr_r}:${filesize} ${fdt_addr_r}
```

Expect an early-boot pause while `live-boot` copies the squashfs from `/dev/mmcblk0p1` into `tmpfs` RAM. Notice `fdt_addr_r` (`0x88000000`) and `ramdisk_addr_r` (`0xa4000000`) stay clear of `kernel_comp_addr_r` (`0x90000000..0x91600000`) and `ramoops@b0000000`.

**Checkpoint 3**
- `fatls` lists `vmlinuz` and `initrd.img`, each `fatload` reports `N bytes read`, and Linux reaches `vyos login:`.

---

## Step 4: Verify `toram` Isolation and Install to eMMC

Log in with **`vyos`** / **`vyos`**. Before touching the installer, **prove that `/run/live/medium` is no longer backed by `/dev/mmcblk0p1`**:

```sh
findmnt -n -o SOURCE /run/live/medium
grep -o toram /proc/cmdline
```

**Checkpoint 4a**
- `findmnt` prints `tmpfs` (or anything **other than** `/dev/mmcblk0p1`), and `grep` prints `toram`.
- **STOP if `findmnt` prints `/dev/mmcblk0p1`.** Running `install image` while mounted directly on eMMC overwrites the live rootfs mid-flight. Reboot and re-check the `bootargs` line in Step 3.

Once Checkpoint 4a passes, run the standard installer:

```text
install image
```

Select target drive **`mmcblk0`**, enter a strong password for `vyos`, and accept the remaining defaults.

**Checkpoint 4b**
- `mmcblk0` appears as an eligible installation disk, partitioning completes cleanly, and `vyos-postinstall` logs successful `fw_setenv` writes to NOR.

---

## Step 5: Reboot into Installed VyOS

```text
reboot
```

`vyos-postinstall` has now written the canonical NOR U-Boot `bootcmd` (`usb_vyos` is also defined in NOR for manual `run usb_vyos` sessions at `=>`):

```text
bootcmd=run vyos || run recovery
```

**Checkpoint 5**
- The board boots from eMMC (`mmc 0:3`) to `vyos login:`, your new password authenticates, and `show version` matches `$VER` from Step 1.
- *(If the initial boot after formatting hits U-Boot's `Failed to load '/boot/vyos.env'` ext4 quirk and lands in Recovery, power-cycle once more per [`INSTALL.md`](INSTALL.md#step-3-install-to-emmc).)*

---

## Step 6: Replace the Public Factory SSH Key Before Connecting WAN

Because factory configs carry the public convenience key documented in [`vyos_sshkey.md`](vyos_sshkey.md) and [`INSTALL.md`](INSTALL.md#ssh-access-default-factory-vanity-key), replace it immediately:

```text
show system login user vyos authentication public-keys
configure
delete system login user vyos authentication public-keys <existing-key-id>
set system login user vyos authentication public-keys admin key <your-ed25519-public-key-base64>
set system login user vyos authentication public-keys admin type ssh-ed25519
commit
save
exit
```

---

## Troubleshooting

### Recovery Linux: `curl` fails TLS verification
Check `date -u`. Without `ntpd`, an unset RTC clock invalidates server certificates. Set current UTC manually (`date -u -s "2026-12-17 21:00:00"`) and retry; never pass `curl -k` to download an OS image.

### Recovery Linux: why not write `/dev/mtd*` directly instead of pasting U-Boot commands?
Recovery Linux lacks `fw_setenv`, and its MTD numbering differs from VyOS (`uboot-env` sits on `/dev/mtd2` in VyOS's [`board/dtb/mono-gateway-dk.dts`](board/dtb/mono-gateway-dk.dts) vs `/dev/mtd3` in older Recovery DTBs, where `/dev/mtd2` is the U-Boot binary itself!). Raw `dd` writes to `/dev/mtd*` lack U-Boot CRC headers and risk overwriting NOR U-Boot. Session-only U-Boot commands in Step 3 carry zero flash risk.

### Recovery Linux: `udhcpc` gets no lease on `eth0`
Raw kernel MAC probe order in Recovery Linux maps physical RJ45 ports as `eth1` (left), `eth2` (center), `eth0` (right); see [`HARDWARE.md`](HARDWARE.md#32-the-hardware-order-as-enumerated-1-2-0-3-4). Check `ip -br link` for `LOWER_UP` across `eth0..eth2`, or assign a static address (`ip addr add 192.168.1.50/24 dev eth0 && ip route add default via 192.168.1.1`).

### U-Boot: `booti` complains `kernel_comp_addr_r or kernel_comp_size is not provided`
Define the decompression scratch arena clear of `fdt_addr_r` (`0x88000000`) and retry `booti`:

```text
setenv kernel_comp_addr_r 0x90000000
setenv kernel_comp_size 0x1600000
```

### U-Boot: `fatls mmc 0:2` shows nothing or leftover FreeBSD (`0xa5`) partitions
Run `mmc dev 0 0`, `mmc rescan`, `mmc part`, and `fatinfo mmc 0:2` one line at a time. If `mmc part` still shows an old FreeBSD (`0xa5`) or GPT table instead of `0x17` + `0x0c`, boot `run recovery` and repeat Step 1 and Step 2 (remember `/tmp/vyos.iso` lives in RAM and vanishes across reboots).

### Installed boot drops into Recovery repeatedly
If a second power-cycle still skips VyOS, `fw_setenv` did not commit NOR variables during Step 4. Interrupt U-Boot and paste the manual environment block from [`INSTALL.md`](INSTALL.md#manual-u-boot-environment-setup-recovery-fallback).

---

## Rollback Matrix & Restoring eMMC Firmware

| Point Reached | System State | Recovery Action |
| :--- | :--- | :--- |
| **Before Step 2** | Previous OPNsense/OpenWrt untouched | Power-cycle; saved `bootcmd` boots existing OS |
| **After Step 2** | eMMC holds raw VyOS ISO | Repeat Step 3, or run `run recovery` to re-flash OpenWrt/OPNsense and restore your Step 0 backup |
| **After Step 4** | VyOS installed on `mmc 0:3` | Normal operation; `run recovery` remains fallback in `bootcmd` |

**Optional eMMC bootloader restoration:** A NOR-booted VyOS router never reads the eMMC firmware region, and VyOS leaves bytes `4 KiB` to `64 MiB` unpartitioned. If you ever return to an eMMC-booted OS, boot NOR Recovery (`run recovery`) and run `firmware update` targeting eMMC as documented in [`FIRMWARE.md`](FIRMWARE.md).

---

## Tester Report Template

Open a GitHub issue or post in Discord with this checklist filled out (failed checkpoints are just as valuable as clean runs):

```text
### Console-only install test report

- VyOS version (from Step 1):
- Previous OS on eMMC:
- Board revision:
- NOR boot evidence (physical DIP position or startup log):
- `printenv bootcmd` output (Gate 0):
- Recovery network port used (eth0/eth1/eth2) & DHCP/static:

| Checkpoint | Pass/Fail | Console Notes |
|------------|-----------|---------------|
| 0 NOR boot confirmed       | | |
| 1 Download + SHA-256 match | | |
| 2 dd + read-back SHA-256   | | |
| 3 Live boot to login       | | |
| 4a toram active (findmnt)  | | `findmnt` output: |
| 4b install image completes | | |
| 5 Boots from eMMC          | | Needed 2nd power-cycle? y/n |
| 6 Factory SSH key replaced | | |

- Any step where you deviated:
- Full serial log attached: y/n
```
