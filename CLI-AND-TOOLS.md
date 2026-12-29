# CLI Commands & Bundled Tools (`CLI-AND-TOOLS.md`)

Stock VyOS knows nothing about Frame Manager external-hash tables, QMan CEETM shapers, or I2C RGBW LED matrices. This reference catalogues every configuration node, operational `show` command, `/usr/local/bin` diagnostic utility, and third-party package added by VyOS Frontier on the LS1046A board.

Sources live in `data/vyos-1x-*.patch`, `data/vyos-1x-files/`, [`board/scripts/`](board/scripts/), [`bin/ci-build-iso.sh`](bin/ci-build-iso.sh), and [`bin/ci-install-extra-packages.sh`](bin/ci-install-extra-packages.sh). For direct `sysfs`/`/dev/i2c` recipes, LED palettes, and thermal behavior, see [`HWCTL.md`](HWCTL.md); for installation, see [`INSTALL.md`](INSTALL.md).

```mermaid
flowchart LR
    Cfg["Config Mode (set / commit)"] --> FDO["FDO Offload (routed, NAT, VLAN, PPPoE, bridge, IPsec, WGFP)"]
    Cfg --> QoS["Hardware QoS (CEETM shaper & FMan ingress policer)"]
    Cfg --> Svc["Control Plane (RPZ DNS, fan/LED policy, PQ crypto, MCP)"]
    Op["Operational Mode (show / update)"] --> Obs["show offload, show hardware, show dns forwarding filtering"]
    Shell["Shell Tools (/usr/local/bin)"] --> Probes["8x *-check probes, support-bundle, led, pcd-snapshot, ynl"]
```

---

## 1. Configuration Commands

Enter all commands below inside configuration mode (`configure` -> `set ...` -> `commit` -> `save`).

### 1.1 Hardware Routing, L2 & Tunnel Offload (`FDO`)

Implemented by `vyos-1x` patches `031`, `036..039`, `043`, `051..055`, `058`, `059`, `062..064`, and `070`.

```text
set interfaces ethernet eth<n> offload ipv4
set interfaces ethernet eth<n> offload ipv6
```

| Property | Runtime Behavior |
| :--- | :--- |
| **Effect** | Arms FMan external-hash (`ehash`) hardware forwarding on `eth<n>` for that address family (`ipv4` and `ipv6` arm independently). |
| **Eligible ports** | `eth0`..`eth4` (by convention `eth0` stays un-offloaded as your out-of-band SSH lifeline). |
| **Automatic protocol coverage** | Engaging a port automatically enables hardware acceleration for routed TCP/UDP, NAT44/NAT66/PAT, 802.1Q VLAN pop/push/translate, PPPoE (including PPPoE-over-VLAN), L2 bridging, WireGuard outer-path fastpath (`WGFP`, patch `059`), and site-to-site IPsec ESP (`hw_offload = auto` when `fdo.ipsec=1`, patch `070`). Separate `offload vlan`, `offload pppoe`, and legacy pre-FDO `offload` sub-leaves are retired (`039`, `054`). |
| **Netdev flags** | Enables `hw-tc-offload` (`052`); keeps software RPS disabled unless `offload rps` is explicitly configured. |
| **Commit guards** | Commit aborts if `/usr/local/bin/vyos-offload-fdo` returns an error or if port MTU falls outside **`1280`..`9000`** (`037`). When Suricata IPS or software NetFlow accounting is active on an offloaded port, commit emits an explicit bypass warning (`062`, `064`). |

#### Zero-Boilerplate Flow Learning (`VYOS_FLOWTABLE_FDO_AUTO`)

Factory default config (`board/vyos-config/config.boot.dhcp`) enables `offload ipv4` and `offload ipv6` on `eth1`..`eth4` along with an explicit hardware flowtable `FT` covering `eth1`..`eth4`. Under patch `058`, even if you delete `FT` or build a fresh config from scratch, you do not have to write manual `firewall flowtable` stanzas to offload routed traffic:
- Any FDO-armed port not listed in a user-defined `firewall flowtable` automatically joins the generated hardware flowtable `VYOS_FLOWTABLE_FDO_AUTO` for its armed IP families.
- A generated chain `VYOS_FDO_AUTO_FORWARD` at priority `filter + 10` runs *after* your firewall filter chains, so only firewall-accepted established TCP/UDP flows enter FMan silicon.
- Control-plane ALG ports stay in Linux software automatically: **TCP `21` (FTP)**, **TCP `1723` (PPTP)**, **TCP `5060` / `5061` (SIP)**, and **UDP `5060` / `5061` (SIP)**.
- Deleting the `offload` leaves removes the port from the generated flowtable cleanly.

