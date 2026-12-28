# VyOS Frontier LS1046A (`FDO`, formerly `ASK2`) Benchmarks

These are the measured hardware results for **VyOS Frontier on the NXP LS1046A board** running **FDO** (FMan DPAA1 Offload, formerly ASK2). FDO hands established flows to the LS1046A Frame Manager (FMan) and Queue Manager (QMan). Dedicated silicon forwards the packets while the four Cortex-A72 cores stay free for control-plane work. Linux still inspects the opening packets of every flow, owns `nftables` firewall and conntrack state, and decides what enters hardware.

Raw CSV figures live in [`benchmarks/mono-gateway-performance.csv`](benchmarks/mono-gateway-performance.csv) under the historical column header `VyOS HW offload (ASK2)`. Full rig wiring and test drivers live in [`plans/FDO-PERFORMANCE-TEST-HARNESS.md`](plans/FDO-PERFORMANCE-TEST-HARNESS.md).

The [full retest manifest](perf/full-retest-manifest.csv) tracks coverage of the [public Mono Gateway matrix](https://mono-opnsense.sincevic20.com/performance/) plus VyOS-specific tests. The [retest protocol](plans/FULL-BENCH-RETEST-PLAN.md) compares rolling and trixie on dut1 in CPU and hardware modes, and on rows with a native VPP equivalent also in VPP mode (S2); dut2 repeats the namespace-compatible crossover tests to check for board-to-board differences. Manifest entries without validated measurements are not results and do not replace the historical figures below.

**Single-stream method:** retest single-stream TCP cells use CUBIC on the generator. With the generators' default BBR, the PROBE_RTT phase cuts a lone flow by about 19% for about 200 ms every 10 s, which lowers a 30 s mean by about 2% on both the CPU and offload paths. That is a measurement artifact, not a router limit. Multi-stream cells keep BBR.

## How the Tests Were Run

- **Rig:** two Intel X710 10 GbE generators cabled straight into SFP+ ports `eth3` and `eth4` with 10G DACs. No switch sits in the test path, and SSH stays isolated on `eth0`.
- **Router:** LS1046A (`4x Cortex-A72 @ 1.6 GHz`, `8 GiB ECC DDR4`, FMan microcode `210.10.1`, kernel `6.18.65-1-vyos`) with FDO armed on `eth3` and `eth4`.
- **Images & Repeats:** throughput and packet-rate cells ran on `2026.12.02-2255-rolling`, new-connection rate on `2026.12.03-0930`, flow scaling on `2026.12.03-2021`, and extended flow-table ceiling tests on `2026.11.27-0330`. *(Inline IPsec ESP `FMan->SEC->FMan` landed later at `4.14-4.16 Gbit/s`; see [`plans/FDO-IPSEC-OFFLOAD-PLAN.md`](plans/FDO-IPSEC-OFFLOAD-PLAN.md).)* Each cell ran 3 to 5 times, reporting best-of-N to capture the router's true ceiling.
- **Generators:** `iperf3` TCP for goodput, Cisco TRex for UDP packet rates and flow scaling, X710 hardware PTP timestamps for latency, and a paced HTTP client for new connections per second.

**Reading the numbers:** Goodput is TCP payload received by the application in `Gbit/s`. On 10 GbE at MTU `1500`, headers cap IPv4 TCP payload near `9.4 Gbit/s` and IPv6 near `9.3 Gbit/s` (`9.9 Gbit/s` at MTU `9000`). Hitting `9.42 Gbit/s` means full line rate. **Up** and **Down** test one direction; **Both** drives both 10G links at once (`~18.8 Gbit/s` ceiling). During offloaded runs, router CPU load stays at **1 to 3%**.

---

## Routing, NAT, and Port Forwarding

Plain L3 routing, outbound source NAT (`NAT44` / `NAT66`), and inbound destination NAT (`Port forward`) fill 10 GbE in both directions:

```text
Path                     Up     Down   Both
Routed IPv4              9.42   9.42   18.4
Routed IPv6              9.29   9.29   18.1
NAT44                    9.42   9.42   18.3
NAT66                    9.29   9.29   18.1
Port forward IPv4        9.42   9.42   18.3
Port forward IPv6        9.29   9.29   18.1
```

## Does TCP Stream Count Matter?

Software routers need parallel streams to fill 10G because one TCP 5-tuple stays pinned to one CPU core. FMan forwards in silicon, so **a single TCP stream already hits full line rate**:

```text
Path                       Up 1 stream   Up 8 streams   Down 1 stream   Down 8 streams
NAT44                      9.42          9.42           9.42            9.42
NAT66                      9.29          9.29           9.29            9.29
Port forward IPv4          9.42          9.42
Routed IPv4, VLAN to VLAN  9.39          9.39           9.39            9.39
Routed IPv6, VLAN to VLAN  9.26          9.26           9.26            9.26
PPPoE                      9.37          9.36           9.02
Port forward over PPPoE    9.36          9.36           9.02            9.36
Bridge IPv4                9.41          9.41           9.41
Bridge IPv6                9.29          9.28           9.28
```

With 4 streams, PPPoE Up is `9.36` and VLAN-to-VLAN Up is `9.39`. The single dip (`9.02 Gbit/s` on 1-stream PPPoE download) comes from the x86 generator NIC queuing un-hashed PPPoE ACKs onto one host core.

---

## PPPoE and Stacked Fiber-ISP Topologies

Fiber and DSL WANs routinely stack NAT, PPPoE session headers, and an 802.1Q VLAN tag on one uplink. FDO rewrites all three layers in one FMan pass:

```text
Path                                     Up     Down   Both
PPPoE IPv4                               9.36   9.37   18.2
PPPoE IPv6                               9.23   9.23   17.9
Port forward over PPPoE                  9.36   9.36   16.3
NAT + PPPoE + VLAN                       9.34   9.34   16.0
NAT + PPPoE + VLAN, IPv6                 9.21   9.21   15.8
WireGuard + NAT + PPPoE + VLAN           4.66   4.65   4.53
WireGuard + NAT + PPPoE + VLAN, IPv6     4.51   4.62   4.52
```

The WireGuard rows are bounded by 4-core CPU crypto (`~4.7 Gbit/s`), not by PPPoE or VLAN encapsulation.

## 802.1Q VLANs

Covers tagged-to-tagged routing, VLAN ID translation, and VLAN-to-untagged tag push/pop:

```text
Path                              Up     Down   Both
Routed IPv4, VLAN to VLAN         9.39   9.39   18.3
  with VLAN ID translation                      18.3
Routed IPv6, VLAN to VLAN         9.26   9.26   18.0
VLAN to port, IPv4                9.39   9.39   16.2
VLAN to port, IPv6                9.26   9.26   15.8
```

Each direction alone runs at line rate. Asymmetric tagged-vs-untagged full-duplex traffic settles near `16 Gbit/s`.

## Layer-2 Bridging

Known-unicast L2 bridging between physical ports and VLAN subinterface members:

```text
Path                         Up     Down   Both
Bridge IPv4                  9.41   9.41   18.2
Bridge IPv6                  9.28   9.28   18.2
Bridge with VLAN members     9.39   9.39   13.1
```

## Multi-WAN Policy Routing

Dual-uplink failover and load balancing add no penalty once flows settle in FMan:

```text
Path                      Up     Down   Both
Multi-WAN failover        9.39   9.39   16.2
Multi-WAN load balance    9.39   9.39   16.3
```

## Jumbo Frames (`MTU 9000`)

At `9000`-byte MTU, per-packet framing overhead drops and TCP goodput reaches `9.90 Gbit/s` per link:

```text
Path                     Up     Down   Both
Routed IPv4              9.90   9.90   18.7
Routed IPv6              9.88   9.88   18.8
NAT44                    9.90   9.90   18.8
NAT66                    9.88   9.88   18.8
VLAN to VLAN, IPv4       9.90   9.90   18.8
VLAN to VLAN, IPv6       9.87   9.87   18.7
VLAN to port, IPv4       9.90   9.90   14.6
VLAN to port, IPv6       9.88   9.87   14.5
Bridge IPv4              9.90   9.90   18.9
Bridge IPv6              9.88   9.88   18.7
```

---

## WireGuard Fast Path (`WGFP`)

The LS1046A has no hardware block for `ChaCha20-Poly1305`, so the four Cortex-A72 cores run NEON SIMD crypto. FDO's `WGFP` bypasses `sk_buff` allocation around that work and spreads packets across all four cores. Roughly `4.7 Gbit/s` is the four-core crypto ceiling:

```text
Tunnels   Outer transport   Up     Down   Both
1         IPv4              4.70   4.75   4.60
2         IPv4              4.72   4.70   4.55
4         IPv4              4.71   4.07   3.97
1         IPv6              4.61   4.74   4.57
2         IPv6              4.63   4.68   4.55
4         IPv6              4.65   4.67   4.53
```

Single tunnel by inner TCP stream count:

```text
Streams   Up     Down
1         1.32   3.24
4         4.70   4.77
```

Four parallel streams keep every core fed at `4.70` / `4.77 Gbit/s`.

## Hardware QoS Shaper (`QMan CEETM`)

QMan's CEETM block handles hierarchical shaping, priority queues, 8-CQ WBFS fair scheduling, and WRED in silicon:

```text
Shaped throughput             Up     Down   Both
CEETM shaper                  9.42   9.42   17.9
Highest shaped rate (Up)      9.42
```

Latency through a saturated shaper shows active queue management at work. Frame-mode WRED (`random-detect`, recorded on the CSV's `"Latency, fq_codel (ms)"` comparison rows) keeps queues short while tail-drop FIFO lets buffers fill:

```text
Queue discipline under full load        Latency
WRED (random-detect)                    0.43 ms
WRED (random-detect), 2 Gbit/s shape    0.43 ms
Tail-drop FIFO                          1.66 ms
```

---

## Small-Packet Forwarding Rate (TRex UDP, Bidirectional Mpps)

Small frames stress packet parsers hardest. All rates below sum both 10G links in million packets per second (`Mpps`). `"Many flows"` uses `1,024` UDP tuples; `"1 flow"` tests a single tuple:

```text
Frame size       Many flows   1 flow
64 B             6.08         5.02
64 B, IPv6       6.40         5.42
128 B            5.94         4.67
256 B            5.32         4.39
512 B            3.73         3.68
1024 B           2.06         2.09
1518 B           1.61         1.61
IMIX             5.06         4.29
```

`IMIX` mixes seven `64 B`, four `570 B`, and one `1518 B` packets. At `1518 B`, `1.61 Mpps` equals **`19.60 Gbit/s` L2 (`99.3%` of 20G wire speed)**. At `64 B`, `256` flows already reach `6.08 Mpps`, and paced zero-loss forwarding hits `5.81 Mpps`.

### RFC 2544 NDR, PDR, and MRR (`Mpps`)

**NDR** (No-Drop Rate) allows at most `0.001%` loss, **PDR** (Partial-Drop Rate) allows at most `0.5%` loss, and **MRR** (Maximum Receive Rate) measures delivery under an unpaced line-rate flood:

```text
Frame    Flows   NDR    PDR    MRR   (Mpps)
64 B     1       4.13   5.00   5.02
64 B     1024    5.81   6.04   6.08
512 B    1       2.88   3.68   3.64
512 B    1024    2.99   3.73   3.58
1518 B   1       1.43   1.61   1.61
1518 B   1024    1.41   1.60   1.61
```

One-way zero-loss UDP at `1518 B` reaches **`9.85 Gbit/s`**.

## Hardware Forwarding Latency

One-way transit time across the router measured with X710 hardware timestamps:

```text
Condition                                     Latency
Idle                                          3.61 µs
Under load (bulk traffic at 90 % of NDR)      7.19 µs
```

## New TCP Connections per Second (Control-Plane Ramp)

Each transaction runs a full TCP connect, HTTP request, HTTP response, and close over 10 seconds. Because FDO waits for `16` packets before offloading a flow, every short HTTP exchange tests the Linux CPU path directly:

```text
Measure                                              Connections/s
Highest rate with p99 connect time <= 0.73 ms        17,500
Highest rate tested, 0 failed connections            29,989 (30,000 offered)
```

---

## Hardware Flow-Table Scaling

This test starts `N` two-way 64-byte UDP flows at once. `"All in hardware after"` times convergence on the router's clock (best of 3). The loss column runs `3 Mpps` (`90 million` packets over 30 s) once all flows sit in FMan:

```text
Flows      All in hardware after   Loss at 3 Mpps
2,048      1.2 s                   0.0031 %
16,384     2.1 s                   0.0000 %
65,536     8.4 s                   0.0004 %
131,072    17.8 s                  0.0006 %
262,144    38.7 s                  0.2667 %
```

Waiting for `16` packets keeps short DNS lookups out of hardware tables. Shipping builds default `fdo.max_flows` (named `ask.max_flows` in the Dec 2026 run) to `262,144` directions (`131,072` two-way flows). Raising `max_flows` and `nf_conntrack_max` to `1,048,576` produced the `262,144`-flow row, and removing a second admission timer drops `2,048`-flow convergence to `0.2 to 0.3 s`.

### Pushing Past the Default Ceiling (`ZONE_DMA` Limit Test)

Image `2026.11.27-0330` pushed `max_flows` upward until physical memory ran out:

```text
Flows       Offloaded             Loss at 3 Mpps
262,144     262,144 / 262,144     0.0044 %
294,912     294,912 / 294,912     0.0065 %
303,104     303,104 / 303,104     0.0044 %    largest with <= 0.01 % loss
311,296     311,296 / 311,296     0.0131 %
327,680     327,680 / 327,680     0.0141 %
393,216     393,216 / 393,216     0.0616 %
524,288     524,288 / 524,288     0.7016 %
786,432     786,432 / 786,432     4.9273 %    1.57 million hardware records
1,048,576   837,356 / 1,048,576   25.1341 %   admission stops
```

Up to **`303,104` active flows** forward `3 Mpps` with `0.0044%` loss (`<= 0.01%` gate). Up to **`786,432` flows (`1.57 million` records)** still fit 100% in hardware, though hash-bucket chains lengthen past FMan memory-latency budgets. At **`837,356` flows**, the LS1046A's `1.47 GiB` 32-bit `ZONE_DMA` pool fills up; extra flows fall back cleanly to Linux with zero crashes and drain back to zero once traffic stops.

## Traffic Handled Intentionally in Software

ICMP, IP fragments, ALG-assisted sessions (`FTP`, `PPTP`, `SIP`), `NAT46`/`NAT64`, and local router sockets stay on the Cortex-A72 cores by design. Software-routed fragmented UDP (`2,000 B` datagrams split for `MTU 1500`) runs at **`0.95 Gbit/s`**.
