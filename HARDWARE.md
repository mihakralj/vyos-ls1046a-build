# Hardware Architecture & Physical Overview: LS1046A Router

The baseline electrical specification for the chassis lives in the [Mono Gateway Development Kit hardware description](https://docs.mono.si/gateway-development-kit/hardware-description). This document maps how VyOS Frontier sees the board: exact SoC peripherals, boot-medium routing, the FMan MAC-to-front-panel port quirk, I2C multiplexer trees, and SerDes lane assignments verified against [`board/dtb/mono-gateway-dk.dts`](board/dtb/mono-gateway-dk.dts).

---

# 1. Specification

| Subsystem | Hardware Configuration |
| :--- | :--- |
| **SoC & CPU** | NXP QorIQ LS1046A (`SVR 0x8707_0010`): 4x ARM Cortex-A72 @ `1.6 GHz`, `2 MB` shared L2, DPAA1 FMan v3 @ `~700 MHz`, CAAM SEC 5.4 |
| **Memory** | `8 GB` ECC DDR4 @ `2100 MT/s` |
| **Front-Panel Networking** | `3x 1G RJ45` (`1000BASE-T` over SGMII via MaxLinear `GPY115C` PHYs) and `2x 10G SFP+` (`10GBASE-R` via TI `DS100DF410` retimer) |
| **M.2 Expansion Slots\*** | `M.2_1` Key-E (Left, *"Smart Home"*): SDIO, UART (`duart1`), SPI, I2C for low-power tri-radio cards (Wi-Fi 5 / BLE / Thread); `M.2_2` Key-E (Right, *"Wireless"*): PCIe 3.0 x1 (`pcie3`) + UART for Wi-Fi 6 2x2 MU-MIMO cards |
| **Boot & OS Storage** | Physical PCB DIP-switch selects boot flash: `64 MiB` Micron `MT25QU512A` QSPI NOR flash (bootloader + Recovery Linux) and `32 GB` HS200 eMMC (`mmcblk0`, operating system) |
| **Firmware Targets** | Independent signed firmware images for QSPI NOR and eMMC; update procedures in [`FIRMWARE.md`](FIRMWARE.md#244-offline-update-requirements) |
| **Boot Loader** | U-Boot (`booti` direct ARM64 kernel boot reading `/boot/vyos.env`; no GRUB/EFI stage) |
| **External Ports** | `1x USB-C 3.1` (`5 Gbps` host data port, `5V 3A` max, `usb0`), `1x USB-C UART` serial console (`115200 8N1` on `ttyS0`), `1x USB-C PD 3.0` power input (`20V 2A` / `40W` or `15V 3A` / `45W`) |
| **Internal Peripherals** | `2x` 4-pin `5V` `26 kHz` PWM fan headers (`EMC2305`), `1x` 4-channel RGBW status LED (`LP5812`), `8x` `INA234` rail power monitors, `PCF2131` RTC, Tag-Connect `TC2050` JTAG pads, 100+ PCB test points |

> [!WARNING]
> **\*M.2 Key-E pinout hazard:** The left (`M.2_1`, SDIO/SPI) and right (`M.2_2`, PCIe 3.0 x1) slots expose different electrical buses despite sharing mechanical Key-E connectors. Inserting an incompatible card can damage the card or rail. Check your module datasheet against Mono's [supported M.2 card pinout table](https://docs.mono.si/gateway-development-kit/hardware-description#supported-cards) before powering on.

Few routers in this form factor are this hard to brick permanently. Dual independent boot media (QSPI NOR and eMMC) let you recover from almost any bad OS write over the USB-C serial console, and even a wiped NOR chip remains recoverable over the onboard JTAG header with a [TC2050 probe](https://www.tag-connect.com/product/tc2050-idc-050-all).

---

# 2. Boot chain

Embedded ARM64 routers omit an x86-style BIOS ROM. On power-up, a physical PCB DIP switch tells the LS1046A Reset Configuration Word (RCW) engine whether to fetch Trusted Firmware-A (`BL2`/`BL31`) and U-Boot from **64 MiB QSPI NOR** or **32 GB eMMC**.

> [!IMPORTANT]
> **Keep the PCB DIP switch on `NOR` for normal VyOS operation.** Switch to `eMMC` only during the temporary half-step when flashing new NOR firmware ([`FIRMWARE.md`](FIRMWARE.md)).

## 2.1 Boot chain: As shipped + OpenWRT + OPNsense

Out of the factory, both QSPI NOR and eMMC carry their own bootloader and a self-contained **Recovery Linux** RAM image inside their lower `32 MiB`:

```mermaid
flowchart LR
  A(("Power On")) --> B{"PCB DIP Switch"}
  B -->|"NOR (Right)"| C{"NOR U-Boot"}
  B -->|"eMMC (Left)"| D{"eMMC U-Boot"}
  C -.->|"Interrupt"| E["U-Boot Shell"]
  C -.->|"Broken (OOM)"| EFI["GRUB / bootefi"]
  E -.->|"run recovery"| FWNOR
  E -.->|"boot.scr"| K["USB Live Boot"]
  D -.->|"Interrupt"| F["U-Boot Shell"]
  F -.->|"run recovery"| FWEMMC
  C -->|"Normal Boot"| P3
  D -->|"Normal Boot"| P3

  subgraph EMMC ["eMMC (/dev/mmcblk0)"]
    direction LR
    FWEMMC["0..32 MiB: Firmware + Recovery"]
    P1["p1: Boot"]
    P2["p2: EFI"]
    P3["p3: OS Root"]
  end

  subgraph NOR ["QSPI NOR (/dev/mtd0..7)"]
    direction LR
    FWNOR["0..32 MiB: Firmware + Recovery"]
  end
```

> [!NOTE]
> **Why VyOS skips GRUB and `bootefi`:** DPAA1 hardware packet pools reserve contiguous physical memory windows in the device tree (`bman-fbpr`, `qman-fqd`, `qman-pfdr`, `usdpaa-mem@c0000000`). U-Boot's `bootefi` allocator collides with those reservations and aborts GRUB with an out-of-memory fault. Direct `booti` launches the Linux `Image` in milliseconds with zero GRUB code between flash and kernel. Sometimes a hardware constraint does you a favor.

## 2.2 Boot chain: for VyOS

Once VyOS is installed onto eMMC via [`INSTALL.md`](INSTALL.md), `bootcmd` in NOR U-Boot runs `run vyos || run recovery` automatically, keeping `usb_vyos` stored in NOR for manual USB live sessions:
- **Automatic eMMC boot (`run vyos`):** U-Boot imports `/boot/vyos.env` from `mmc 0:3` (`mmcblk0p3`) and boots the active squashfs image via `vyos_load` and `vyos_boot`.
- **Automatic NOR fallback (`run recovery`):** If `mmc 0:3` fails to load, U-Boot falls back automatically into SPI NOR Recovery Linux.
- **Manual USB live boot (`run usb_vyos`):** Interrupting autoboot at `=>` and running `run usb_vyos` sources `boot.scr` from `usb 0:2` whenever a VyOS USB stick is inserted.
- **NOR-only boot medium:** Keep the PCB DIP switch on **NOR** (see note below).

```mermaid
flowchart LR
  A(("Power On")) --> B{"PCB DIP Switch"}
  B -->|"NOR (Required)"| C{"NOR U-Boot"}
  B -.->|"Unsupported"| D["eMMC Boot"]
  C -.->|"Interrupt =>"| E["U-Boot Shell"]
  E -.->|"run usb_vyos"| K["USB Live Boot"]
  E -.->|"run recovery"| FWNOR
  C -->|"1. run vyos (vyos.env)"| P3
  C -.->|"2. Fallback: run recovery"| FWNOR

  subgraph EMMC ["eMMC (/dev/mmcblk0)"]
    direction LR
    FW["0..64 MiB: Reserved Zone"]
    P1["p1: 1 MiB Gap"]
    P2["p2: 256 MiB FAT32"]
    P3["p3: VyOS ext4 (/boot/vyos.env)"]
  end

  subgraph NOR ["QSPI NOR (/dev/mtd0..7)"]
    direction LR
    FWNOR["RCW + U-Boot + FMan ucode + Recovery"]
  end
```

*(Note: Fresh eMMC partitioning currently leaves direct eMMC U-Boot boot inactive, tracked under [issue #24](https://github.com/hw-offload/vyos-ls1046a-build/issues/24). Because VyOS reserves bytes `4 KiB` to `64 MiB` unpartitioned, you can restore the eMMC backup firmware region any time from NOR Recovery using [`FIRMWARE.md`](FIRMWARE.md).)*

## 2.2.1 Diving deeper

For a register-and-address walkthrough of RCW, TF-A, U-Boot load addresses, squashfs overlay mounting, and TFTP rescue boot, read [`plans/BOOT-PROCESS.md`](plans/BOOT-PROCESS.md). For serial log triage, see [`board/BOOT-DIAGNOSTICS.md`](board/BOOT-DIAGNOSTICS.md).

---

# 3. Network Port Layout

If you have ever plugged a cable into the left RJ45 jack during firmware recovery and wondered why `eth0` stayed `NO-CARRIER`, blame CCSR hex addresses.

Inside the LS1046A Frame Manager (`fman0`), the five external MACs wired to the front panel sit at offsets `0xe2000` (`mEMAC2`), `0xe8000` (`mEMAC5`), `0xea000` (`mEMAC6`), `0xf0000` (`mEMAC9`), and `0xf2000` (`mEMAC10`). When a generic Linux kernel probes FMan child nodes in ascending device-tree address order, `0xe2000` (wired to the **right** RJ45 jack) probes before `0xe8000` (**left** RJ45) and `0xea000` (**center** RJ45). Raw kernel enumeration therefore names the physical ports left-to-right as **`eth1`, `eth2`, `eth0`, `eth3`, `eth4`**.

## 3.1 As shipped, with cosmetic correction applied

Initial factory boards shipped a boot-time `udev` rename rule inside Recovery Linux and OpenWrt so the front panel read `eth0..eth4` left-to-right:

```mermaid
flowchart LR
  subgraph RJ45 ["Left-to-Right 1G Copper RJ45 (SGMII)"]
    direction LR
    E0["eth0 (Left RJ45)"] --- E1["eth1 (Center RJ45)"] --- E2["eth2 (Right RJ45)"]
  end
  subgraph SFP ["Left-to-Right 10G Fiber/DAC SFP+ (10GBASE-R)"]
    direction LR
    E3["eth3 (Left SFP+)"] --- E4["eth4 (Right SFP+)"]
  end
  RJ45 --- SFP
```

### 3.1.1 Reversion

Carrying out-of-tree DTB alias patches in firmware created mismatches across third-party operating systems and scrambled sequential MAC address expectations. Starting with [Mono firmware `2026-03-28`](https://github.com/we-are-mono/meta-mono/blob/master/CHANGELOG.md#2026-03-28--remove-fman-ethernet-alias-ordering-patch-and-dt-aliases), Mono removed the firmware-level alias override so **Recovery Linux** exposes raw FMan probe order (`§3.2`). Keep that shift in mind during your first firmware upgrade: the physical jack called `eth0` on factory-shipped Recovery becomes `eth1` in updated Recovery!

## 3.2 The hardware order, as enumerated: 1, 2, 0, 3, 4

In updated **Recovery Linux** (and any unpatched generic kernel), raw CCSR probe order maps logical interfaces to front-panel jacks as follows:

```mermaid
flowchart TB
  subgraph LDEV ["Raw Kernel Probe Order (Recovery Linux)"]
    direction LR
    L1["eth1 (mEMAC5 @ 0xe8000)"]
    L2["eth2 (mEMAC6 @ 0xea000)"]
    L0["eth0 (mEMAC2 @ 0xe2000)"]
    L3["eth3 (mEMAC9 @ 0xf0000)"]
    L4["eth4 (mEMAC10 @ 0xf2000)"]
  end

  subgraph PDEV ["Physical Front-Panel Jacks (Left to Right)"]
    direction LR
    G0["Left 1G RJ45"]
    G1["Center 1G RJ45"]
    G2["Right 1G RJ45"]
    S1["Left 10G SFP+"]
    S2["Right 10G SFP+"]
  end

  L1 --- G0
  L2 --- G1
  L0 --- G2
  L3 --- S1
  L4 --- S2
```

## 3.3 VyOS port naming

Routers exist to serve humans at 2 AM, and nobody troubleshooting a dead uplink at 2 AM wants modulo arithmetic on RJ45 jacks.

VyOS Frontier restores strict **left-to-right front-panel order (`eth0`, `eth1`, `eth2`, `eth3`, `eth4`)** deterministically in `vyos-1x` (`ifname_store.py`, patch `027`) by sorting LS1046A ports directly on their fixed FMan device-tree unit address (`ethernet@e8000` -> `0`, `ethernet@ea000` -> `1`, `ethernet@e2000` -> `2`, `ethernet@f0000` -> `3`, `ethernet@f2000` -> `4`), while still honoring explicit `set interfaces ethernet eth<n> hw-id <mac>` overrides:

```mermaid
flowchart LR
  subgraph VYOS_RJ45 ["VyOS Front-Panel 1G RJ45 (Left to Right)"]
    direction LR
    V0["eth0: Left RJ45 (mEMAC5, PHY :00)"] --- V1["eth1: Center RJ45 (mEMAC6, PHY :01)"] --- V2["eth2: Right RJ45 (mEMAC2, PHY :02)"]
  end
  subgraph VYOS_SFP ["VyOS Front-Panel 10G SFP+ (Left to Right)"]
    direction LR
    V3["eth3: Left SFP+ (mEMAC9, sfp-xfi0)"] --- V4["eth4: Right SFP+ (mEMAC10, sfp-xfi1)"]
  end
  VYOS_RJ45 --- VYOS_SFP
```

Because kernel `ifindex` numbers are still allocated in probe order before rename, raw `ip link show` output lists `eth2` (`ifindex 2`) ahead of `eth0` and `eth1`. That display order in `iproute2` is purely cosmetic; physical jack `N` always equals `ethN` inside VyOS.

---

# 4. Hardware Design Details & Bus Maps

Every component address below is verified against [`board/dtb/mono-gateway-dk.dts`](board/dtb/mono-gateway-dk.dts) and live `*-check` hardware diagnostics ([`HWCTL.md`](HWCTL.md)). Deep register maps live in [`arch/README.md`](arch/README.md).

## 4.1 Onboard IC Inventory & I2C Multiplexer Tree

The LS1046A exposes four I2C controllers (`i2c0`..`i2c3`). Three feed NXP `PCA9545` 4-channel I2C switches at address `0x70`:

| SoC Bus | Mux / Channel | I2C Addr | Part & Compatible | Role in VyOS Frontier |
| :--- | :--- | :--- | :--- | :--- |
| **`i2c0`** (`0x2180000`) | `i2c-mux@70` (`PCA9545`) ch `0` | `0x18` | TI `DS100DF410` (`ti,ds100df410`) | Dual 10.3125 Gbps SFP+ CDR retimer |
| **`i2c0`** (`0x2180000`) | `i2c-mux@70` (`PCA9545`) ch `1`, `2` | `0x4c` | 2x TI `TMP431` (`ti,tmp431`) | Board thermal sensors (`pcb`, `cpu-ext` remote diode, `sfp-plus`) |
| **`i2c0`** (`0x2180000`) | `i2c-mux@70` (`PCA9545`) ch `3` | `0x2e` | Microchip `EMC2305` (`microchip,emc2305`) | `26 kHz` PWM fan controller driven by `fan-pid` |
| **`i2c1`** (`0x2190000`) | `i2c-mux@70` (`PCA9545`) ch `0`, `1` | `0x50`/`0x51` | `sfp-xfi0` (`eth3`), `sfp-xfi1` (`eth4`) | SFP+ DOM/EEPROM buses (`ethtool -m`, `sfp-check`, `3000 mW` cage cap) |
| **`i2c2`** (`0x21a0000`) | `i2c-mux@70` (`PCA9545`) ch `0` | `0x40..0x43` | 4x TI `INA234` (`ti,ina234`) | Rail telemetry: USB-PD, `5V` PSU, `1.0V` Core PSU, `1.2V` DDR PSU |
| **`i2c2`** (`0x21a0000`) | `i2c-mux@70` (`PCA9545`) ch `1` | `0x40..0x43` | 4x TI `INA234` (`ti,ina234`) | Rail telemetry: `1.35V` SerDes, `1.8V` PSU, `2.5V` DDR, `3.3V` PSU |
| **`i2c2`** (`0x21a0000`) | `i2c-mux@70` (`PCA9545`) ch `2` | `0x53` | NXP `PCF2131` (`nxp,pcf2131`) | Battery-backed Real-Time Clock (RTC) |
| **`i2c2`** (`0x21a0000`) | `i2c-mux@70` (`PCA9545`) ch `3` | `0x6c` | TI `LP5812` (`ti,lp5812`) | 4-channel RGBW front status LED (`25.5 mA` max, `led` & `monoledd`) |
| **`i2c3`** (`0x21b0000`) | Direct bus | `0x50` | Board ID EEPROM | Factory serial (`MT-R01A-...`) and base MAC block |
| **QSPI** (`0x1550000`) | `cs0` @ `50 MHz` | `mtd0..7` | Micron `MT25QU512A` (`64 MiB`) | RCW, TF-A, U-Boot, `uboot-env` (`mtd2`), FMan ucode `210.10.1` (`mtd3`), Recovery |
| **XGMAC MDIO** | `fman0/mdio@fd000` | `:00`, `:01`, `:02` | 3x MaxLinear `GPY115C` | 1000BASE-T copper PHYs for `eth0`, `eth1`, and `eth2` |

## 4.2 LS1046A RCW & SerDes Lane Allocation

At power-on reset, the LS1046A reads its Reset Configuration Word (RCW) from `mtd0` (`0x000000`) to lock PLL multipliers and partition the two four-lane Lynx 10G SerDes banks ([`arch/serdes-ethernet.md`](arch/serdes-ethernet.md)):
- **`SerDes1` (`0x1ea0000`, protocol `0x1133`):**
  - **Lane A (`0`):** `mEMAC6` (`ethernet@ea000`) -> SGMII -> `GPY115C` `:01` -> **`eth1` (Center RJ45)**
  - **Lane B (`1`):** `mEMAC5` (`ethernet@e8000`) -> SGMII -> `GPY115C` `:00` -> **`eth0` (Left RJ45)**
  - **Lane C (`2`):** `mEMAC10` (`ethernet@f2000`) -> 10GBASE-R (`XFI`) -> `sfp-xfi1` -> **`eth4` (Right SFP+)**
  - **Lane D (`3`):** `mEMAC9` (`ethernet@f0000`) -> 10GBASE-R (`XFI`) -> `sfp-xfi0` -> **`eth3` (Left SFP+)**
- **`SerDes2` (`0x1eb0000`):**
  - **Lane B (`1`):** `mEMAC2` (`ethernet@e2000`) -> SGMII -> `GPY115C` `:02` -> **`eth2` (Right RJ45)**
  - Remaining lanes service PCIe 3.0 (`pcie3` -> right M.2 Key-E Wi-Fi 6 slot). A dedicated kernel CDR-lock watchdog (`phy-fsl-lynx-10g-cdr`) monitors SGMII lanes without calling `phy_power_off()`, preserving RCW lane programming across link flaps.

## 4.3 Permanent Hardware Constraints & SFP+ Notes

- **SFP+ cages lock to `10GBASE-R` (`10 Gbps`):** Because `SerDes1` lanes C and D run fixed `10.3125 GBd` XFI (`0x1133`) through the `DS100DF410` retimer without dynamic 1G/2.5G SGMII/2500BASE-X SerDes re-clocking, `1G`-only SFP modules and `2.5G` GPON ONT sticks will not train at lower line rates. Standard `10G` DACs, `10GBASE-SR`/`LR` optics, and `10GBASE-T` copper transceivers (within the `3.0 W` cage budget) negotiate `10GBASE-R` toward the host cleanly.
- **Rollball `10GBASE-T` SFP+ transceivers:** Several copper `10GBASE-T` RJ45 modules advertise fiber `10GBASE-SR` IDs in EEPROM while needing extra boot delay and MDIO Rollball quirks. Run **`sfp-check`** ([`HWCTL.md`](HWCTL.md)) after inserting any new module; if it needs a kernel quirk entry, `sfp-check` prints a paste-ready `SFP_QUIRK_F(...)` C line on the spot.
- **DWC3 USB 3.0 LPM erratum (`A-005697`):** `mono-gateway-dk.dts` disables USB2/USB3 PHY suspend and LPM `U1`/`U2` transitions on `usb0`, and kernel patch `4006` sets `XHCI_AVOID_BEI | XHCI_TRUST_TX_LENGTH` so USB live-boot media does not stall mid-transfer.
