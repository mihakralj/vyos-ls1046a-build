# Tailscale (Kernel WireGuard + WGFP) and Headscale Implementation Plan

Status: **Planned (Phase 0 codebase audit completed against local tree)**
Channels: Both `rolling` (Debian 12) and `trixie` (Debian 13)
Target platform: NXP QorIQ LS1046A (4× Cortex-A72, DPAA1/FMan v3, Linux 6.18.x, VyOS Frontier)

---

## 1. Executive Summary & Architectural Goal

This plan defines the end-to-end design and phased implementation to run **Tailscale** and self-hosted **Headscale** as first-class VyOS 1.5 router features on the LS1046A platform, migrating Tailscale's data plane from userspace `wireguard-go` to Linux kernel WireGuard (`wireguard.ko`) accelerated by the repository's DPAA1 **WireGuard Fast Path (WGFP)**.

On the LS1046A (4× Cortex-A72 at 1.6 GHz nominal / up to 1.8 GHz):
- **CAAM (SEC 5.4)** cannot accelerate ChaCha20-Poly1305.
- **FDO (`fdo.ko`)** offloads cleartext L2/L3/NAT/VLAN/PPPoE in FMan silicon (~9.4–9.9 Gbit/s uni, ~3% CPU) and does not offload tunneled traffic.
- **WGFP (`dpaa_wgfp.c` + `drivers/net/wireguard/fastpath.c`)** pairs DPAA1 zero-copy fast-path forwarding with 4-core ARM64 NEON ChaCha20-Poly1305 inside kernel space, reaching **4.70 Gbit/s up / 4.77 Gbit/s down** across 4 streams (4.53–4.75 Gbit/s across 1–4 IPv4/IPv6 tunnels) while eliminating `/dev/net/tun` copies, syscall crossings, and Go GC/scheduling from the hot forwarding path.

By implementing a parallel Linux kernel backend (`NewKernelEngine`) behind `tailscale/tailscale`'s existing `wgengine.Engine` interface and exposing both `vpn tailscale` and `vpn headscale` in `vyos-1x`, a single LS1046A appliance can operate as:
1. **Mode A — Tailscale Client Only**: Kernel-WG + WGFP gateway connected to Tailscale SaaS or an external Headscale server.
2. **Mode B — Headscale Server Only**: Self-hosted Headscale v0.29.8+ coordination server with optional embedded DERP/STUN.
3. **Mode C — Co-Located Edge Hub**: Self-contained Headscale control plane (commit priority 890) + WGFP-accelerated Tailscale router, exit node, and Geneve Peer Relay (commit priority 900).

```mermaid
flowchart LR
    subgraph Hardware["LS1046A DPAA1 / FMan Silicon"]
        ETH["eth3 / eth4 (fsl_dpa, MTU 1500)"]
        FMAN["FMan PCD ehash"]
        FDO["FDO Cleartext Offload (~3% CPU)"]
        SINK["QMan WGFP Sinks (WQ6)"]
    end

    subgraph Kernel["Linux 6.18.x Kernel Data Plane"]
        WGFP["wireguard/fastpath.c + dpaa_wgfp.c (4-core NEON)"]
        WGKO["wireguard.ko (tailscale0, fwmark 0x80000)"]
        NFT["nftables: table inet ts-acl + VyOS zones"]
        STACK["netif_receive_skb() + table 52 + lo"]
    end

    subgraph Userspace["Control Plane & Relays (Zero Bulk Hot-Path CPU)"]
        SSOCK["sharedsock (AF_PACKET + cBPF / SOCK_RAW)"]
        MSOCK["magicsock (STUN / DISCO / DERP / Geneve)"]
        LOPROXY["127.0.0.1:&lt;port&gt; Loopback Relay Proxy"]
        TSD["tailscaled (NewKernelEngine + MagicDNS + PeerAPI + TSMP proto 99)"]
        HS["headscale v0.29.8+ (optional, priority 890, tcp/443 + udp/3478)"]
    end

    ETH --> FMAN
    FMAN -->|"Cleartext LAN↔WAN"| FDO
    FMAN -->|"Direct P2P WG 5-tuple"| SINK
    SINK -->|"MESSAGE_DATA (0x04)"| WGFP
    WGFP -->|"Zero-copy QMan TX"| ETH
    WGFP -->|"Non-0x01..0x04 punt (DISCO/STUN/Geneve)"| STACK
    WGKO <--> NFT
    STACK --> SSOCK
    SSOCK <--> MSOCK
    MSOCK <--> LOPROXY
    LOPROXY <-->|"Relayed peers only"| WGKO
    TSD -->|"wgctrl Netlink + nftables Netlink"| WGKO
    TSD -->|"SO_MARK 0x80000"| HS
```

---

## 2. Phase 0 Audit Findings (Verified Against Local Checkout)

Before implementation begins, auditing the local `vyos-ls1046a-build` tree against the design uncovered five concrete codebase realities that directly govern the implementation:

