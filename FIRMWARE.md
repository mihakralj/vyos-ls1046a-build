> Network addresses in this document are anonymized examples; replace them with local values before running commands.

# How-To: Update Boot Firmware on the LS1046A Router

Official Mono firmware releases and baseline flashing notes live in the [Mono Gateway Development Kit firmware guide](https://docs.mono.si/gateway-development-kit/flashing-firmware). This guide explains how firmware partitions map onto the board, why VyOS cares about what sits in `mtd2` and `mtd3`, and how to update both flash chips without locking yourself out.

> [!CAUTION]
> **Two Non-Negotiable Rules Before Touching Flash**
> 1. **Update only one storage device (`eMMC` or `NOR`) per boot.**
> 2. **Never overwrite the storage device you just booted from.**
>
> Violating both rules at once leaves neither chip bootable ("soft-bricked"), forcing recovery over a JTAG probe or an RMA return. Follow the ping-pong sequence in [Chapter 3](#3-the-firmware-update-process) and you always keep a working bootloader one DIP-switch flip away.

For engineering guardrails around QSPI flash access from inside Linux, see [`plans/FIRMWARE.md`](plans/FIRMWARE.md). To inspect your currently running firmware and FMan microcode without changing anything, run `sudo firmware-check` ([`HWCTL.md`](HWCTL.md)).

---

# 1. Overview

You do **not** have to flash new board firmware just to run VyOS Frontier; every shipped board already carries FMan microcode `210.10.1` in NOR. Updating firmware is worthwhile when you want Mono's newer Recovery Linux environment, quieter TF-A/U-Boot boot banners, GPIO power-off support, and the signed `firmware` update tool.

Mono's open-source Yocto layers live in [`we-are-mono/meta-mono`](https://github.com/we-are-mono/meta-mono/tree/master) (excluding NXP's proprietary FMan microcode binary, which is injected at build time under NXP EULA). Compiled firmware artifacts publish at [`firmware.mono.si`](https://firmware.mono.si/).

## 1.1 Major firmware changes

Full upstream release notes live in [`we-are-mono/meta-mono/CHANGELOG.md`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md). Key milestones affecting VyOS operators:
- **`firmware` validator and flasher utility** ([`2026-03-30`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-03-30--add-firmware-management-tool-and-calver-versioning)): added ECDSA P-256 signature verification, automatic active-boot-medium detection ([`2026-04-11`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-04-11--add-boot-medium-detection-and-simplify-firmware-update-tool)), `--usb` and `--preserve-env` ([`2026-04-18`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-04-18--add-usb-firmware-update-path)), and `--url` HTTP/TFTP staging (`2026-06-12`).
- **Removal of firmware-level `udev`/DT Ethernet alias remapping** ([`2026-03-28`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-03-28--remove-fman-ethernet-alias-ordering-patch-and-dt-aliases)): Recovery Linux now exposes raw FMan probe order (`1, 2, 0, 3, 4`), while VyOS maps ports `eth0..eth4` left-to-right in userspace ([`HARDWARE.md`](HARDWARE.md#3-network-port-layout)).
- **GPIO power-off, RTC & USB storage fixes** ([`2026-04-11`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-04-11--harden-firmware-security-fix-rtc-improve-build-quality), [`2026-04-15`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-04-15--add-usb-storage-support-gpio-poweroff-and-fix-regressions)): fixed FAT32 USB mounting in Recovery, PCF2131 RTC handling, and clean GPIO halt.
- **Recovery UX & DNS polish** ([`2026-06-13`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-06-13--recovery-ux-polish-colored-prompt-vim-tiny-firmware-tool-output)): added IPv6 DNS support, `vim-tiny`, and a distinct shell prompt so you can tell updated Recovery apart from factory Recovery at a glance.

---

# 2. Requirements

Read this chapter once before removing the lid. Knowing which U-Boot environment variables you want to preserve and which RJ45 jack Recovery Linux calls `eth1` prevents every common misstep.

## 2.1 Physical preparation

Flashing both chips requires flipping the PCB boot DIP switch between **NOR** and **eMMC**. Unscrew the four **T10 Torx** screws on the top cover and lift the acrylic lid gently; see Mono's [visual disassembly guide](https://docs.mono.si/gateway-development-kit/hardware-description#disassembly-instructions).

## 2.2 Firmware release files

Each release bundle on [`firmware.mono.si`](https://firmware.mono.si/) publishes seven artifacts (verified with Mono's ECDSA P-256 public key):

```text
firmware-emmc-gateway-dk.bin       # Complete eMMC boot/recovery firmware image
firmware-emmc-gateway-dk.bin.sig   # ECDSA P-256 signature for eMMC image
firmware-qspi-gateway-dk.bin       # Complete QSPI NOR flash firmware image
firmware-qspi-gateway-dk.bin.sig   # ECDSA P-256 signature for QSPI NOR image
firmware-signing.pub               # Mono public verification key
uboot-emmc-gateway-dk.env          # Default eMMC U-Boot environment template
uboot-qspi-gateway-dk.env          # Default QSPI NOR U-Boot environment template
```

### 2.2.1 Firmware structure

Board firmware is a partitioned flash layout rather than a single opaque binary. On the `64 MiB` Micron `MT25QU512A` QSPI NOR chip ([`board/dtb/mono-gateway-dk.dts`](board/dtb/mono-gateway-dk.dts)), VyOS enumerates `/proc/mtd` as follows:

| VyOS MTD | Offset (MiB) | Offset (Hex) | Size | Label & Payload | Access |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `mtd0` | `0 MiB` | `0x00000000` | `1 MiB` | `rcw-bl2`: Reset Configuration Word (RCW) + TF-A `BL2` | RO |
| `mtd1` | `1 MiB` | `0x00100000` | `2 MiB` | `uboot`: U-Boot + TF-A `BL31` payload | RO |
| `mtd2` | `3 MiB` | `0x00300000` | `1 MiB` | `uboot-env`: U-Boot environment (`8 KiB` CRC block; `fw_setenv` target) | **RW** |
| `mtd3` | `4 MiB` | `0x00400000` | `1 MiB` | `fman-ucode`: NXP FMan v3 microcode (`210.10.1` QEF container) | RO |
| `mtd4` | `5 MiB` | `0x00500000` | `1 MiB` | `recovery-dtb`: Device tree for Recovery Linux | RO |
| `mtd5` | `6 MiB` | `0x00600000` | `4 MiB` | `backup`: Reserved backup slot | RO |
| `mtd6` | `10 MiB` | `0x00a00000` | `22 MiB` | `kernel-initramfs`: Recovery Linux kernel + RAM rootfs | RO |
| `mtd7` | `32 MiB` | `0x02000000` | `32 MiB` | `unallocated`: Upper half of the `64 MiB` NOR flash | RO |

*(Note: Some older Recovery Linux DTBs index `mtd` starting at `1`, shifting `uboot-env` to `/dev/mtd3` inside Recovery while VyOS maps it to `/dev/mtd2`. Always let `firmware update` or VyOS `fw_setenv` address partitions by their matched config rather than guessing raw `/dev/mtdN` numbers!)*

In functional terms:
- **`mtd0`..`mtd2`** initialize clocks, DDR4, SerDes lanes, and U-Boot's boot script (`bootcmd`).
- **`mtd3`** loads FMan microcode `210.10.1`, unlocking Parse-Classify-Distribute (PCD) hardware offload ([`HW-OFFLOADING.md`](HW-OFFLOADING.md)).
- **`mtd4`..`mtd6`** boot the standalone Recovery Linux rescue environment (`run recovery`).

### 2.2.2 Board serial number

Production serial numbers follow `MT-R01A-0326-0XXXX` and sit in the ID EEPROM at `0x50` on `/dev/i2c-3`. From VyOS, read yours without opening the case:

```bash
sudo python3 - <<'EOF'
import os, fcntl
fd = os.open("/dev/i2c-3", os.O_RDWR)
fcntl.ioctl(fd, 0x0706, 0x50)
os.write(fd, bytes([0x00, 0x28]))
print(os.read(fd, 64).split(b"\x00")[0].decode())
EOF
```

Additional EEPROM MAC/serial recipes appear in Mono's [getting started guide](https://docs.mono.si/gateway-development-kit/getting-started#reading-serial-number-and-mac-addresses-from-eeprom).

## 2.3 (All methods) Common requirements

Have ready on your bench:
- **USB-C serial cable** connected to the board's console port (`115200 8N1`).
- **Ethernet cable** from one of the board's 1G RJ45 ports (`eth0`..`eth2`) to an upstream LAN switch/router with internet (or local HTTP/USB staging).
- **Your LAN subnet, gateway IP, and DNS IP** (plus a backup of U-Boot environment variables if keeping an installed OS; see [`§2.4.1`](#241-u-boot-environment-variables)).

### 2.3.1 'Recovery Linux' 101

To enter the RAM-resident Recovery Linux shell from either boot flash:
1. Power on the board with your serial terminal open.
2. Press any key during the U-Boot countdown to stop at `=>`.
3. Run `run recovery` and press `Enter`.
4. Log in as **`root`** (no password).

### 2.3.2 Serial console 101

- **Linux / macOS:** Identify `/dev/ttyUSB0` (or `/dev/cu.usbserial-*`) and open `tio -b 115200 /dev/ttyUSB0` (or `screen /dev/ttyUSB0 115200`).
- **Windows:** Open [PuTTY](https://www.chiark.greenend.org.uk/~sgtatham/putty/latest.html), choose **Serial**, set Serial line to the COM port listed in Device Manager, and set Speed to **`115200`** (`8N1`, flow control `None`).

### 2.3.3 Custom DNS 101

If configuring a static IP in Recovery Linux or running behind a local resolver (such as Pi-hole at `198.18.41.16`), append a nameserver line to `/etc/resolv.conf` and test resolution before calling `firmware update`:

```bash
cat /etc/resolv.conf
echo 'nameserver 198.18.41.16' >> /etc/resolv.conf
nslookup firmware.mono.si
```

## 2.4 Firmware update requirements

Four supported paths exist depending on your starting firmware version:
1. **`mono-imager` (Guided CLI tool):** Interactive community automation ([`HAHermsen/mono-imager`](https://github.com/HAHermsen/mono-imager)); see [`§3.1`](#31-using-mono-imager).
2. **`Legacy` manual bootstrap (Required once on early factory firmware):** First-batch factory Recovery Linux predates the `firmware` CLI helper, so you flash eMMC once via `curl` + `dd`, boot into the newly updated eMMC Recovery, and then use `firmware update` to flash NOR; see [`§2.4.2`](#242-legacy-update-requirements) and [`§3.2`](#32-legacy-method).
3. **`Normal` online update (Recommended once `firmware` helper is present):** Uses `firmware update --preserve-env` directly against `firmware.mono.si`; see [`§2.4.3`](#243-normal-update-requirements) and [`§3.3`](#33-normal-method-using-firmware-helper).
4. **`Offline` staged update:** Uses `firmware update --usb`, `--url`, or `--from` on air-gapped benches; see [`§2.4.4`](#244-offline-update-requirements) and [`§3.4`](#34-offline-method).

*(Out-of-band UART/JTAG unbricking for completely dead boards is covered in [`moshevds/mono-gateway-uart-recovery`](https://github.com/moshevds/mono-gateway-uart-recovery/tree/main) and the [Mono Discord](https://discord.com/invite/FGHJ3J5v5W).)*

### 2.4.1 U-Boot environment variables

> [!WARNING]
> **Flashing NOR without preserving U-Boot environment variables resets `bootcmd` to factory OpenWrt defaults.** If you already have VyOS installed on eMMC, either pass `firmware update --preserve-env`, save your `printenv` output beforehand, or re-paste the VyOS `bootcmd` block from [`INSTALL.md`](INSTALL.md#manual-u-boot-environment-setup-recovery-fallback) afterward.

Two ways to preserve your boot environment:
- **Option A (Works on every firmware version):** Stop at the U-Boot `=>` prompt before flashing, run `printenv`, copy the text into a local file, and restore variables with `setenv` + `saveenv` afterward if reset.
- **Option B (`Normal` / `Offline` helper):** Pass `--preserve-env`:
  ```bash
  firmware update --preserve-env
  ```

### 2.4.2 *'Legacy'* update requirements

On early factory firmware lacking `/usr/sbin/firmware`, you bring up an RJ45 port manually in NOR Recovery Linux, fetch `firmware-emmc-gateway-dk.bin` with HTTP Basic Auth (`mono:<device-mac-lowercase>`), and write it to `/dev/mmcblk0` with `bs=4096 skip=1 seek=1`:

```bash
ip link set up eth1
ip address add 10.0.0.200/24 dev eth1
ip route add default via 10.0.0.1 dev eth1
ping -c 2 8.8.8.8
nslookup firmware.mono.si

curl -fL -u mono:xx:xx:xx:xx:xx:xx -O https://firmware.mono.si/firmware-emmc-gateway-dk.bin
dd if=firmware-emmc-gateway-dk.bin of=/dev/mmcblk0 bs=4096 skip=1 seek=1
sync
```

Why `bs=4096 skip=1 seek=1`? On eMMC, the first `4 KiB` block (`0x0000..0x0fff`) holds the partition table header (MBR/GPT protective sector), while the LS1046A eSDHC boot ROM fetches RCW/PBL starting at byte `4096` (`0x1000`). Skipping block 0 updates the entire `4 KiB..32 MiB` firmware region without wiping the MBR/GPT header at LBA 0.

### 2.4.3 *'Normal'* Update requirements

Once Recovery Linux includes the `firmware` utility (any `2026-03-30` or newer build), `firmware update` authenticates, downloads, verifies the ECDSA P-256 `.sig`, and flashes the inactive storage medium automatically. Proceed straight to [`§3.3`](#33-normal-method-using-firmware-helper).

### 2.4.4 *'Offline'* update requirements

For air-gapped racks (avoid USB staging on `2026-02` factory firmware, whose Recovery kernel lacked FAT32 USB mass-storage modules):
1. **Download artifacts** from [`firmware.mono.si`](https://firmware.mono.si/) using username **`mono`** and one of your router's hardware MAC addresses (`xx:xx:xx:xx:xx:xx`, printed on the bottom sticker or `ip link`) as the password.
2. **Stage the files** either on a FAT32 USB stick (in `/` or `/firmware/`, plugged into the middle USB-C data port) or on a local HTTP server reachable from the bench LAN.

---

# 3. The firmware update process

Every safe update follows the same two-step ping-pong dance so the chip you booted from is never the chip being erased:

```mermaid
flowchart LR
    S1["1. DIP = NOR: Boot NOR Recovery"] --> S2["2. Flash eMMC (inactive medium)"]
    S2 --> S3["3. Flip DIP = eMMC & Reboot"]
    S3 --> S4["4. Boot eMMC Recovery (proves flash!)"]
    S4 --> S5["5. Flash QSPI NOR (now inactive)"]
    S5 --> S6["6. Flip DIP = NOR & Reboot"]
```

## 3.1 Using `Mono-imager`

If you want a menu-driven wrapper that automates firmware updates and OS imaging over serial/network, see [`HAHermsen/mono-imager`](https://github.com/HAHermsen/mono-imager).

## 3.2 'Legacy' method

Use this path **once** if your NOR Recovery Linux is original factory firmware without the `firmware` command:

1. **Boot from NOR:** Confirm PCB DIP switch is on **NOR**, power on, stop U-Boot at `=>`, run `run recovery`, and log in as `root`.
2. **Bring up network:** Configure your live RJ45 port (`udhcpc -i eth1` or static `ip addr add` / `ip route add` as in [`§2.4.2`](#242-legacy-update-requirements)), confirm `date -u` is current UTC (set with `date -u -s "YYYY-MM-DD HH:MM:SS"` if TLS rejects an epoch clock), and verify `nslookup firmware.mono.si`.
3. **Download and flash eMMC** (replace `xx:xx:xx:xx:xx:xx` with your sticker MAC address; note this overwrites the `4 KiB..32 MiB` eMMC firmware area):
   ```bash
   curl -fL -u mono:xx:xx:xx:xx:xx:xx -O https://firmware.mono.si/firmware-emmc-gateway-dk.bin
   dd if=firmware-emmc-gateway-dk.bin of=/dev/mmcblk0 bs=4096 skip=1 seek=1
   sync
   ```
4. **Test the new eMMC firmware:** Power down or prepare to reboot, **flip the PCB DIP switch to `eMMC`**, boot, interrupt U-Boot, and run `run recovery`. If eMMC fails to boot, flip back to `NOR` (still untouched!) and repeat Step 3.
5. **Flash QSPI NOR using the new `firmware` helper:** Now inside the updated eMMC Recovery Linux (remember port naming shifted to raw `1, 2, 0, 3, 4` per [`HARDWARE.md`](HARDWARE.md#32-the-hardware-order-as-enumerated-1-2-0-3-4)), bring up networking and run:
   ```bash
   firmware update --preserve-env   # or omit --preserve-env for a clean factory env
   ```
   Wait for completion without cutting power.
6. **Return to NOR:** **Flip the PCB DIP switch back to `NOR`**, reboot, and confirm NOR U-Boot starts cleanly. If VyOS was already installed on eMMC, verify `sudo firmware-check` once booted.

## 3.3 'Normal' method (using `firmware` helper)

When NOR Recovery already includes the `firmware` CLI (`2026-03-30+`):

1. **Boot NOR Recovery:** Confirm DIP switch is on **NOR**, stop U-Boot, run `run recovery`, log in as `root`, and bring up networking (`udhcpc -i eth1` or static IP + DNS).
2. **Update eMMC (inactive chip):**
   ```bash
   firmware update --preserve-env
   ```
3. **Flip and verify eMMC:** Flip the PCB DIP switch to **`eMMC`**, reboot, interrupt U-Boot, and enter `run recovery`. Confirm the new version boots cleanly (if not, flip back to `NOR` and retry).
4. **Update QSPI NOR (now inactive):** Bring up networking inside eMMC Recovery and run:
   ```bash
   firmware update --preserve-env
   ```
   Do not interrupt power while NOR blocks erase and verify.
5. **Return to NOR:** Flip the PCB DIP switch back to **`NOR`**, reboot into VyOS (or Recovery), and run `sudo firmware-check` to confirm both flash chips report matching firmware and `210.10.1` FMan microcode.

## 3.4 'Offline' method

Follow the exact ping-pong sequence in [`§3.3`](#33-normal-method-using-firmware-helper), substituting your local artifact source at Steps 2 and 4 (`firmware help` lists all flags):

```bash
# From a FAT32 USB stick plugged into the USB-C data port (/ or /firmware/):
firmware update --usb --preserve-env

# From a local HTTP/TFTP server on your bench LAN:
firmware update --url http://198.18.41.132:8000/ --preserve-env

# From files already copied into /tmp in Recovery RAM:
firmware update --from /tmp --preserve-env
```

## 3.5 Troubleshooting

### 3.5.1 If ping fails

Run `ip -br link` (or `ip a show`). If the interface you configured shows `NO-CARRIER`, your cable sits in a different physical RJ45 jack because Recovery Linux enumerates copper ports left-to-right as **`eth1`, `eth2`, `eth0`** ([`HARDWARE.md`](HARDWARE.md#32-the-hardware-order-as-enumerated-1-2-0-3-4)). Move the IP configuration to the interface showing `LOWER_UP`, then check upstream firewall rules.

### 3.5.2 If nslookup fails

Inspect `/etc/resolv.conf` ([`§2.3.3`](#233-custom-dns-101)). Static IP configurations do not populate DNS resolvers automatically; add `nameserver 1.1.1.1` (or your LAN resolver) and re-test `nslookup firmware.mono.si`.
