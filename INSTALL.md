# Install Guide: VyOS Frontier on the LS1046A Router

## Overview

Two jobs, one file. The same `.iso` image installs VyOS onto a bare LS1046A board from a USB stick and upgrades an existing VyOS router over HTTP. You never build, download, or track separate artifacts for fresh installs versus live upgrades.

| Use case | Mechanism | Guide |
| :--- | :--- | :--- |
| **Initial install (USB)** | Write raw ISO to USB (`dd`), run USB boot script in U-Boot, run `install image` | This document |
| **Initial install (no USB, experimental)** | Download ISO in NOR Recovery Linux, write to eMMC, boot `toram`, run `install image` | [`INSTALL-DIRECT.md`](INSTALL-DIRECT.md) |
| **In-place upgrade** | Run `add system image latest` or `add system image <url>` from a running VyOS router | [Upgrading](#upgrading) below |

A hybrid image layout makes that dual role work. The file is a valid ISO9660 filesystem (which VyOS `add system image` mounts directly) paired with an MBR and an appended FAT32 boot partition (which U-Boot reads from USB via `fatload usb 0:2`). One artifact feeds both boot paths cleanly.

> [!IMPORTANT]
> **First-boot SSH key and boot triage:** Factory configuration templates pre-authorize the public Ed25519 key in [`vyos_sshkey.md`](vyos_sshkey.md) for initial setup. Replace that key with your own before connecting the router to an untrusted network. If a boot stalls or prints unfamiliar kernel messages, check [`board/BOOT-DIAGNOSTICS.md`](board/BOOT-DIAGNOSTICS.md).

---

## Before You Install

Check the [open issues](https://github.com/mihakralj/vyos-ls1046a-build/issues) and [`README.md`](README.md) before racking the router. Several limits live in LS1046A silicon or U-Boot storage geometry, and five minutes of reading beats an hour on the floor with a serial cable.

---

## Requirements

- **USB flash drive** (`>= 2 GB`; plain USB 2.0 sticks enumerate most reliably on the LS1046A DWC3 host controller)
- **USB-C to USB-A adapter** (if plugging a USB-A stick into the board's middle USB-C data port)
- **USB-C cable** connected to the board's USB-C UART serial console port at **`115200 8N1`**
- **Workstation** running Linux, macOS, or Windows to image the USB stick

---

## Step 1: Write the ISO to USB

Download the newest `vyos-...-rolling-arm64.iso` (Debian 12) or `vyos-...-trixie-arm64.iso` (Debian 13) from [Releases](https://github.com/mihakralj/vyos-ls1046a-build/releases), and verify its SHA-256 and Minisign signature per [`README.md`](README.md).

> [!NOTE]
> Write the hybrid ISO as a **raw disk image** to the whole USB block device, never to a partition and never by extracting files onto a pre-formatted FAT32 stick.

### Linux

```bash
# Identify the whole USB block device (for example /dev/sdX, NOT a partition like /dev/sdX1)
lsblk

# Unmount any auto-mounted partitions
sudo umount /dev/sdX* 2>/dev/null

# Write the raw ISO image and flush buffers
sudo dd if=vyos-*-arm64.iso of=/dev/sdX bs=4M status=progress conv=fsync
```

### macOS

```bash
# Identify the USB disk number (for example /dev/disk2)
diskutil list

# Unmount volumes without ejecting the physical device
diskutil unmountDisk /dev/diskN

# Write to the raw character device (/dev/rdiskN runs roughly 10x faster than /dev/diskN)
sudo dd if=vyos-*-arm64.iso of=/dev/rdiskN bs=4m
```

### Windows

1. Download [Rufus](https://rufus.ie/) and select the `vyos-*-arm64.iso` image plus your target USB drive.
2. Click **START**, and when Rufus prompts for the imaging mode, choose **"Write in DD Image mode"** (do **not** choose "Write in ISO Image mode").

---

## Step 2: Boot Live VyOS from USB

Confirm that the PCB boot DIP switch sits in the **NOR** position (the factory default; see [`HARDWARE.md`](HARDWARE.md#2-boot-chain)).

1. Plug the imaged USB drive into the board's USB-C data port.
2. Open your serial terminal at **`115200 8N1`**.
3. Power on the board and **press any key** during the U-Boot countdown to stop autoboot at `=>`.
4. Run the USB boot script from partition 2 of the USB stick (or run `run usb_vyos` if VyOS was previously installed on this board):

```text
usb start; fatload usb 0:2 ${load_addr} boot.scr; source ${load_addr}
```

`boot.scr` (compiled from [`board/scripts/boot.cmd`](board/scripts/boot.cmd)) sets `ramdisk_addr_r=0xa4000000`, loads `live/vmlinuz`, `mono-gw.dtb`, and `live/initrd.img` from FAT32 partition 2, applies LS1046A DWC3 USB and FMan jumbo-frame bootargs, and starts the live system via `booti` without modifying SPI flash. After 60 to 90 seconds, the serial console reaches `vyos login:`.

> [!TIP]
> If `usb start` reports `0 Storage Device(s)`, swap to a USB 2.0 stick. Some USB 3.0 controllers time out during U-Boot xHCI link training on the LS1046A.

---

## Step 3: Install to eMMC

Log in to the live session with **`vyos`** / **`vyos`** and start the installer:

```text
install image
```

Choose target drive **`mmcblk0`** (the internal 32 GB eMMC, **not** `sda` which is your live USB stick), set a strong password for the `vyos` user, and accept the default sizing prompts.

Behind the prompts, the installer and [`board/scripts/vyos-postinstall`](board/scripts/vyos-postinstall) perform four board-specific steps automatically:
1. Write a 4-entry GPT starting at 64 MiB so the lower NXP firmware reserve (`4 KiB` to `64 MiB`) stays clear.
2. Copy the VyOS squashfs, kernel, `mono-gw.dtb`, and `initrd.img` onto eMMC partition 3 (`mmcblk0p3`, `ext4`).
3. Write `/boot/vyos.env` pointing to the installed image directory.
4. Program SPI NOR U-Boot environment variables (`load_addr`, `kernel_addr_r`, `fdt_addr_r`, `ramdisk_addr_r`, `vyos_load`, `vyos_boot`, `vyos`, `usb_vyos`, and `bootcmd='run vyos || run recovery'`) via `fw_setenv`.

Remove the USB stick once installation finishes, then reboot:

```text
reboot
```

The router boots straight into installed VyOS from eMMC.

> [!NOTE]
> **Known first-boot U-Boot `ext4` quirk:** On the first attempt after formatting `mmcblk0p3`, U-Boot's `ext4load` driver occasionally prints `Failed to load '/boot/vyos.env'` and falls back to Recovery Linux. Power-cycle or run `reboot` once; subsequent boots read the filesystem cleanly.

---

## Upgrading

From an installed VyOS operational prompt, check the release feed and install the newest build:

```text
show system updates
add system image latest
```

`latest` queries the repository's signed release feed automatically. To deploy a specific CI build or local HTTP relay artifact, pass the URL directly:

```text
add system image <url>
```

`add system image` stages the new squashfs, kernel, and DTB under `/boot/<version>/`, updates `/boot/vyos.env`, and self-heals `bootcmd` if an earlier dev-loop session changed it. Reboot when ready.

> [!CAUTION]
> **Never run `install image` from an already-installed system.** `install image` repartitions the target disk and belongs exclusively to USB (or `toram`) live sessions. Always use `add system image` on a running router.

---

## eMMC Partition Layout

After `install image`, `mmcblk0` carries four regions:

| Region / Partition | U-Boot Reference | Type & Size | Contents |
| :--- | :--- | :--- | :--- |
| *(Firmware reserve)* | Raw sectors | `64 MiB` (`4 KiB` to `64 MiB`) | Unpartitioned NXP boot/firmware boundary |
| `mmcblk0p1` | `mmc 0:1` | Raw (`1 MiB` @ `64 MiB`) | Boot alignment gap (no filesystem) |
| `mmcblk0p2` | `mmc 0:2` | FAT32 (`256 MiB` @ `65 MiB`) | Unused EFI partition placeholder kept for installer layout parity |
| **`mmcblk0p3`** | **`mmc 0:3`** | **`ext4` (~29 GiB @ `321 MiB`)** | **VyOS persistent root: `/boot/vyos.env` and `/boot/<image>/` artifacts** |

---

## Boot Sequence

On every power-on, NOR U-Boot runs `bootcmd` (`run vyos || run recovery`):

```mermaid
flowchart LR
    Power["NOR U-Boot (bootcmd)"] --> EMMC{"1. run vyos (/boot/vyos.env on mmc 0:3)"}
    EMMC -->|"Loaded"| Installed["vyos_load + vyos_boot -> booti"]
    EMMC -->|"Missing / Fault"| Rec["2. run recovery (SPI NOR Recovery Linux)"]
    Prompt["Manual U-Boot => Prompt"] -.->|"run usb_vyos"| Live["USB Live Boot (boot.scr on usb 0:2)"]
```

- **Automatic eMMC boot (`run vyos`):** Imports `/boot/vyos.env` from `mmc 0:3` and boots the active image without checking USB buses on unattended reboots.
- **Automatic NOR fallback (`run recovery`):** Boots SPI NOR Recovery Linux if eMMC cannot be read.
- **Manual USB live boot (`run usb_vyos`):** Stored in NOR U-Boot so you can interrupt autoboot at `=>` and type `run usb_vyos` whenever a live USB stick is inserted.

`install image`, `add system image`, and `set system image default-boot` all update `/boot/vyos.env` on `mmc 0:3`. Full U-Boot staging math lives in [`plans/BOOT-PROCESS.md`](plans/BOOT-PROCESS.md).

---

## Troubleshooting

### USB boot fails (`load_addr` unset)

If `fatload usb 0:2 ${load_addr} boot.scr` prints usage text instead of reading bytes, `load_addr` was cleared by a prior U-Boot reset. Set it in RAM and retry:

```text
setenv load_addr 0xa0000000
usb start; fatload usb 0:2 ${load_addr} boot.scr; source ${load_addr}
```

### VyOS installer rejects unexpected existing eMMC partitions

When migrating from another OS whose partition table fails the installer's disk layout check, you may see:

```text
Creating partition table...
Unable to install VyOS: Cannot detect partitions on /dev/mmcblk0: found ['/dev/mmcblk0p1'] (expected EFI=*2, root=*3)
```

Reboot, stop at the `=>` U-Boot prompt (confirming you booted from **NOR**), wipe the eMMC partition headers, and boot the live USB stick again:

```text
mmc dev 0
mmc erase 0 3b48000
```

### Emergency eMMC boot (one-shot, no `saveenv`)

If VyOS sits intact on `mmc 0:3` while `/boot/vyos.env` or NOR environment variables were wiped, list `/boot` from U-Boot and boot manually (never add `nopersistence` here, or `/config` will mount in volatile `tmpfs`):

```text
ext4ls mmc 0:3 /boot
```

Replace `2026.12.10-0229-rolling` below with the directory name printed by `ext4ls`:

```text
setenv vyos_image 2026.12.10-0229-rolling
setenv kernel_addr_r 0xa0000000
setenv fdt_addr_r 0x88000000
setenv ramdisk_addr_r 0x80000000
ext4load mmc 0:3 ${kernel_addr_r} /boot/${vyos_image}/vmlinuz
ext4load mmc 0:3 ${fdt_addr_r} /boot/${vyos_image}/mono-gw.dtb
ext4load mmc 0:3 ${ramdisk_addr_r} /boot/${vyos_image}/initrd.img
setenv bootargs BOOT_IMAGE=/boot/${vyos_image}/vmlinuz console=ttyS0,115200 loglevel=4 systemd.show_status=true net.ifnames=0 boot=live rootdelay=5 noautologin fsl_dpaa_fman.fsl_fm_max_frm=9600 panic=60 sysctl.net.core.default_qdisc=fq usbcore.autosuspend=-1 vyos-union=/boot/${vyos_image}
booti ${kernel_addr_r} ${ramdisk_addr_r}:${filesize} ${fdt_addr_r}
```

Once VyOS boots cleanly, `vyos-postinstall` heals the persistent U-Boot environment automatically.

### Manual U-Boot environment setup (recovery fallback)

If `/dev/mtd2` could not be written during install, stop at the `=>` U-Boot prompt and paste the canonical split `vyos_load` / `vyos_boot` environment (kept under LS1046A U-Boot's 512-byte `CONFIG_SYS_CBSIZE` line limit, matching [`board/scripts/vyos-postinstall`](board/scripts/vyos-postinstall)):

```text
setenv load_addr 0xa0000000
setenv kernel_addr_r 0xa0000000
setenv fdt_addr_r 0x88000000
setenv ramdisk_addr_r 0x80000000
setenv vyos_load 'ext4load mmc 0:3 ${load_addr} /boot/vyos.env; env import -t ${load_addr} ${filesize}; ext4load mmc 0:3 ${kernel_addr_r} /boot/${vyos_image}/vmlinuz; ext4load mmc 0:3 ${fdt_addr_r} /boot/${vyos_image}/mono-gw.dtb; ext4load mmc 0:3 ${ramdisk_addr_r} /boot/${vyos_image}/initrd.img'
setenv vyos_boot 'setenv bootargs BOOT_IMAGE=/boot/${vyos_image}/vmlinuz console=ttyS0,115200 loglevel=4 systemd.show_status=true net.ifnames=0 boot=live rootdelay=5 noautologin fsl_dpaa_fman.fsl_fm_max_frm=9600 panic=60; setenv bootargs ${bootargs} sysctl.net.core.default_qdisc=fq usbcore.autosuspend=-1 vyos-union=/boot/${vyos_image}; setenv bootargs "${bootargs} ${vyos_extra_args}"; booti ${kernel_addr_r} ${ramdisk_addr_r}:${filesize} ${fdt_addr_r}'
setenv vyos 'run vyos_load; run vyos_boot'
setenv usb_vyos 'usb start; if fatload usb 0:2 ${load_addr} boot.scr; then source ${load_addr}; fi'
setenv bootcmd 'run vyos || run recovery'
saveenv
reset
```

---

## Boot Variable Reference

| U-Boot Variable | Value / Role |
| :--- | :--- |
| `bootcmd` | `run vyos \|\| run recovery` |
| `vyos` | Runs `vyos_load` then `vyos_boot` from eMMC (`mmc 0:3`) |
| `vyos_load` | Imports `/boot/vyos.env`, then loads `vmlinuz`, `mono-gw.dtb`, and `initrd.img` |
| `vyos_boot` | Builds persistent `bootargs` (including `${vyos_extra_args}` for VPP hugepages/isolcpus) and runs `booti` |
| `usb_vyos` | Manual helper (`run usb_vyos` at `=>`) that sources `boot.scr` from USB FAT32 (`usb 0:2`) |
| `recovery` | Factory SPI NOR fallback into Recovery Linux |

| Address Variable | Installed eMMC (`vyos-postinstall`) | USB Live (`boot.cmd`) | Role |
| :--- | :--- | :--- | :--- |
| `load_addr` | `0xa0000000` | `0xa0000000` | Scratch buffer for `vyos.env` / `boot.scr` import |
| `kernel_addr_r` | `0xa0000000` | `0x82000000` | Kernel `vmlinuz` load address |
| `fdt_addr_r` | `0x88000000` | `0x88000000` | Device tree (`mono-gw.dtb`) load address |
| `ramdisk_addr_r` | `0x80000000` | `0xa4000000` | `initrd.img` load address (clear of `0x90000000` decompression scratch and `ramoops@b0000000`) |

---

## SSH Access: Default Factory Vanity Key

Factory configuration templates (`board/vyos-config/config.boot.{default,dhcp,vpp,full}`) pre-authorize a convenience Ed25519 keypair (also recorded in [`vyos_sshkey.md`](vyos_sshkey.md)) for headless first-boot access:

```text
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBTFXhL3cM7V4TqClTrl2AEI80Jcv6Fuyimm++VyOS++
```

Fingerprint: `SHA256:+8PobIf9Dm2l6mlBOy9LViwmwXa2ir/XWU7sng3CHEM`

Install the matching private key locally on Linux or macOS as `~/.ssh/id_vyos` and connect with `ssh -i ~/.ssh/id_vyos vyos@<device-ip>`:

```bash
umask 077
cat > ~/.ssh/id_vyos <<'EOF'
-----BEGIN OPENSSH PRIVATE KEY-----
b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW
QyNTUxOQAAACAUxV4S93DO1eE6gpU65dgBCPNCXL+hbsoppvvlcjkvvgAAAJC7gMgMu4DI
DAAAAAtzc2gtZWQyNTUxOQAAACAUxV4S93DO1eE6gpU65dgBCPNCXL+hbsoppvvlcjkvvg
AAAEBMf+734op8SvJgkY7PInZe8G0I86j1g6qVwN1q5W/rUhTFXhL3cM7V4TqClTrl2AEI
80Jcv6Fuyimm++VyOS++AAAACXZhbml0eXNzaAECAwQ=
-----END OPENSSH PRIVATE KEY-----
EOF
chmod 600 ~/.ssh/id_vyos
ssh-keygen -y -f ~/.ssh/id_vyos > ~/.ssh/id_vyos.pub
```

> [!WARNING]
> Because this private key is public in git, treat any fresh installation as open on your local network until you add your own SSH public key and delete the factory key under `system login user vyos authentication public-keys`.

---

## Where to Go Next

| Topic | Document |
| :--- | :--- |
| **Physical ports, SerDes, I2C map & boot DIP switch** | [`HARDWARE.md`](HARDWARE.md) |
| **Safe QSPI NOR & eMMC firmware updates** | [`FIRMWARE.md`](FIRMWARE.md) |
| **LED palette, 8-zone `fan-pid` loop & all eight `*-check` probes** | [`HWCTL.md`](HWCTL.md) |
| **Every added VyOS CLI command & bundled package** | [`CLI-AND-TOOLS.md`](CLI-AND-TOOLS.md) |
| **DPAA1 & FDO hardware offload architecture** | [`HW-OFFLOADING.md`](HW-OFFLOADING.md) |
| **Measured throughput, packet rate & flow scaling** | [`benchmarks.md`](benchmarks.md) |
| **Optional VyManager web UI setup** | [`VYMANAGER.md`](VYMANAGER.md) |
| **Original 13-bug bring-up summary** | [`STARTING-GATE.md`](STARTING-GATE.md) |
| **Per-build release notes** | [`plans/CHANGELOG.md`](plans/CHANGELOG.md) |