1. **WGFP RX Punt Fix Required for `sharedsock` DISCO/STUN/Geneve (`kernel/common/files/drivers/net/wireguard/fastpath.c`)**:
   - In `wgfp_rx_fast_frame()` (`fastpath.c:2587`), any UDP payload whose 4-byte type is not `MESSAGE_DATA` (`0x04`) returns `0` to fall back to `wgfp_rx_frame()`.
   - However, in `wgfp_rx_frame()` (`fastpath.c:2780-2818`), for untagged (non-VLAN, non-PPPoE) steered 5-tuples, `plain` evaluates to `true` for *any* valid UDP packet and invokes `wg_packet_receive()` directly—**bypassing `netif_receive_skb()` and `AF_PACKET` (`sharedsock`)**.
   - On an active Direct P2P Tailscale peer, incoming DISCO pongs on the steered 5-tuple would be silently dropped inside `wg_packet_receive()` with `-EINVAL`, causing `magicsock` to declare the direct path dead and oscillate between DERP and Direct.
   - **Required kernel fix**: In `wgfp_rx_frame()` before line 2808, inspect the 4-byte little-endian WireGuard message type at `udp + 1`. If `udp_len < sizeof(*udp) + 4` or `type` is not in `{MESSAGE_HANDSHAKE_INITIATION, MESSAGE_HANDSHAKE_RESPONSE, MESSAGE_HANDSHAKE_COOKIE, MESSAGE_DATA}`, set `plain = false` so the frame enters `netif_receive_skb()` (incrementing `wgfp_rx_stack`) and reaches `AF_PACKET`.

2. **WGFP Interface Binding Is Explicit via `wgfp_peer`, Not Name-Filtered (`fastpath.c` + `vyos-1x-059`)**:
   - `wgfp_peer_start()` (`fastpath.c:4379`) validates `dev->rtnl_link_ops->kind == "wireguard"`, so `tailscale0` is accepted natively without requiring a `wg*` name prefix.
   - WGFP only accelerates interfaces listed in `/sys/module/wireguard/parameters/wgfp_peer` (space-separated, max `WGFP_MAX_BIND = 8`).
   - Currently, `data/vyos-1x-059-wireguard-offload-auto.patch` computes `wgfp_ifaces` exclusively from `interfaces wireguard <wgN>` and overwrites `wgfp_peer` on every WireGuard commit.
   - **Required integration**: Extract a shared Python helper (e.g., in `python/vyos/utils/wgfp.py` or shared between `interfaces_wireguard.py` and `vpn_tailscale.py`) that collects the union of active `interfaces wireguard` devices and `vpn tailscale interface` (when `backend == 'kernel'` and `dataplane.wgfp` is not disabled) before writing `/sys/module/wireguard/parameters/wgfp_peer`, respecting `/sys/module/wireguard/parameters/wgfp_peer_lease`.

3. **WireGuard Conntrack Bypass Coordination (`vyos-1x-057`)**:
   - `data/vyos-1x-057-conntrack-wireguard-bypass.patch` renders `udp dport { ... } fib daddr type local counter notrack` and `udp sport { ... } counter notrack` in `table ip/ip6 vyos_conntrack` for all `interfaces wireguard <wgN> port` values.
   - Extend `system_conntrack.py` (and declare `conntrack` in `data/config-mode-dependencies/vyos-1x.json` for `vpn_tailscale`) to include `vpn tailscale port` (when `backend == 'kernel'` and not disabled), keeping the outer UDP port off conntrack on fallback/serial paths. Note: verify WAN `input` firewall policy explicitly permits `udp dport <port>` since `notrack` frames are `ct state untracked`.

4. **Verified WGFP Scatter-Gather Ceiling and Debugfs Paths**:
   - `kernel/common/files/include/linux/fsl/dpaa_wgfp.h:64` defines `DPAA_WGFP_MAX_CONTIG_MTU = 3300` (4096 B raw BMan buffer minus `skb_shared_info` and Erratum A050385 alignment/headroom). Ports above 1500 B / jumbo (9000–9578 B) produce `qm_fd_sg` frames that WGFP sinks release/drop.
   - Verified debugfs endpoints: `/sys/kernel/debug/dpaa_wgfp/{ctl,stats,stats_sw}` (from `dpaa_wgfp.c:2422-2425`) and `/sys/module/wireguard/parameters/{wgfp_peer,wgfp_peer_lease}` (from `fastpath.c`).

5. **Actual `vyos-1x` Patch Numbering & FDO Terminology**:
   - The current highest `vyos-1x` patch in `data/` is `data/vyos-1x-082-wireguard-psk-policy.patch`.
   - New patches use **`data/vyos-1x-083-vpn-tailscale.patch`** and **`data/vyos-1x-084-vpn-headscale.patch`** (plus targeted updates to `057`/`059` or a shared WGFP bind helper).
   - All CLI help text, telemetry labels, and docs use **FDO** (`fdo.ko`) terminology throughout.

---

## 3. LS1046A Hardware Envelope & Four Mandatory Pitfall Guards

### 3.1 Forwarding Regimes on LS1046A

