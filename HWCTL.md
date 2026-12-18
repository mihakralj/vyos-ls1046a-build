# Hardware Control & Diagnostics (`HWCTL.md`)

Every VyOS Frontier ISO ships self-contained hardware health probes, a smooth RGBW status-LED CLI (`led`), an FMan frame-rate LED daemon (`monoledd`), and an eight-zone closed-loop fan controller (`fan-pid`). All sources live under [`board/scripts/`](board/scripts/) and install into `/usr/local/bin/`.

## Quick Reference

```bash
# Front-panel RGBW LED (LP5812): read state / hex RGB / hex RGBW / decimal / palette / off
led
sudo led '#336699'
sudo led '#33669900'
sudo led 51 102 153
sudo led 51 102 153 0
sudo led 17
sudo led off

# Thermal zones, setpoints, EMC2305 PWM duty & tachometer RPM
fan-check

# Force chassis fan to 100% PWM (stopping fan-pid defensively writes pwm1=255 on exit!)
sudo systemctl stop fan-pid.service

# Resume closed-loop 8-zone PID thermal control
sudo systemctl start fan-pid.service

# Capture a single paste-ready diagnostic report for an issue ticket
sudo support-bundle > fdo-bundle.txt
```

---

# 1. Built-in `*-check` Diagnostic Scripts

Eight standalone probes plus the `support-bundle` aggregator ship in `/usr/local/bin/` (installed by [`bin/ci-setup-vyos-build.sh`](bin/ci-setup-vyos-build.sh)). Every probe follows the same operational contract: sectioned output tagged `[OK]`, `[WARN]`, `[FAIL]`, or `[SKIP]`, ANSI color only when `stdout` is a TTY, and deterministic exit codes (**`0` = healthy**, **`1` = fault**, **`2` = non-LS1046A hardware or feature absent**) so any script can run straight from cron, Monit, or Nagios.