#### Optional Explicit Hardware Flowtable & Admission Tuning

Define an explicit `firewall flowtable` whenever you want custom per-rule exclusions; ports listed there leave the auto-generated table automatically:

```text
set firewall flowtable FT interface eth3
set firewall flowtable FT interface eth4
set firewall flowtable FT offload hardware
set firewall ipv4 forward filter rule 10 action offload
set firewall ipv4 forward filter rule 10 offload-target FT
set firewall ipv4 forward filter rule 10 state established
set firewall ipv4 forward filter rule 10 state related

# Global admission thresholds (apply to both auto and explicit flowtables)
set firewall global-options hardware-offload-min-packets 16
set firewall global-options hardware-offload-delay 0
```

- `action offload` is non-terminal: place it ahead of any broad `state established action accept` rule so established packets are not accepted before hitting the offload target (patch `038` warns on global state-policy shadowing).
- `hardware-offload-min-packets <0-10000>` (`063`, default `16`): keeps short 2-packet DNS queries and scans out of hardware tables (`ct packets >= 16`); `0` offloads immediately.
- `hardware-offload-delay <0-60000>` (`055`, default `0` ms): writes `/sys/module/fdo/parameters/offload_delay_ms`.
- Repeat the forward filter `action offload` rule under `firewall ipv6` for IPv6 traffic when using an explicit flowtable.

#### L2 Bridge Hardware Offload

Offload follows the physical port. A VLAN is offloaded when its port is. A bridge is offloaded for an address family only when **every** member is (`offload ipv4` / `ipv6`): one member that is not, such as `wlan0` or a disabled port, keeps all switched and routed traffic of that bridge in software (`094`). Its offloaded members keep offload for traffic outside the bridge.

Arming all member ports of a Linux bridge (`br<n>`) offloads known-unicast IPv4/IPv6 forwarding between them without requiring a flowtable (`051`):

```text
set interfaces bridge br0 member interface eth3
set interfaces bridge br0 member interface eth4
set interfaces ethernet eth3 offload ipv4
set interfaces ethernet eth4 offload ipv4
```

- Initial packets traverse the Linux bridge so bridge-family `nftables` filters evaluate normally; accepted `(src_mac, dst_mac)` pairs then program into FMan and appear in `show bridge br0 fdb` with `offload extern_learn`, aged directly from silicon hit counters.
- ARP, broadcast, multicast, unknown-unicast floods, STP non-forwarding ports, and isolated/locked ports stay in software.

#### Disabling Offload & Module Parameters

To disarm hardware offload on an interface cleanly:

```text
delete interfaces ethernet eth3 offload
```

For bench diagnosis without editing `config.boot`, `fdo.ko` exposes parameters under `/sys/module/fdo/parameters/`:
- **Writable runtime kill switches (`0644`, non-persistent across reboots, default `1`):** `bridge_offload`, `vlan_offload`, `vlan_push_only`, `pppoe_offload`, `nat44_offload`, `nat66_offload`, `ipv6_hw_frag`, `tcp_ctl_punt`, and `ttl_punt`:
  ```bash
  echo 0 | sudo tee /sys/module/fdo/parameters/bridge_offload
  ```
- **Read-only module-load parameters (`0444`, set at `modprobe fdo ...` load time):** `ipsec` (default `1`), `ipsec_steer` (default `1`), and `ipsec_ports`.

---

### 1.2 Hardware QoS: QMan CEETM Shaper & FMan Ingress Policer

#### Egress Hierarchical Shaping, WRED & WBFS (`vyos-1x-061`)

Adding the `offload` leaf to a VyOS HTB shaper moves egress rate limiting, priority classes, frame-mode WRED (`random-detect`), and 8-class-queue Weighted Bandwidth Fair Scheduling (`WBFS`) into the LS1046A QMan CEETM hardware block ([`plans/FDO-QOS-CEETM-PLAN.md`](plans/FDO-QOS-CEETM-PLAN.md)):

```text
set qos policy shaper WAN-OUT bandwidth '2gbit'
set qos policy shaper WAN-OUT offload
set qos policy shaper WAN-OUT default bandwidth '100%'
set qos policy shaper WAN-OUT default queue-type 'random-detect'
set qos interface eth4 egress 'WAN-OUT'
```

