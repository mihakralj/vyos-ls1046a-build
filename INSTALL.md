# Install Guide — VyOS on LS1046A board (LS1046A)

## Overview

Two jobs, one file. The same ISO installs VyOS onto a bare board from a USB stick and upgrades a system that is already running. You do not build, download, or track separate images for each path.

| Use case | How |
|----------|-----|
| **Initial install** | `dd` the ISO to USB → boot → `install image` |
| **Upgrade** | `add system image <url>` from a running VyOS system |

The trick is the hybrid layout: the file is a valid ISO9660 image (which VyOS upgrades read) with an appended FAT32 boot partition and MBR (which U-Boot reads to boot from USB). One file, two boot paths.

---

## Before You Install

Review the [open issues](https://github.com/mihakralj/vyos-ls1046a-build/issues) before proceeding. This is an experimental port with known limitations.

---

## Requirements

- USB flash drive ≥ 2 GB
- Serial console access: USB-to-serial adapter, **115200 8N1**, connected to the LS1046A board's RJ45 console port
- Linux, macOS, or Windows host

---

## Step 1 — Write ISO to USB

Download the latest `vyos-...-LS1046A-arm64.iso` from [Releases](https://github.com/mihakralj/vyos-ls1046a-build/releases).

> **NOTE:** The ISO is a hybrid image — write it as a raw disk image, not as extracted files. No decompression or FAT32 formatting needed.

### Linux

```bash
# Identify USB device (look for your USB drive size — NOT a partition like sdb1)
lsblk

# Unmount any auto-mounted partitions
sudo umount /dev/sdX* 2>/dev/null

# Write ISO directly to USB (replace /dev/sdX with your USB device)
sudo dd if=vyos-*-LS1046A-arm64.iso of=/dev/sdX bs=4M status=progress conv=fsync
```

### MacOS

```bash
# Identify USB device
diskutil list    # Look for your USB (e.g., /dev/disk2)

# Unmount (do NOT eject — just unmount)
diskutil unmountDisk /dev/diskN

# Write ISO directly (use rdiskN — 10x faster than diskN)
sudo dd if=vyos-*-LS1046A-arm64.iso of=/dev/rdiskN bs=4m
```

### Windows

1. Download [Rufus](https://rufus.ie/)
2. Select the `.iso` file and your USB drive
3. Click **START**
4. **When Rufus asks how to write** — select **"Write in DD Image mode"**, NOT "Write in ISO Image mode"
5. Wait for completion

---

## Step 2 — Boot from USB

Before you begin: Ensure the boot dip-switch on the PCB is set to NOR.

1. Boot from NOR
2. Insert the USB drive into the LS1046A board
3. Connect serial console (115200 8N1)
4. Power on and **press any key** during the U-Boot countdown to stop autoboot

Factory U-Boot boots OpenWrt from eMMC. It has no USB boot command, so you must tell it to run the boot script from USB.

At the `=>` prompt, paste this single line:

```
usb start; fatload usb 0:2 ${load_addr} boot.scr; source ${load_addr}
```

This loads `boot.scr` from the USB FAT32 partition, which loads the kernel, DTB, and initrd, sets temporary bootargs, and boots VyOS live via `booti`.

Watch the boot log for 60–90 seconds until the VyOS login prompt appears.

>**NOTE:** If `usb start` hangs or shows no devices, try a USB 2.0 drive. Some USB 3.0 drives aren't detected by the LS1046A USB controller.

> **NOTE:** The hybrid ISO has two partitions when written to USB: partition 1 (ISO9660 with squashfs) and partition 2 (FAT32 with boot files). U-Boot loads from partition 2 explicitly via `fatload usb 0:2`. After kernel boot, live-boot finds the squashfs on the ISO9660 partition.

---

## Step 3 — Install to eMMC

From the live VyOS shell, login with **vyos** / **vyos**, then run:

```
install image
```

- Select installation target: `mmcblk0` (the eMMC — not `sda` which is the USB)
- Enter a root password
- Accept defaults for the rest

The installer automatically:
1. Partitions the eMMC (4-entry shrunk GPT with 64 MiB firmware reserved zone)
2. Copies the VyOS image to eMMC partition 3 (ext4)
3. Writes `/boot/vyos.env` pointing to the installed image
4. **Configures U-Boot for eMMC boot** via `fw_setenv` — writes `vyos`, `usb_vyos`, and `bootcmd` to SPI flash

After installation completes, remove the USB drive and reboot:

```
reboot
```

The board will boot VyOS from eMMC automatically. No manual U-Boot configuration needed.

>**NOTE:** First boot may fail once. After a fresh eMMC format, U-Boot's ext4 driver occasionally fails to read the new filesystem on the very first attempt (`Failed to load '/boot/vyos.env'`). This is a known U-Boot quirk — just reboot again from the recovery shell and it will work.

---

## Upgrading

From the VyOS CLI:

```
show system updates
add system image latest
```

`latest` is a built-in alias that checks the update server for the newest release. No need to find or paste a URL.

Alternatively, specify a URL directly (e.g. for a specific version):

```
add system image <url>
```

After the upgrade completes, `/boot/vyos.env` is automatically updated to the new image. Reboot when ready.

> **WARNING:** Never use `install image` on an already-installed system. Use `add system image` instead. `install image` repartitions the eMMC and is only for fresh installs from USB live sessions.

---

## eMMC Partition Layout

After `install image`, the LS1046A board eMMC (`mmcblk0`) has:

| Partition    | U-Boot ref    | Type                 | Contents                                                     |
| ------------ | ------------- | -------------------- | ------------------------------------------------------------ |
| *(reserved)* | —             | 64 MiB firmware zone | NXP firmware boundary (4 KiB to 64 MiB) — no partitions here |
| p1           | `mmc 0:1`     | Raw (1 MiB)          | BIOS boot gap @ 64 MiB — no filesystem                       |
| p2           | `mmc 0:2`     | FAT32 (256 MiB)      | EEFI partition @ 65 MiB — exists but unused on this board    |
| **p3**       | **`mmc 0:3`** | **ext4**             | **VyOS root @ ~321 MiB — kernel, DTB, initrd, squashfs**     |

`/boot/vyos.env` lives on p3 (ext4). U-Boot loads it with `ext4load mmc 0:3`.

---

## Boot Sequence

After installation, every boot follows this order (configured automatically by `vyos-postinstall`):

1. **`run usb_vyos`** — if a VyOS USB is inserted, boot from it (live mode)
2. **`run vyos`** — reads `/boot/vyos.env` from eMMC p3 → loads the named image → `booti`
3. **`run recovery`** — falls back to factory SPI firmware

`install image`, `add system image`, and `set system image default-boot` all update `/boot/vyos.env` automatically — U-Boot reads it dynamically on every boot.

---

## Troubleshooting

### USB boot fails

When attempting to boot from USB via:
```
usb start; fatload usb 0:2 ${load_addr} boot.scr; source ${load_addr}
```
In some circumstances the command may fail, and return an error. Usually, this occurs because the environment variable `load_addr` is not defined. This can occur if, for some reason, you reset your U-boot environment variables. Fix by redefining it:
```
setenv load_addr 0xa0000000
```
And then re-run the previous command to boot via USB. Done.

### VyOS installer finds unexpected partitions on eMMC

When installing VyOS via the `install image` command, after having booted into the liveUSB, if you have existing partitions on the eMMC, you may see the following error:
```
Creating partition table...
Unable to install VyOS: Cannot detect partitions on /dev/mmcblk0: found ['/dev/mmcblk0p1'] (expected EFI=*2, root=*3)
```

The Mono Development kit requires a minified GPT table, and the install-script validates or creates this when required. If however the partition table looks significantly different to that expected, it will not proceed - this is deliberate and conservative choice.

To fix, reboot, interrupt boot when prompted and at the `==>` U-boot prompt, enter the following to select and erase the contents of the eMMC.
```
mmc dev 0 
mmc erase 0 3b48000
```

Once complete, boot into the LiveUSB environment, and re-attempt installation.

### Emergency eMMC boot (one-shot, no saveenv)

If VyOS is installed but `vyos.env` is missing or corrupt, boot manually from the U-Boot console. First find the image name:

```
ext4ls mmc 0:3 /boot
```

Then boot (replace `2026.03.27-0142-rolling` with the directory name you saw):

```
setenv vyos_image 2026.03.27-0142-rolling
ext4load mmc 0:3 ${kernel_addr_r} /boot/${vyos_image}/vmlinuz
ext4load mmc 0:3 ${fdt_addr_r} /boot/${vyos_image}/mono-gw.dtb
ext4load mmc 0:3 ${ramdisk_addr_r} /boot/${vyos_image}/initrd.img
setenv bootargs BOOT_IMAGE=/boot/${vyos_image}/vmlinuz console=ttyS0,115200 loglevel=4 systemd.show_status=true net.ifnames=0 boot=live rootdelay=5 noautologin nopersistence fsl_dpaa_fman.fsl_fm_max_frm=9600 panic=60 sysctl.net.core.default_qdisc=fq usbcore.autosuspend=-1 vyos-union=/boot/${vyos_image}
booti ${kernel_addr_r} ${ramdisk_addr_r}:${filesize} ${fdt_addr_r}
```

Once VyOS boots, reboot normally — `vyos-postinstall` fixes U-Boot environment and `vyos.env` automatically on the next clean boot.

### Manual U-Boot environment setup (recovery fallback)

If `fw_setenv` failed during install (e.g., `/dev/mtd2` not accessible), you can configure U-Boot manually from the serial console. Power on, press any key during the countdown, and paste:

```
setenv vyos 'ext4load mmc 0:3 ${load_addr} /boot/vyos.env; env import -t ${load_addr} ${filesize}; ext4load mmc 0:3 ${kernel_addr_r} /boot/${vyos_image}/vmlinuz; ext4load mmc 0:3 ${fdt_addr_r} /boot/${vyos_image}/mono-gw.dtb; ext4load mmc 0:3 ${ramdisk_addr_r} /boot/${vyos_image}/initrd.img; setenv bootargs BOOT_IMAGE=/boot/${vyos_image}/vmlinuz console=ttyS0,115200 loglevel=4 systemd.show_status=true net.ifnames=0 boot=live rootdelay=5 noautologin nopersistence fsl_dpaa_fman.fsl_fm_max_frm=9600 panic=60 sysctl.net.core.default_qdisc=fq usbcore.autosuspend=-1 vyos-union=/boot/${vyos_image}; booti ${kernel_addr_r} ${ramdisk_addr_r}:${filesize} ${fdt_addr_r}'

setenv usb_vyos 'usb start; if fatload usb 0:2 ${load_addr} boot.scr; then source ${load_addr}; fi'

setenv bootcmd 'run usb_vyos || run vyos || run recovery'

saveenv
reset
```

This is the same configuration that `vyos-postinstall` writes automatically — you only need this if the automated setup failed.


---

## Boot Variable Reference

| U-Boot variable | Purpose |
|----------------|---------|
| `bootcmd` | `run usb_vyos \|\| run vyos \|\| run recovery` |
| `usb_vyos` | Delegates to `boot.scr` on USB FAT32 — `boot.scr` handles all file loading and bootargs |
| `vyos` | eMMC boot — reads `/boot/vyos.env`, loads image, calls `booti` |
| `recovery` | SPI NOR fallback — loads factory firmware |

| Address variable | Value | Role |
|-----------------|-------|------|
| `kernel_addr_r` | `0x82000000` | Kernel `Image` load address |
| `fdt_addr_r` | `0x88000000` | DTB load address |
| `ramdisk_addr_r` | `0x88080000` | initrd load address |
| `load_addr` | `0xa0000000` | Scratch (used for `vyos.env` import) |

---

## SSH Access — Vanity Key

The default `vyos` user in the shipped images (`config.boot.default`, `config.boot.dhcp`, `config.boot.full`) is preconfigured with a vanity Ed25519 public key:

```
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBTFXhL3cM7V4TqClTrl2AEI80Jcv6Fuyimm++VyOS++
```

Fingerprint: `SHA256:+8PobIf9Dm2l6mlBOy9LViwmwXa2ir/XWU7sng3CHEM`

The matching private key is below. Save it as `~/.ssh/id_vyos` (mode `0600`) and connect with:

```
ssh -i ~/.ssh/id_vyos vyos@<device-ip>
```

```
-----BEGIN OPENSSH PRIVATE KEY-----
b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW
QyNTUxOQAAACAUxV4S93DO1eE6gpU65dgBCPNCXL+hbsoppvvlcjkvvgAAAJC7gMgMu4DI
DAAAAAtzc2gtZWQyNTUxOQAAACAUxV4S93DO1eE6gpU65dgBCPNCXL+hbsoppvvlcjkvvg
AAAEBMf+734op8SvJgkY7PInZe8G0I86j1g6qVwN1q5W/rUhTFXhL3cM7V4TqClTrl2AEI
80Jcv6Fuyimm++VyOS++AAAACXZhbml0eXNzaAECAwQ=
-----END OPENSSH PRIVATE KEY-----
```

Quick install on a Linux/macOS workstation:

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
ssh-keygen -y -f ~/.ssh/id_vyos_vanity > ~/.ssh/id_vyos_vanity.pub
```

> **NOTE:** This key is shipped openly with the image as a convenience credential for first-boot and recovery access. Treat any device exposed to an untrusted network as compromised until you replace this key with your own and remove the vanity entry from `system login user vyos authentication public-keys`.

---

## See Also:

| **I want to...**                                   | **Go to...**                                                                                                                                                      |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Understand the HW**                              | [HARDWARE.md](HARDWARE.md): Physical HW, boot-chain and known quirks                                                                                              |
| **Update the Firmware**                            | [FIRMWARE.md](FIRMWARE.md): A *'how-to'* guide                                                                                                                    |
| **Control HW & diagnose issues**                   | [HWCTL.md](HWCTL.md):  Control the main LEDs with `led` & diagnose issues with the seven built-in `*-check` scripts                                               |
| **Look up every added CLI command & bundled tool** | **[CLI-AND-TOOLS.md](CLI-AND-TOOLS.md)**: `offload`, ingress-policer, MCP, `show offload/hardware` commands, `*-check` scripts, third-party packages in the image |
| **Understand HW-Offloading**                       | [HW-OFFLOADING.md](HW-OFFLOADING.md): Overview of the DPAA1/ASK network architecture                                                                              |
| **Manage VyOS via a web UI**                       | [VYMANAGER.md](VYMANAGER.md): Manage VyOS using the Vymanager SDN controller & web GUI                                                                            |
| **See how this started**                           | [STARTING-GATE.md](STARTING-GATE.md): Getting mainline VyOS to work (at all)                                                                                      |
| **See what's changed**                             | [plans/CHANGELOG.md](plans/CHANGELOG.md): Per-build changelog                                                                                                     |
| **Dig into the archives**                          | [RABBITHOLE.md](RABBITHOLE.md): Down you go...                                                                                                                    |