| Script | What It Audits | When to Run It |
| :--- | :--- | :--- |
| **`dpaa1-check`** | Complete DPAA1 complex: FMan/QMan/BMan DT nodes and portals, the five built-in drivers (`fsl-fman`, `fsl-fman-port`, `fsl-fman_xmdio`, `fsl_dpaa_mac`, `fsl_dpa`), microcode & 384 KiB MURAM, BMI ports, mEMACs & MDIO buses, PCD capability bits, jumbo bootarg, `eth0`..`eth4` presence, and `AF_XDP` counters. | First command whenever an Ethernet port is missing or silent; exit `1` names the exact broken DPAA1 layer. |
| **`sfp-check`** | Reads EEPROM/DOM data on inserted SFP/SFP+ transceivers (`ethtool -m`): vendor, part number, serial, wavelength/connector, bit rate, link budget, and prints a **paste-ready `SFP_QUIRK_F(...)` C macro** when it spots a Rollball `10GBASE-T` copper stick masquerading as `10GBASE-SR` fiber. | Qualifying a new SFP+ optic or DAC. Paste the emitted quirk block into an issue if a copper module fails link-up. |
| **`fan-check`** | All 8 thermal zones (5 SoC TMU zones `ddr`, `serdes`, `fman`, `cluster`, `sec` plus 3 board `TMP431` zones `pcb`, `cpu-ext`, `sfp-plus`) graded `[COOL]`/`[WARM]`/`[HOT]`/`[CRIT]` against `fan-pid` setpoints, `EMC2305` PWM duty and scaled RPM (`/run/fan-pid/floors`), `fan-pid.service` health, and masked legacy `fancontrol` collision detection. | Checking acoustics or cooling headroom; flags a regression if `pwm1=255` sticks while `fan-pid` logs a lower duty. |
| **`caam-check`** | CAAM (`SEC 5.4`) crypto engine: DT node, `caam`/`caam_jr` drivers, active Job Rings, `/proc/crypto` hardware cipher registrations, `/dev/hwrng` (`caam-rng` 16-byte sample), plus FDO-to-SEC frame-queue wiring whenever FDO offload is armed. | Confirming hardware crypto acceleration before benchmarking IPsec or checking hardware entropy. |
| **`xsk-zc-check`** | `AF_XDP` zero-copy RX posture (`ethtool -S`, defaulting to `eth3 eth4`): `xsk_zc_eligible`, `xsk_zc_rx_armed`, `xsk_fill_guard_block`, and `xsk_zc_rx_recovered`, rendered as **dormant** (normal unbound state), **ZC-armed**, or **fault** per [`specs/dpaa1-afxdp-modernization-spec.md`](specs/dpaa1-afxdp-modernization-spec.md). | Debugging VPP or custom `AF_XDP` sockets on `eth3`/`eth4` (`xsk-zc-check eth3`). |
| **`fdo-check`** | Read-only layer-by-layer audit of FDO (formerly ASK2): board & ports, signed `fdo.ko` posture, `fdo` Generic Netlink family, VyOS CLI offload intent vs live FMan armed state, `nftables` hardware flowtable & conntrack learning rules, and current-boot kernel errors. | Single command proving hardware offload is healthy (`0` = all required checks pass; `WARN`/`SKIP` do not fail). |
| **`vpp-check`** | VPP `AF_XDP` Zero-Copy probe: `isolcpus=3` and 2 MiB hugepages (`>= 512`), VPP binary & `libxdp.so` linkage, `/usr/share/vpp/xdp_redirect.o` (`xsks_map`), `control_vpp.py` integration, VPP service & worker state, and DPAA1 `ZCBIND` BMan pool handoff. | Verifying `S2` VPP zero-copy prerequisites and active interface binding. |
| **`firmware-check`** | Full below-OS boot inventory: SoC SVR, running U-Boot vs on-flash QSPI & eMMC copies, `/proc/mtd` partition fingerprints (RCW `55aa55aa`, `fw_printenv` CRC, QEF FMan microcode `210.x` vs `106.x` MD5/caps), U-Boot `bootcmd`, and `/boot/vyos.env` vs running squashfs. | After any firmware or `add system image` operation (run with `sudo` so raw `/dev/mtd*` and `fw_printenv` checks execute). |
| **`support-bundle`** | Non-interactive issue report collector: board/kernel identity, `show version`, active Ethernet/firewall/VPP offload config, live `nft`/FE-arm/MTU/link state, full `fdo-check` and `firmware-check` outputs, and focused `dmesg` slice. | Attach `sudo support-bundle > fdo-bundle.txt` to any bug report (`0` = both checks healthy; `1` = fault). |

```bash
# Sweep every hardware probe in one loop
for c in dpaa1-check sfp-check fan-check caam-check xsk-zc-check fdo-check vpp-check firmware-check; do
    echo "== $c =="; sudo "$c"; echo "rc=$?"
done

# Minimal cron health watchdog example
fan-check >/dev/null || logger -p user.err "fan-check reported fault rc=$?"
```

---

# 2. Front-Panel RGBW Status LED (`led` & `monoledd`)