Shaped traffic sustains `9.42 Gbit/s` line rate at `0.43 ms` loaded WRED latency (`1.66 ms` under tail-drop FIFO) without loading the Cortex-A72 cores.

#### Ingress Hardware Policer (`vyos-1x-024`, `025`)

Programs an in-silicon FMan Policer profile (`srTCM`, upgraded to two-rate `trTCM` when `peak-bandwidth` is set) via `tc matchall -> police` (`skip_sw` / `in_hw`):

```text
set interfaces ethernet eth3 ingress-policer bandwidth 1gbit
set interfaces ethernet eth3 ingress-policer burst 256kb
set interfaces ethernet eth3 ingress-policer peak-bandwidth 2gbit
```

Verify hardware residency with `tc -s filter show dev eth3 ingress` (software counters stay `0` because drops execute inside FMan). **Test policer edits with a small ping burst rather than an `iperf3` flood** (`AGENTS.md` safety rule).

---

### 1.3 WireGuard Conntrack Bypass & Post-Quantum Crypto Policy

- **WireGuard outer-UDP conntrack bypass (`056`, `057`):** WireGuard listen-port UDP packets skip netfilter conntrack by default so `WGFP` avoids per-packet conntrack lock contention. Re-enable tracking only if stateful outer-UDP firewall rules require it:
  ```text
  set system conntrack disable-wireguard-bypass
  ```
- **WireGuard PQ pre-shared key policy (`082`):** `set interfaces wireguard wg0 require-preshared-key` rejects commits where any enabled peer omits a 256-bit `preshared-key` ([`specs/wireguard-pq-psk.md`](specs/wireguard-pq-psk.md)).
- **IPsec hybrid ML-KEM (`067`):** `additional-key-exchange` under IPsec IKE/ESP groups pairs post-quantum ML-KEM with classical DH groups on strongSwan `6.0.7+` / `6.1.0`.
- **SSH post-quantum KEX (`066`):** Exposes hybrid PQ key-exchange algorithms (`sntrup761x25519-sha512` / `mlkem768x25519-sha256`) under `service ssh key-exchange`.

---

### 1.4 Native DNS Response Policy Zone (RPZ) Filtering (`vyos-1x-079`, `080`)

Compiles HTTPS RPZ blocklists and local allow/block domain rules directly into PowerDNS Recursor without running a second DNS proxy container ([`specs/dns-forwarding-filtering-spec.md`](specs/dns-forwarding-filtering-spec.md)):

```text
set service dns forwarding filtering list oisd url 'https://big.oisd.nl/rpz'
set service dns forwarding filtering list oisd update-interval '24'
set service dns forwarding filtering list oisd max-size '16'
set service dns forwarding filtering allow-domain 'example.org'
set service dns forwarding filtering block-domain 'telemetry.example.com'
```

*(Total `max-size` across all configured feeds is capped at `64 MiB`, `1`..`32 MiB` per feed.)*

---

### 1.5 HTTPS API & Model Context Protocol (`MCP`) Endpoint (`vyos-1x-041`)

Disabled by default. Exposes an authenticated MCP server over HTTPS or SSH `stdio` (`vyos-mcp`, see [`docs/agent-mcp-status-mock.md`](docs/agent-mcp-status-mock.md)):

```text
set service https api keys id mykey key '<secret>'
set service https api mcp
set service https api mcp mode read-only        # default; or read-write
set service https api mcp introspection         # expose schema resources
```

---

### 1.6 Console, Port Pinning, MTU & Image Management Adjustments

- **Serial console (`001`, `023`):** Defaults to `ttyS0` at `115200` without restarting `serial-getty` on unrelated commits.
- **Deterministic port order (`027`):** Maps `eth0`..`eth4` left-to-right across the front panel via FMan DT unit-address sorting; explicit `set interfaces ethernet eth<n> hw-id <mac>` always overrides DT position.
- **Ethtool offloads (`034`):** Hides unsupported `lro`/`tso` hardware leaves while exposing `gro`, `gso`, `sg`, and `rps`.
- **MTU ceilings (`037`, `069`):** Kernel DPAA1 ports allow up to `9578` MTU (`fsl_dpaa_fman.fsl_fm_max_frm=9600`), FDO admits `1280`..`9000` MTU, and VPP `AF_XDP` ports enforce `<= 1766` MTU under default XSK buffer sizing ([`plans/FDO-JUMBO-MTU-PLAN.md`](plans/FDO-JUMBO-MTU-PLAN.md)).
- **Image lifecycle (`006`, `009`, `011`, `028`, `074`, `077`):** `add system image latest` / `<url>` stages kernel + DTB, updates `/boot/vyos.env`, preserves config groups, and self-heals NOR `bootcmd`; `install image` remains restricted to live USB / `toram` media.