| Forwarding Path | Execution Engine | Crypto | Measured LS1046A Throughput | Coexistence with Kernel Tailscale |
|---|---|---|---|---|
| **FDO Hardware Offload** (`fdo.ko` + FMan PCD) | FMan silicon flow classification + HM | Cleartext L2/L3/NAT/VLAN/PPPoE only | 9.42 / 9.90 Gbit/s uni (18.4 / 18.9 bidir); 6.08 Mpps @ 64 B (~3% CPU) | Coexists on physical ports for non-VPN LAN↔WAN, freeing all 4 cores for WGFP |
| **VPP AF_XDP Zero-Copy** | Userspace VPP over XSK BMan pools | Optional VPP plugins (not WGFP) | 5.4–9.3 Gbit/s TCP (1 core @ 100%, 1 GiB hugepages) | **Incompatible** on ports carrying `wireguard.ko` (netdevs renamed `defunct_*`) |
| **IPsec via CAAM (SEC 5.4)** | CAAM Job Rings + Linux forwarding | AES-GCM, SHA (no ChaCha20-Poly1305) | 1.61 up / 1.03 down (1 tun); 2.44 up / 1.23 down (4 tun) | Unavailable to WireGuard / Tailscale |
| **WGFP** (`dpaa_wgfp.c` + `fastpath.c`) | DPAA1 zero-copy + `wireguard.ko` + 4-core NEON | ChaCha20-Poly1305 (ARM64 NEON) | 1.32 up / 3.24 down (1 stream); **4.70 up / 4.77 down** (4 streams) | **Primary fast path** for Direct P2P Tailscale tunnels |
| **Standard Linux Forwarding** | `fsl_dpa` NAPI → `sk_buff` → Netfilter → FIB | Cleartext baseline | ~3.6 Gbit/s @ 1500 B; ~650 Mbit/s @ 64 B (700–1100 ns/pkt) | Fallback for relayed/unaccelerated flows |

At 4.77 Gbit/s TCP goodput (~632.9 MB/s encrypted WireGuard payload across 6.4 Gcycles/s), the aggregate budget is ~10.1–10.3 CPU cycles/byte. Any extra conntrack pass, userspace copy, or heavy per-packet lock directly erodes that ceiling.

### 3.2 Four Technical Pitfalls Engineered Around From Day One