Out of the box, U-Boot leaves the front status LED showing its [boot self-test color](https://docs.mono.si/gateway-development-kit/getting-started#status-led). Two shipped tools drive the TI `LP5812` RGBW controller (`15-006c`):
- **`/usr/local/bin/led`** ([`board/scripts/led.py`](board/scripts/led.py)): stdlib-only Python CLI for instant manual or scripted color control with smooth **50 ms linear PWM fades** (`FADE_MS = 50`) and automatic `trigger=none` reset.
- **`monoledd`** ([`board/scripts/monoledd`](board/scripts/monoledd), VyOS CLI policy `set system hardware led mode <auto|fixed|off>` in [`CLI-AND-TOOLS.md`](CLI-AND-TOOLS.md#17-chassis-thermal--status-led-policy), architecture in [`plans/LED-DAEMON.md`](plans/LED-DAEMON.md)): systemd daemon that samples hardware FMan QMI frame counters (`fmqm_etfc` / `fmqm_dtfc`) so even CPU-bypassed `S1` FDO hardware flows drive real-time traffic-load colors across the 32-step palette below.

```bash
led                      # Read current cached RGBW state ("R G B W  #RRGGBBWW"; unprivileged)
sudo led off             # Smooth 50 ms fade to off

# Indexed 32-step throughput ramp (0..31)
sudo led 17

# Explicit 0..255 decimal channels
sudo led 255 0 0 0       # R G B W (pure red)
sudo led 0 128 255       # R G B   (W forced to 0)

# Hex strings (quote '#' in bash!)
sudo led '#33003300'     # RRGGBBWW (WW = white LED die, NOT alpha transparency!)
sudo led '#336699'       # RRGGBB   (W forced to 0)

# Interactive demo & smoke-test loops (Ctrl-C resets the LED cleanly to off)
sudo led simulate        # Random palette step every 0.1 s
sudo led simulate 0.5    # Random palette step every 0.5 s
sudo led steps           # Triangle-wave walk 0 -> 31 -> 0
```

> [!NOTE]
> Immediately after reboot, `led` prints `0 0 0 0 #00000000` until Linux writes its first value because U-Boot programs the `LP5812` over raw I2C before kernel `sysfs` state initializes.

## 2.1 Colour Definition Grammar & Optical Behavior

- **8-digit hex (`RRGGBBWW`):** `WW` drives the dedicated **white** LED die, not opacity. Because the white die is physically intense and cool-tinted, keep `WW = 00` (`#RRGGBB`) whenever you want saturated hues without blue-white washout.
- **6-digit hex (`#RRGGBB`):** Always prefix with `#` so pure-digit strings such as `#102030` never collide with decimal parsing.
- **Single integer (`0`..`31`):** Selects an entry from the calibrated 32-step throughput palette below.
- **Exit codes:** `0` success, `1` `lp5812` sysfs nodes absent, `2` invalid arguments, `3` sysfs write permission failure (missing `sudo`).

## 2.2 Calibrated 32-Step Throughput Palette (`0`..`31`)

Indices `0`..`31` in [`board/scripts/led.py`](board/scripts/led.py) are ABI-stable across builds and graduate both brightness and hue from dim green (`~312 Mbps`) through amber/purple (`5 Gbps`) to full blue (`10 Gbps`):

| Index | ~Mbps | R | G | B | W | Hex (`RGBW`) | Visual Appearance |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 0 | 312.5 | 0 | 2 | 0 | 0 | `#00020000` | Faint green glow |
| 1 | 625 | 0 | 8 | 0 | 0 | `#00080000` | Dim light green |
| 2 | 937.5 | 0 | 16 | 0 | 0 | `#00100000` | Subtle light green |
| 3 | 1250 | 0 | 32 | 0 | 0 | `#00200000` | Dim green |
| 4 | 1562.5 | 8 | 32 | 0 | 0 | `#08200000` | Dim yellow-green |
| 5 | 1875 | 16 | 32 | 0 | 0 | `#10200000` | Chartreuse |
| 6 | 2187.5 | 32 | 24 | 0 | 0 | `#20180000` | Dim yellow |
| 7 | 2500 | 48 | 16 | 0 | 0 | `#30100000` | Warm yellow-orange |
| 8 | 2812.5 | 64 | 8 | 0 | 0 | `#40080000` | Dim orange |
| 9 | 3125 | 80 | 0 | 0 | 0 | `#50000000` | Deep red-orange |
| 10 | 3437.5 | 96 | 8 | 0 | 0 | `#60080000` | Dark amber |
| 11 | 3750 | 128 | 16 | 0 | 0 | `#80100000` | Rich amber |
| 12 | 4062.5 | 160 | 8 | 0 | 0 | `#a0080000` | Amber |
| 13 | 4375 | 160 | 16 | 0 | 0 | `#a0100000` | Bright amber |
| 14 | 4687.5 | 160 | 16 | 2 | 0 | `#a0100200` | Amber-rose |
| 15 | 5000 | 160 | 16 | 8 | 0 | `#a0100800` | Rose-amber |
| 16 | 5312.5 | 128 | 16 | 16 | 0 | `#80101000` | Bright pink |
| 17 | 5625 | 96 | 16 | 16 | 0 | `#60101000` | Pink-violet |
| 18 | 5937.5 | 96 | 16 | 24 | 4 | `#60101804` | Violet |
| 19 | 6250 | 64 | 8 | 24 | 8 | `#40081808` | Soft lavender |
| 20 | 6562.5 | 32 | 8 | 16 | 16 | `#20081010` | Warm white-violet |
| 21 | 6875 | 8 | 0 | 8 | 32 | `#08000820` | Dim white |
| 22 | 7187.5 | 0 | 0 | 0 | 64 | `#00000040` | Crisp off-white |
| 23 | 7500 | 0 | 0 | 32 | 64 | `#00002040` | Neutral white |
| 24 | 7812.5 | 0 | 0 | 64 | 64 | `#00004040` | Cool daylight white |
| 25 | 8125 | 0 | 0 | 96 | 32 | `#00006020` | Ice white |
| 26 | 8437.5 | 0 | 0 | 112 | 16 | `#00007010` | Ice blue |
| 27 | 8750 | 0 | 0 | 144 | 8 | `#00009008` | Sky blue |
| 28 | 9062.5 | 0 | 0 | 160 | 0 | `#0000a000` | Medium blue |
| 29 | 9375 | 0 | 0 | 192 | 0 | `#0000c000` | Deep blue |
| 30 | 9687.5 | 0 | 0 | 224 | 0 | `#0000e000` | Bright blue |
| 31 | 10000 | 0 | 0 | 255 | 0 | `#0000ff00` | Saturated 10G blue |

---

# 3. Direct Hardware Interfaces: Kernel LED Triggers & `EMC2305` Fan Control

LED channels and thermal sensors expose standard Linux `sysfs` trees, while `fan-pid` programs the `EMC2305` directly over `/dev/i2c` (`I2C_SLAVE_FORCE`). When writing `sysfs` nodes manually, use `echo VAL | sudo tee /sys/...` rather than `sudo echo VAL > /sys/...` so the shell opens the target path with root privileges:

| Device | Kernel / Bus Interface | Path |
| :--- | :--- | :--- |
| **TI `LP5812`** (`i2c2` mux ch 3, `15-006c`) | `leds` (`sysfs`) | `/sys/class/leds/status:{white,blue,green,red}/` (plus GPIO `sfp{0,1}:{link,activity}`) |
| **Microchip `EMC2305`** (`i2c0` mux ch 3, `7-002e`) | `/dev/i2c-*` (`fan-pid`) + `hwmon` (`sysfs`) | `/run/fan-pid/floors` (true scaled RPM) and `/sys/class/hwmon/hwmonN/` (`name` == `emc2305`) |
| **LS1046A TMU + 2x `TMP431`** (8 thermal zones) | `thermal` + `hwmon` (`sysfs`) | `/sys/class/thermal/thermal_zone{0..4}/` + `TMP431` `temp{1,2}_input` (`pcb`, `cpu-ext`, `sfp-plus`) |

## 3.1 Kernel LED Triggers (`ledtrig-*`)

For simple link/heartbeat indicators that need zero Python processes, bind kernel LED triggers directly to any `status:*` channel. Built-in triggers include `none`, `cpu0..3`, `mmc0`, and `panic`; loadable trigger modules (`heartbeat`, `timer`, `oneshot`, `netdev`) load via `modprobe` (persist in `/etc/modules-load.d/leds.conf` if desired):

```bash
# Load kernel trigger modules
sudo modprobe ledtrig-heartbeat ledtrig-timer ledtrig-oneshot ledtrig-netdev

# Example 1: Pulse blue channel at CPU load-average heartbeat rate
echo heartbeat | sudo tee /sys/class/leds/status:blue/trigger

# Example 2: Mirror eth0 carrier + RX/TX blink on green channel (software-path frames)
LED=/sys/class/leds/status:green
echo netdev | sudo tee $LED/trigger
echo eth0   | sudo tee $LED/device_name
echo 1      | sudo tee $LED/link
echo 1      | sudo tee $LED/tx
echo 1      | sudo tee $LED/rx
echo 50     | sudo tee $LED/interval

# Return channel to manual control
echo none | sudo tee $LED/trigger
echo 0    | sudo tee $LED/brightness
```

To apply custom `sysfs` triggers at every boot, enable a small `Type=oneshot` systemd unit (`After=multi-user.target`) writing your chosen `/sys/class/leds/status:*/` attributes.

---

## 3.2 Chassis Fan & Thermal Control (`EMC2305` + `fan-pid`)

> [!WARNING]
> **Embedded thermal caution:** Unlike desktop x86 CPUs with aggressive autonomous clock throttling, the LS1046A plus two `3.0 W` 10G SFP+ transceivers rely on active airflow under sustained load. Never leave `fan-pid.service` stopped with manual low PWM values unattended.

The Microchip `EMC2305` sits at `7-002e` (`26 kHz` PWM; channel 1 drives the populated chassis fan, while channel 2 is wired in DTS for an optional second fan).

In normal operation, **[`board/scripts/fan-pid`](board/scripts/fan-pid)** (`fan-pid.service`) polls **eight thermal zones** (the five SoC TMU zones `ddr`, `serdes`, `fman`, `cluster`, `sec` plus three board-level `TMP431` channels: `pcb` local on mux ch 1, `cpu-ext` remote diode on mux ch 1, and `sfp-plus` local on mux ch 2). It drives a closed-loop PID controller from the hottest zone's margin, writes duty registers directly over `/dev/i2c`, and lowers the `EMC2305` tachometer range to `RANGE=500 (m=1)` for quiet `~484 RPM` idle operation.

> [!IMPORTANT]
> **Raw `sysfs` `fan1_input` reads 2x true RPM:** Because the kernel `emc2305` hwmon driver assumes `m=2` while `fan-pid` configures `RANGE=500 (m=1)` over `/dev/i2c`, reading raw `/sys/class/hwmon/hwmonN/fan1_input` reports **double the actual fan speed**. Always inspect true scaled RPM via `fan-check`, `show hardware fan`, or `/run/fan-pid/floors`.

Stock Debian `fancontrol.service` is masked by [`data/hooks/98-fancontrol.chroot`](data/hooks/98-fancontrol.chroot) so two controllers never fight over the `EMC2305`.

### Persistent Setpoint Tuning, Safe Inspection & 100% Failsafe Test

Configure persistent per-zone temperature `setpoint` and `critical` limits directly in the VyOS CLI (see [`CLI-AND-TOOLS.md`](CLI-AND-TOOLS.md#17-chassis-thermal--status-led-policy)):

```text
set system hardware fan zone sfp-plus setpoint 60
set system hardware fan zone sfp-plus critical 80
```

*(Only raw loop gains `Kp` and `Ki` remain code constants inside [`board/scripts/fan-pid`](board/scripts/fan-pid).)*

```bash
# Inspect all 8 thermal zones, scaled RPM, and live PID duty
fan-check
show hardware fan

# Inspect live PID journal decisions
systemctl status fan-pid.service
journalctl -u fan-pid.service -n 25 --no-pager

# Diagnostic 100% fan test: stopping fan-pid automatically forces 100% PWM duty as its exit failsafe!
sudo systemctl stop fan-pid.service
fan-check

# Return to quiet automatic 8-zone PID control
sudo systemctl start fan-pid.service
```