---

### 1.7 Chassis Thermal & Status LED Policy

Persistent configuration nodes in `data/vyos-1x-files/interface-definitions/system_hardware_{fan,led}.xml.in` drive `fan-pid` and `monoledd` ([`HWCTL.md`](HWCTL.md)):

```text
# Configure target setpoint and critical threshold (0-100 C) for any of the 8 thermal zones:
# Zones: memory, serdes, fman, cpu-int, crypto, pcb, cpu-ext, sfp-plus
set system hardware fan zone sfp-plus setpoint '60'
set system hardware fan zone sfp-plus critical '80'

# Configure front-panel LP5812 RGBW status LED behavior:
# Modes: auto (monoledd FMan frame-rate ramp), fixed (static RRGGBBWW color), off
set system hardware led mode 'auto'
set system hardware led mode 'fixed'
set system hardware led color '00336600'
```

---

## 2. Operational Commands

| Command | Output & Mechanism |
| :--- | :--- |
| `show offload config` | Per-port IPv4/IPv6/NAT44/NAT66/policer CLI intent vs live FMan armed state, active/max flow counts, and per-cause software fallback counters. |
| `show offload flow` | Live FMan hardware flow table dump (`ynl --family fdo`), including NAT translations, age, packet/byte counters, and fallback totals. |
| `show interfaces ethernet eth<n> offload fdo flows` | Hardware-offloaded flows scoped to a single ingress/egress port (`hw`/`sw` state, age, packets, bytes). |
| `show hardware dpaa [ports\|fman\|raw]` | DPAA1 complex summary, `mEMAC`-to-`ethN` map, FMan microcode & 384 KiB MURAM occupancy, or raw JSON. |
| `show hardware crypto [all\|raw]` | CAAM SEC 5.4 Job Ring status, registered `/proc/crypto` hardware ciphers, or JSON. |
| `show hardware fan` | All 8 thermal zones (5 SoC TMU + 3 board `TMP431`) and `EMC2305` PWM duty + scaled RPM (`/run/fan-pid/floors`). |
| `show hardware led` | Front-panel `LP5812` RGBW LED mode (`monoledd`) and active channel values. |
| `show hardware firmware` | Running vs on-flash U-Boot, QSPI `/proc/mtd` layout, FMan microcode version, and `/boot/vyos.env`. |
| `show interfaces ethernet eth<n> physical offload` | Active `ethtool -k` offload flags (with impossible LRO/TSO rows omitted). |
| `show cpu` / `show hardware` | ARM64 Cortex-A72 topology and board DT/EEPROM summary (`029`). |
| `show dns forwarding filtering {sources\|lists\|list <name>\|statistics}` | RPZ feed requirements, active feed health, per-feed refresh logs, and PowerDNS RPZ hit statistics (`079`, `080`). |
| `update dns forwarding filtering list <name>` | Queues an immediate asynchronous HTTPS refresh of a configured RPZ blocklist (`079`). |

---

## 3. Shell Utilities in `/usr/local/bin/`