1. **Tailscale v1.106 Hybrid Post-Quantum Handshakes (ML-KEM-768 / Noise `IKhfs+psk2`)**:
   - Tailscale v1.106+ initiates enlarged ML-KEM-768 hybrid handshakes (`e1` / `ekem1` tokens) against peers advertising `CapabilityVersion >= 152`. Mainline `wireguard.ko` drops them with `-EINVAL` in `validate_header_len()`.
   - **Fix**: Cap `tailcfg.CurrentCapabilityVersion` at **151** in kernel mode and force `wgcfg.PeerConfig.Hybrid = false`. This preserves Geneve Peer Relays (`>= 121`) and `TSMPDiscoKeyAdvertisement` (`>= 144`) while negotiating classical X25519 with stock v1.106+ peers.
   - **Headscale companion requirement**: Headscale **MUST be >= v0.29.8** (PR #3724). Earlier Headscale versions stamped the *receiving* node's capability version onto all peers in the NetMap, tricking v1.106+ peers into sending ML-KEM-768 handshakes to a capability-151 kernel router.

2. **WGFP Scatter-Gather (`qm_fd_sg`) Drops & MTU Discipline**:
   - Keep physical WAN/LAN ports serving Tailscale at **MTU 1500** (never 9000–9578 B jumbo).
   - Default `tailscale0` to **MTU 1280** (with optional DISCO PMTUD route promotion to **1360** via rtnetlink), avoiding IPv6/VLAN/PPPoE/Geneve outer fragmentation at <3% modeled throughput delta vs. 1420.
   - Run `ethtool -K <iface> sg off` (`disable-scatter-gather`) so locally originated router packets do not emit nonlinear SKBs (`nr_frags > 0`) into `dpaa_eth.c` `skb_to_sg_fd()`.
   - Enforce `tcp flags syn / syn,rst tcp option maxseg size set rt mtu` on `<iface>` forward flows.

3. **UDP Port Multiplexing & Relay↔Direct Handover Races**:
   - Do **not** patch `SO_REUSEPORT` + `BPF_PROG_TYPE_SK_REUSEPORT` onto `wg->sock4`/`wg->sock6` (userspace has no FD for kernel sockets to populate `BPF_MAP_TYPE_REUSEPORT_SOCKARRAY`, causing hash-split packet loss).
   - Use **`sharedsock`**: `wireguard.ko` owns UDP port `P` (default `41641`) unmodified; `magicsock` receives STUN, DISCO (`0x5453f09f92ac`), and Geneve via `AF_PACKET` + cBPF (explicitly rejecting WireGuard types `0x01–0x04`) and transmits via `SOCK_RAW` (`IP_HDRINCL`/`IPV6_HDRINCL`, `SO_MARK = 0x80000`, `RTM_GETROUTE` policy-route lookup, and incoming-destination source IP pinning).
   - Use **Loopback Endpoint Addressing** (`127.0.0.1:<proxy_port>` marked `SO_MARK = 0x80000`, never `lo` eBPF hooks or raw-socket IP spoofing) for `PathDERP` and `PathPeerRelayIPv4/6`.
   - Enforce a **Drain-Before-Switch** state machine (`ModeDirect` vs. `ModeRelayed`) under `endpoint.mu`: on Relay → Direct upgrade, halt loopback writes first (dropping in-flight relay stragglers), wait `drain-ms` (default 50 ms), then call Netlink `WG_CMD_SET_DEVICE` (`WGPEER_F_UPDATE_ONLY`, `WGPEER_A_ENDPOINT = direct_addr`). This prevents both silent kernel endpoint hijack back to `127.0.0.1` and the IPv6 `::1` cached reply-source martian leak (`Ip6InHdrErrors`).

4. **Eliminating `tstun` & `netstack` Without Breaking Tailscale Services**:
   - **MagicDNS**: Assign `100.100.100.100/32` and `fd7a:115c:a1e0::53/128` onto `tailscale0` via rtnetlink; bind `net/dns/resolver` directly on native UDP/TCP port 53 sockets; block remote `iifname "tailscale0"` ingress to `100.100.100.100` in nftables.
   - **PeerAPI (Exit-Node DoH)**: Bind native TCP listener on `<self-tailnet-ip>:<port>` using a fixed non-ephemeral port (default `10443`, constrained outside Linux's `32768–60999` SNAT range to avoid SNAT collisions).
   - **TSMP (IP Protocol 99)**: Open `SOCK_RAW` IP protocol 99 sockets (`AF_INET` & `AF_INET6`) with `SO_BINDTODEVICE` on `tailscale0`; drop proto 99 on physical WAN/LAN interfaces in nftables.
   - **ACLs / Grants**: Compile `wgengine/filter` atomically via nftables Netlink into `table inet ts-acl` (priority `filter + 5`, scoped to `iifname "tailscale0"` on `input` and `forward`), running `tailscaled` with `--netfilter-mode=nodivert` to coexist cleanly with VyOS firewall zones.
   - **Optional Selective Interception (Tailscale SSH / Serve / 4via6)**: Compiled out by default (`ts_omit_ssh`, `ts_omit_drive`, `ts_omit_taildrop`, `ts_omit_netstack`); if ever required later, use TC eBPF `BPF_PROG_TYPE_SCHED_CLS` `bpf_redirect()` to a secondary IP-less `ts-punt0` TUN.

---

## 4. `tailscale/tailscale` Fork Architecture (`NewKernelEngine`)

Base the fork on **Tailscale v1.102.1+** (specifically the v1.106.x line, which includes the `util/linuxfw` native-endian nftables fwmark fix `#11803` and connmark nil-deref guard `#19885`).

### 4.1 Subsystem Migration Map

| Package / File | Modification |
|---|---|
| `cmd/tailscaled/tailscaled.go` | Add `--wg-backend=kernel\|userspace` flag and kernel branch in `tryEngine()` calling `wgengine.NewKernelEngine`. Register `MagicSock`, `Router`, and `DNSManager` in `tsd.System`; leave `sys.Tun` and `sys.Netstack` unset (`GetOK()` already guards both). |
| `wgengine/kernel_linux.go` *(new)* | Implement `wgengine.Engine` using `golang.zx2c4.com/wireguard/wgctrl` and `vishvananda/netlink`. Eagerly push active peers and resolved `AllowedIPs` on `SetPeerRoutes`, `SyncDevicePeer`, `ResetDevicePeer`, and netmap updates (kernel `wg_xmit()` cannot lazily create peers). Always pass `WGDEVICE_F_REPLACE_PEERS` on `ResetAndStop()` / profile switch and `WGPEER_F_UPDATE_ONLY` on endpoint handovers. Poll `WG_CMD_GET_DEVICE` for `PeerByKey` / `RequestStatus` / `IdleFunc`. |
| `wgengine/magicsock/` | Detach `connBind` data path from `wireguard-go`; preserve lock order `magicsock.Conn.mu -> wgLock -> mu` via async Netlink endpoint callback. Add `sharedsock` (`AF_PACKET` + cBPF RX, `RTM_GETROUTE` + `SOCK_RAW` TX with `SO_MARK = 0x80000` and local-address source pinning) and per-peer `127.0.0.1:<proxy_port>` loopback proxies with Drain-Before-Switch handovers. |
| `ipn/ipnlocal/`, `control/controlclient/`, `wgengine/wgcfg` | Cap `tailcfg.CurrentCapabilityVersion` at `151` in kernel mode; force `wgcfg.PeerConfig.Hybrid = false`. Bind `peerAPIListeners` natively on self tailnet IPs on configured non-ephemeral port. |
| `net/packet/tsmp.go`, `net/dns/resolver` | Wire TSMP IP protocol 99 to `SOCK_RAW` sockets bound to `<iface>` (`OnTSMPPongReceived`). Bind MagicDNS resolver natively on `100.100.100.100:53` and `[fd7a:115c:a1e0::53]:53`. |
| `wgengine/filter/nft_linux.go` *(new)* | Compile `SetFilter()` / `SetJailedFilter()` atomically into `table inet ts-acl` at priority `filter + 5` via nftables Netlink (extending `util/linuxfw`), with `ct state established,related accept`, `ip protocol 99 accept`, PeerAPI port allow, and interval sets. |
| `wgengine/router/router_linux.go`, `net/netmon` | Reuse `osrouter` + `nftablesRunner` (`TS_DEBUG_FIREWALL_MODE=nftables`, `--netfilter-mode=nodivert`, fwmark `0x80000`/`0x40000` mask `0xff0000`, table `52`). Exclude `tailscale0` and all kernel `wg*` interfaces from `netmon` endpoint candidate discovery to prevent WireGuard-in-WireGuard loops. |

### 4.2 Compact ARM64 Binary Build (`featuretags` Allowlist)

Build `tailscaled` and `tailscale` natively on ARM64 with `--extra-small` / `featuretags` allowlist:
- **Include**: `udptransport`, `nattraversal`, `portmapper`, `listenrawdisco`, `advertise-routes`, `accept-routes`, `advertise-exit-node`, `use-exit-node`, `dns`, `peerapiserver` *(mandatory for exit-node DoH)*, `osrouter`, `iptables` *(gates `util/linuxfw` nftables)*, `health`, `unixsocketidentity`, `ipnbus`.
- **Omit**: `netstack` *(saves ~2.31 MB RAM once native MagicDNS/PeerAPI pass)*, `clientupdate`, `cachenetmap`, `logtail`, `netlog`, `ssh`, `drive`, `taildrop`, GUI/Kubernetes modules.

---

## 5. VyOS 1.5 Integration Design (`vyos-1x`)

Both features live under `vpn` (daemon-driven VPN model alongside `vpn openconnect`, `vpn sstp`, `vpn ipsec`) and ship as companion `vyos-1x` patches applied by `bin/ci-setup-vyos1x.sh` on both `rolling` and `trixie`:
- **`data/vyos-1x-083-vpn-tailscale.patch`** — `vpn tailscale` (commit priority **900**)
- **`data/vyos-1x-084-vpn-headscale.patch`** — `vpn headscale` (commit priority **890**)
- **Shared updates**: `interfaces_wireguard.py` (shared WGFP `wgfp_peer` binding helper) and `system_conntrack.py` (outer UDP `notrack` port list).

### 5.1 `vpn tailscale` Configuration Tree (`priority 900`)

| Subtree | Configuration Leaves (Defaults) |
|---|---|
| **Core & Lifecycle** | `disable`, `description <text>`, `interface <tailscaleN\|wgN>` (`tailscale0`), `backend <kernel\|userspace>` (`kernel`), `port <1-65535>` (`41641`), `state-directory <path>` (`/config/tailscale`), `ephemeral`, `hostname <name>`, `nickname <name>`, `operator <user>` (`vyos`), `vrf <vrf-name>`, `log-level <error\|info\|debug>` (`info`), `system disable-logtail` (default on), `system disable-update-check` (default on) |
| **Control Plane & Auth** | `login-server <url>`, `control-plane use-local-headscale`, `control-plane auto-enroll user <username>`, `authentication auth-key <secret>`, `authentication oauth client-id <id>` / `client-secret <secret>`, `authentication workload-identity id-token <secret>` / `audience <aud>`, `authentication exchange-attempts <1-100>` (`3`), `advertise-tags <tag:name>` (multi), `report-posture` |
| **Routing & Exit Node** | `routing accept-routes`, `routing advertise-routes <cidr>` (multi), `routing advertise-connector`, `routing disable-snat`, `routing table <1-252>` (`52`), `routing fwmark bypass <hex>` (`0x80000`), `routing fwmark subnet-route <hex>` (`0x40000`), `routing fwmark mask <hex>` (`0xff0000`), `routing disable-src-valid-mark`, `routing bird-socket <path>`, `exit-node advertise`, `exit-node use <target>`, `exit-node allow-lan-access` |
| **DNS & Native Services** | `dns accept-dns`, `dns magic-dns listen`, `dns magic-dns allow-lan-interface <ifname>` (multi), `services peerapi port <1024-32767\|61000-65535>` (`10443`), `services tsmp disable`, `services ssh enable`, `services accept-risk <lose-ssh\|all>`, `services webclient`, `services proxy http-listen <ip:port>`, `services proxy socks5-listen <ip:port>` |
| **Transport & Peer Relay** | `transport exclude-interface <ifname>` (multi; auto-excludes `<iface>` and all `interfaces wireguard`), `transport loopback-proxy-port-range <start-end>` (`20000-29999`), `transport relay-handover drain-ms <0-500>` (`50`), `peer-relay port <1-65535>`, `peer-relay static-endpoint <ip:port>` (multi) |
| **Firewall Coexistence** | `firewall netfilter-mode <nodivert\|off\|on>` (`nodivert`), `firewall acl-engine <nftables\|disabled>` (`nftables`), `firewall stateful-filtering`, `firewall shields-up`, `firewall allow-external-cgnat`, `firewall disable-clamp-mss` |
| **Dataplane (WGFP) & Metrics** | `dataplane mtu <1280-1500>` (`1280`), `dataplane pmtud`, `dataplane max-capability-version <121-151>` (`151`), `dataplane wgfp disable`, `dataplane disable-scatter-gather`, `dataplane txqueuelen <100-10000>` (`1000`), `dataplane status-poll-interval <1-60>` (`5`), `metrics listen-address <ip>`, `metrics port <1-65535>` (`9002`) |

**Commit-time `verify()` guards in `src/conf_mode/vpn_tailscale.py`**:
- Port collision checks across Tailscale (`port`, `peer_relay.port`, `services.peerapi.port`, `metrics.port`), co-located Headscale, and existing VyOS listeners.
- VPP & jumbo MTU guards when `backend == 'kernel'` and WGFP is enabled (reject if all WAN ports are VPP `defunct_*`; warn/reject on underlay Ethernet MTU > 1500).
- Reject `dataplane.max_capability_version > 151` in kernel mode.
- Reject `<iface>` collision with static `interfaces wireguard`; check fwmark overlap with VyOS PBR/QoS.
- Validate `use-local-headscale` requires enabled `vpn headscale` with `server-url` and forbids simultaneous `login-server`; warn/reject DNS deadlock when `dns.accept_dns` is set alongside local Headscale `override_local_dns`.
- Mutual exclusions (`exit-node advertise` vs `use`; `ephemeral` vs custom `state-directory`; `services ssh` requires `userspace` or TC eBPF punt); enforce IPv4/IPv6 forwarding sysctls when advertising routes or exit node.

**Two-tier zero-flap `apply()`**:
- **Tier 1 (daemon reload)**: Restart `tailscaled.service` only if `/run/tailscale/tailscaled.env` hash changed, then poll `/run/tailscale/tailscaled.sock`.
- **Tier 2 (hitless socket sync)**: Run `tailscale up --reset` only on auth/control-plane/tag changes or `NeedsLogin` (secrets written to `0600` files in `/run/tailscale/`, never CLI args); apply all other runtime prefs via `tailscale set`.
- **Post-apply**: Set link MTU/`txqueuelen`, run `ethtool -K <iface> sg off` if configured, update unified `/sys/module/wireguard/parameters/wgfp_peer`, and refresh TCPMSS clamping.

### 5.2 `vpn tailscale` Operational Mode Commands (`src/op_mode/vpn_tailscale.py`)

- **Read-only (`show`)**: `show vpn tailscale [status [detail]|ip [ipv4|ipv6]|peers [<peer>]|interfaces|routes|netcheck|derp-map|dns|exit-nodes|peer-relay|firewall|offload|profiles|whois <ip>|metrics|prefs|log [tail <N>]|version]`
  - `show vpn tailscale offload` merges `/sys/kernel/debug/dpaa_wgfp/stats`, `/sys/module/wireguard/parameters/wgfp_peer`, direct vs. loopback-proxied peer counts, `sharedsock` cBPF stats, `nstat -az Ip6InHdrErrors`, and concurrent FDO port offload status.
- **Session & diagnostics**: `connect vpn tailscale`, `disconnect vpn tailscale`, `authenticate vpn tailscale [qr]`, `set vpn tailscale profile <profile>`, `ping tailscale <peer> [count <N>] [mode <disco|tsmp|icmp|peerapi>] [until-direct]`, `test vpn tailscale derp <region-code>`, `monitor vpn tailscale <traffic|disco|events>`, `generate vpn tailscale bugreport`.
- **Clear / Reset / Restart**: `clear vpn tailscale counters`, `reset vpn tailscale peer <peer>`, `reset vpn tailscale peers`, `reset vpn tailscale authentication [force-reauth|logout]`, `restart vpn tailscale`.

### 5.3 `vpn headscale` Configuration Tree (`priority 890`)

Ships with **Headscale >= v0.29.8** (mandatory for PR #3724 per-peer capability version propagation) and a **version-adaptive template & CLI bridge** (`config_v029.yaml.j2` vs. `config_v030.yaml.j2`) so future upgrades to Headscale v0.30.0 (strict YAML schema, gRPC removal, positional CLI) do not break VyOS configs.

| Subtree | Configuration Leaves (Defaults) |
|---|---|
| **Core & Listening** | `disable`, `description <text>`, `server-url <url>` (required), `listen-address <ip>` (`0.0.0.0`), `port <1-65535>` (`443`, systemd `AmbientCapabilities=CAP_NET_BIND_SERVICE`), `state-directory <path>` (`/config/headscale`), `unix-socket <path>` (`/run/headscale/headscale.sock`, `0770`), `trusted-proxy <cidr>` (multi), `vrf <vrf-name>`, `grpc listen-address/port/allow-insecure` (0.29.x only), `metrics listen-address/port` (`127.0.0.1:9090`), `log level/format`, `system disable-update-check` (default on) |
| **TLS & VyOS PKI** | `tls pki-certificate <cert-name>` *(exports full X.509 chain via `vyos.pki.find_chain()` for Android compatibility)*, `tls cert-file/key-file`, `tls acme hostname/challenge-type/http-listen-address/url/email`, `tls reverse-proxy-termination` |
| **Prefixes & Embedded DERP** | `prefixes ipv4` (`100.64.0.0/10`), `prefixes ipv6` (`fd7a:115c:a1e0::/48`), `prefixes allocation <sequential\|random>`, `derp server enable`, `derp server region-id <900-999>` (`999`), `derp server region-code/region-name/stun-listen-address (0.0.0.0:3478)/ipv4/ipv6`, `derp server disable-client-verification`, `derp server no-auto-add-region`, `derp disable-default-map`, `derp map-url/map-file/disable-region/disable-auto-update/update-frequency (3h)` |
| **DNS, Policy, DB, OIDC & Tuning** | `dns disable-magic-dns`, `dns base-domain` (`tailnet.internal`), `dns disable-override-local-dns`, `dns nameserver global/split`, `dns search-domain`, `dns extra-record/extra-records-file`, `policy mode <file\|database>` (`file`), `policy file <path>`, `policy default-deny`, `policy randomize-client-port`, `policy tag-owner`, `policy auto-approve route/exit-node`, `policy peer-relay-grant` (`tailscale.com/cap/relay`), `policy grant` (`source/destination/ip/via`), `database type <sqlite\|postgres>` (`sqlite`, WAL mode), `oidc ...` (`0600` secret file), `node expiry/ephemeral inactivity-timeout (>65s)/ha-routes/device-approval (0.30+)`, `features ...`, `tuning ...` |

**Commit-time & apply behavior (`src/conf_mode/vpn_headscale.py`)**:
- `verify()`: Validates `server-url`, TLS mode mutual exclusion, VyOS PKI cert, `https://` when embedded DERP is enabled, prefix bounds (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`), `inactivity_timeout > 65s`, port collisions against `service https` / `vpn openconnect` / `vpn tailscale`, Headscale version >= 0.29.8 warning/check when kernel Tailscale is active, and rejects `grpc` on 0.30+.
- `generate()`: Writes `0600` TLS/OIDC/DB secrets in `/run/headscale/`, renders `config.yaml`, `policy.hujson`, and `derp-disabled.yaml`, and runs pre-flight `headscale configtest` (0.29) or `headscale check all` (0.30) + offline HuJSON syntax validation before touching the live daemon.
- `apply()`: Hitless SIGHUP / `headscale policy reload` when only `policy.hujson` changed; otherwise `systemctl reload-or-restart headscale.service` and wait for `/run/headscale/headscale.sock` readiness before returning to priority 900 (`vpn tailscale`).

### 5.4 `vpn headscale` Operational Mode Commands (`src/op_mode/vpn_headscale.py`)

- **Inspect & test**: `show vpn headscale [status|users [<user>]|nodes [<id\|name>] [user <user>]|routes [node <id>]|preauth-keys [user <user>]|api-keys|policy|config|derp|log [tail <N>]|version]`, `test vpn headscale config`, `test vpn headscale policy [file <path>]`.
- **Admin lifecycle** (auto-translating 0.29 vs 0.30 CLI syntax): `add/set/delete vpn headscale user`, `generate/expire/delete vpn headscale preauth-key`, `generate/expire/delete vpn headscale api-key`, `approve vpn headscale registration`, `approve/reject vpn headscale node`, `approve/clear vpn headscale routes`, `set/expire/delete vpn headscale node`, `set/reload vpn headscale policy`, `restart vpn headscale`.

---

## 6. Packaging & CI Integration

To build and ship `tailscaled`, `tailscale`, and `headscale` into both `rolling` and `trixie` ISOs:
1. Add ARM64 Go build scripts (e.g., `bin/ci-build-tailscale.sh` building our kernel-WG fork with `featuretags`, and `bin/ci-build-headscale.sh` building pinned `headscale >= v0.29.8` into `.deb` packages cached in `bin/ci-build-packages.sh`).
2. Ship systemd units (`tailscaled.service` reading `/run/tailscale/tailscaled.env`, `headscale.service` running as unprivileged `headscale:headscale` with `AmbientCapabilities=CAP_NET_BIND_SERVICE`) disabled by default until configured via VyOS commit (`data/hooks/96-enable-services.chroot` / package postinst).
3. Add `data/vyos-1x-083-vpn-tailscale.patch` and `data/vyos-1x-084-vpn-headscale.patch` (plus `057`/`059` coordination) to both `rolling` and `trixie` branches, verifying `git apply --3way --check` and `### Cached N vyos-1x .deb(s)` in CI.

---

## 7. Phased Implementation & Verification Roadmap

### Phase 1 — Kernel WGFP Non-WG Punt Guard (LS1046A Dev Loop)
- **Change**: Add the 4-byte WireGuard message-type check in `wgfp_rx_frame()` (`kernel/common/files/drivers/net/wireguard/fastpath.c`) so non-`0x01..0x04` UDP packets on steered 5-tuples set `plain = false` and punt to `netif_receive_skb()`.
- **Failing check first**: Send a synthetic UDP packet with DISCO magic `0x5453f09f92ac` on an active WGFP-steered `wg0` 5-tuple and observe it missing from `tcpdump`/`AF_PACKET` (`wgfp_rx_stack` does not increment).
- **Verify**: `bin/test-fixups.sh`, `bin/kernel-roundtrip.sh verify`, `bin/dev-build.sh kernel`, and DUT confirmation that DISCO magic reaches `AF_PACKET` while `MESSAGE_DATA` remains on WGFP at ~4.7 Gbit/s.

### Phase 2 — `tailscale/tailscale` Fork: `NewKernelEngine` & Direct P2P
- **Change**: Fork `tailscale/tailscale` (v1.106.x line), add `--wg-backend=kernel` in `cmd/tailscaled/tailscaled.go`, implement `wgengine/kernel_linux.go` (`wgctrl` + `vishvananda/netlink`), cap `CapabilityVersion = 151` with `Hybrid = false`, eager peer/AllowedIPs sync, `WGDEVICE_F_REPLACE_PEERS` on reset, and exclude `tailscale0`/`wg*` from `netmon`.
- **Verify**: Direct P2P handshake and ping against unmodified stock Tailscale v1.106+ peer; `tailscale logout` leaves 0 peers in `wg show`.

### Phase 3 — `sharedsock`, Native MagicDNS / PeerAPI / TSMP, & Loopback Relay Proxy
- **Change**: Implement `AF_PACKET` + cBPF + `RTM_GETROUTE` `SOCK_RAW` `sharedsock` in `magicsock`; bind native MagicDNS (`100.100.100.100:53`, `[fd7a:115c:a1e0::53]:53`), non-ephemeral PeerAPI (`10443`), and `SOCK_RAW` IP proto 99 TSMP; implement per-peer `127.0.0.1:<proxy_port>` loopback proxies for DERP & Geneve Peer Relays with Drain-Before-Switch `WGPEER_F_UPDATE_ONLY` handovers.
- **Verify**: `dig @100.100.100.100`, exit-node client DNS (`flags: ... ra`), `tailscale ping --tsmp`, and forced DERP ↔ Direct IPv4/IPv6 handover stress test confirming `nstat -az Ip6InHdrErrors == 0` and no endpoint hijack back to `127.0.0.1`.

### Phase 4 — Atomic nftables ACLs & Compact Binary Build
- **Change**: Implement `wgengine/filter/nft_linux.go` compiling `SetFilter`/`SetJailedFilter` atomically into `table inet ts-acl` (priority `filter + 5`), run `--netfilter-mode=nodivert`, add TCPMSS clamping, and rebuild with `--extra-small` `featuretags` allowlist (omitting `netstack`).
- **Verify**: Atomic ACL updates enforce allow/deny without dropping established flows or clobbering VyOS firewall zones.

### Phase 5 — `vyos-1x` Patches (`083`/`084`) & CI Packaging
- **Change**: Author `data/vyos-1x-083-vpn-tailscale.patch`, `data/vyos-1x-084-vpn-headscale.patch`, shared WGFP `wgfp_peer` binding helper (`vyos-1x-059`), and conntrack bypass extension (`vyos-1x-057`); wire ARM64 package builds for `tailscale` and `headscale >= v0.29.8`.
- **Verify**: RelaxNG XML validation, `git apply --3way --check` on both `rolling` and `trixie`, and clean CI ISO build.

### Phase 6 — End-to-End Hardware Acceptance Suite (Cold-Booted LS1046A DUT)
1. **Control & PQ Interop**: Join unmodified stock v1.106+ Linux/macOS/mobile clients over both Tailscale SaaS and local Headscale `>= v0.29.8` (PR #3724); verify classical X25519 handshakes with zero `-EINVAL` drops and zero stale peers after logout/profile switch.
2. **WGFP Fast-Path Lock & Zero SG Drops**: Under 4-stream `iperf3` over Direct P2P Tailscale at MTU 1280 and 1360, verify goodput tracks within ~3% of static-WG WGFP (~4.5–4.7 Gbit/s), `/sys/kernel/debug/dpaa_wgfp/stats` hit counters increment, and SG drop counters remain `0` across 1-stream, 4-stream, and 64 B / 256 B loads.
3. **Relay ↔ Direct Resilience**: Force peers onto embedded DERP and Geneve Peer Relay (`udp/40000`), then lift blocks across IPv4 and IPv6; confirm `Ip6InHdrErrors == 0`, `wg show` stays locked to direct WAN `ip:port`, and RTT drops to direct baseline.
4. **FDO Coexistence & Thermal Stability**: Drive 9+ Gbit/s cleartext LAN↔WAN through FDO on separate ports concurrently with 4-stream WGFP Tailscale; confirm CPU headroom and thermal stability via `fan-check` / `fan-pid`.
5. **Dual-Mode Cold-Boot & Zero-Touch Enrollment**: Cold-boot with both `vpn headscale` (890) and `vpn tailscale` (900) configured (`use-local-headscale` + `auto-enroll`); verify Headscale socket readiness before `tailscaled` enrolls, zero DNS deadlock, and auto-approved subnet/exit-node routes in `show vpn headscale routes`.