All eight `*-check` probes return **`0` healthy**, **`1` fault**, **`2` wrong board / feature absent** (full guide in [`HWCTL.md`](HWCTL.md#1-built-in--check-diagnostic-scripts)):

| Utility | Role |
| :--- | :--- |
| `dpaa1-check` | Audits FMan/QMan/BMan DT nodes, built-in DPAA1 drivers, MURAM, mEMACs, MDIO, and `AF_XDP` counters. |
| `sfp-check` | Decodes SFP/SFP+ EEPROMs (`ethtool -m`) and emits `SFP_QUIRK_F(...)` lines for Rollball `10GBASE-T` modules. |
| `fan-check` | Audits all 8 thermal zones (5 TMU + 3 `TMP431`), `EMC2305` duty/scaled RPM, and `fan-pid.service` health. |
| `caam-check` | Audits CAAM SEC 5.4 Job Rings, `/proc/crypto` ciphers, `caam-rng`, and FDO-to-SEC queues. |
| `xsk-zc-check` | Audits `AF_XDP` zero-copy RX ring state (**dormant**, **ZC-armed**, or **fault**) on `eth3`/`eth4`. |
| `fdo-check` | Layer-by-layer read-only health audit of `fdo.ko`, `fdo` netlink, VyOS config, and `nftables` flowtables. |
| `vpp-check` | Audits VPP `AF_XDP` zero-copy posture (`isolcpus=3`, hugepages, `libxdp.so`, `xsks_map`, `ZCBIND`); `--capability-json` emits the VPP-owned ports for `show system acceleration`. |
| `firmware-check` | Audits U-Boot, QSPI `/proc/mtd` fingerprints, FMan `210.10.1` QEF header, and `/boot/vyos.env` (run with `sudo`). |
| `support-bundle` | Aggregates version, config, `fdo-check`, `firmware-check`, and `dmesg` into one paste-ready report (`sudo support-bundle`). |
| `pcd-snapshot` | Captures/diffs FMan PCD registers (`capture\|diff\|show`) for `S0`/`S1` reversibility proofs (test on `eth3` only, never `eth0`). |
| `fdo-ipfix-exporter` | RFC 7011 IPFIX v10 UDP flow exporter polling silicon-backed counters from `fdo.ko` via YNL ([`plans/FDO-SILICON-TELEMETRY-PLAN.md`](plans/FDO-SILICON-TELEMETRY-PLAN.md)). |
| `frontier-telemetry` | Read-only unified drop, offload-fallback, CAAM and SFP DOM counters as Prometheus text or JSON (`sudo frontier-telemetry --format json`; model in [`specs/frontier-drop-telemetry.md`](specs/frontier-drop-telemetry.md)). |
| `ynl` | Vendored Linux kernel Python YNL client (`ynl --family fdo ...`; see [`board/ynl/VENDORED.md`](board/ynl/VENDORED.md)). |
| `led` | Smooth 50 ms RGBW LED CLI + 32-step throughput palette ([`HWCTL.md`](HWCTL.md#2-front-panel-rgbw-status-led-led--monoledd)). |
| `fan-pid` / `monoledd` | Systemd background services: 8-zone PID fan control and FMan QMI frame-rate LED driver. |
| `vyos-offload-fdo` / `vyos-postinstall` / `vyos-mcp` | Internal CLI/boot/MCP helpers invoked by `vyos-1x` and `ssh vyos@<router> vyos-mcp`. |

---

## 4. Bundled Third-Party Packages & CI-Built Components

- **Debian & custom packages (`--custom-package` in [`bin/ci-build-iso.sh`](bin/ci-build-iso.sh) + `arm64.toml`):**
  - *Shell & editors:* `vim-tiny`, `tmux`, `tree`, `jq`, `ripgrep`, `ncdu`, `btop`
  - *Traffic generation & benchmarking:* `iperf3`, `netperf`, `nuttcp`, `flent`, `hping3`, `fping`, `mtr-tiny`, `socat`, `ngrep`, `iftop`
  - *Packet & flow inspection:* `ethtool`, `iproute2`, `nftables`, `conntrack`, `wget`, `fastnetmon`
  - *Tracing & runtime libs:* `strace`, `lsof`, `psmisc`, `sysstat`, `binutils`, `libatomic1` (via `arm64.toml`)
  - *Boot & firmware:* `u-boot-tools`, `libubootenv-tool` (`fw_printenv`/`fw_setenv`), `grub-efi-arm64-signed`
  - *Containers:* `containernetworking-plugins`, `skopeo`, `catatonit`, `uidmap`, `fuse-overlayfs`
- **Static CLI binaries ([`bin/ci-install-extra-packages.sh`](bin/ci-install-extra-packages.sh)):** Ookla `speedtest`, `bandwhich`, `trippy` (installed on `$PATH` as `trip`), `gping`, and `doggo`.
- **Compiled from source in CI:** Linux kernel (`6.18.y` on `rolling`, `7.x` on `trixie`) with built-in `lp5812` LED driver (`CONFIG_LEDS_LP5812=y`), MOK-signed out-of-tree modules (`fdo.ko` in `vyos-fdo-modules`, `accel-ppp-ng` `ipoe.ko`/`vlan_mon.ko`, `jool`, `nat-rtsp`, `vyos-ipt-netflow`), patched `vyos-1x`, and rebuilt `vyos-http-api-tools` (MCP SDK).
