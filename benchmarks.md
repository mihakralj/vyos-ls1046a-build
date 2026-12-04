# VyOS LS1046A (ASK2) Benchmarks

These are the measured results for **VyOS on the NXP LS1046A Mono Gateway DK** with **ASK2**, the hardware offload dataplane. ASK2 hands established connections to the Frame Manager (FMan) and Queue Manager (QMan) in the LS1046A, so packets are forwarded by dedicated silicon instead of the four Cortex-A72 cores. The CPU still sees the first packets of every connection, keeps the firewall and conntrack state, and decides what gets offloaded.

The raw numbers live in [`benchmarks/mono-gateway-performance.csv`](benchmarks/mono-gateway-performance.csv) (column `VyOS HW offload (ASK2)`); this page explains them.

## How the tests were run

- **Rig:** two Intel X710 10 GbE traffic generators, cabled directly to the router's SFP+ ports `eth3` and `eth4` with 10G DACs. No switch sits in the data path, and management SSH stays on `eth0`.
- **Router:** LS1046A, 4× Cortex-A72 at 1.6 GHz, 8 GiB DDR4, FMan microcode `210.10.1`, kernel `6.18.65-1-vyos`, ASK2 enabled on `eth3` and `eth4` with a hardware flowtable.
- **Images:** most results come from `2026.12.02-2255-rolling`; new connections from `2026.12.03-0930`; flow scaling from `2026.12.03-2021`; the very large flow-table limits from `2026.11.27-0330`.
- **Repeats:** every cell was run several times (3 to 5) and the table shows the best run, so each number is what the router can actually do, not a lucky average.
- **Tools:** `iperf3` TCP for throughput, TRex for packet rates and flow scaling, X710 hardware timestamps for latency, and a paced TCP connect/request/close client for new connections.

**Reading the numbers.** Throughput is TCP goodput in Gbit/s, the payload the application receives. A 10G link at MTU 1500 tops out around 9.4 Gbit/s of IPv4 TCP payload and 9.3 for IPv6 (bigger headers), and around 9.9 at MTU 9000. So 9.42 means "full line rate". **Up** is one direction, **Down** the other, and **Both** runs the two at once, so its ceiling is about 18.8 Gbit/s. During offloaded tests the router's CPU stays at roughly 1 to 3 % busy.

## Routing, NAT and port forwarding

Plain routing between two ports, address translation (NAT44 for IPv4, NAT66 for IPv6) and port forwarding (DNAT to an inside host). Everything runs at line rate in both directions.

```text
Path                     Up     Down   Both
Routed IPv4              9.42   9.42   18.4
Routed IPv6              9.29   9.29   18.1
NAT44                    9.42   9.42   18.3
NAT66                    9.29   9.29   18.1
Port forward IPv4        9.42   9.42   18.3
Port forward IPv6        9.29   9.29   18.1
```

## Does the number of TCP streams matter?

Software routers often need many parallel streams to fill a link because one stream stays on one CPU core. With ASK2 the hardware does the forwarding, so a single TCP stream already reaches line rate.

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

With 4 streams, PPPoE Up is 9.36 and VLAN to VLAN Up is 9.39. The one dip is a single download stream over PPPoE, at 9.02.

## PPPoE and typical ISP setups

PPPoE is how many fibre and DSL ISPs deliver internet. The combined rows stack what a real home or office WAN uses: NAT, PPPoE and an 802.1Q VLAN tag on the same port, in one hardware pass.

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

The WireGuard rows are limited by encryption on the CPU (see WireGuard below), not by the PPPoE and VLAN handling.

## VLANs

802.1Q VLANs between tagged subinterfaces, VLAN ID translation (traffic enters on one VLAN ID and leaves on another), and "VLAN to port", where the tag is added or removed on the way through.

```text
Path                              Up     Down   Both
Routed IPv4, VLAN to VLAN         9.39   9.39   18.3
  with VLAN ID translation                      18.3
Routed IPv6, VLAN to VLAN         9.26   9.26   18.0
VLAN to port, IPv4                9.39   9.39   16.2
VLAN to port, IPv6                9.26   9.26   15.8
```

Each direction alone runs at line rate. When tagged and untagged traffic flow both ways at once, the combined rate is lower (about 16 Gbit/s).

## Bridging

Layer-2 bridging between ports, including a bridge whose members are VLAN subinterfaces.

```text
Path                         Up     Down   Both
Bridge IPv4                  9.41   9.41   18.2
Bridge IPv6                  9.28   9.28   18.2
Bridge with VLAN members     9.39   9.39   13.1
```

## Multi-WAN

Two uplinks configured as failover or as load balancing. The extra policy routing does not slow the offloaded traffic.

```text
Path                      Up     Down   Both
Multi-WAN failover        9.39   9.39   16.2
Multi-WAN load balance    9.39   9.39   16.3
```

## Jumbo frames (MTU 9000)

With 9000-byte frames the per-packet overhead shrinks, so goodput gets closer to the raw 10 Gbit/s.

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

## WireGuard

The LS1046A has no hardware engine for WireGuard's ChaCha20-Poly1305 encryption, so the four CPU cores do the crypto. ASK2's WireGuard fast path (WGFP) moves the packets in and out of the tunnel around that work and spreads it across the cores. About 4.7 Gbit/s is the encryption ceiling of the four cores.

```text
Tunnels   Outer transport   Up     Down   Both
1         IPv4              4.70   4.75   4.60
2         IPv4              4.72   4.70   4.55
4         IPv4              4.71   4.07   3.97
1         IPv6              4.61   4.74   4.57
2         IPv6              4.63   4.68   4.55
4         IPv6              4.65   4.67   4.53
```

One tunnel, by number of TCP streams:

```text
Streams   Up     Down
1         1.32   3.24
4         4.70   4.77
```

A single stream inside one tunnel is held to fewer cores, so it is slower; with 4 or more streams the tunnel uses the whole CPU.

## QoS shaper (hardware CEETM)

ASK2 runs traffic shaping in QMan's CEETM block (hierarchical shaping, priorities, WBFS fair scheduling and WRED), so a shaped link keeps line rate without loading the CPU.

```text
Shaped throughput             Up     Down   Both
CEETM shaper                  9.42   9.42   17.9
Highest shaped rate (Up)      9.42
```

Latency through a fully loaded shaper shows how well the queue management works. With WRED (`random-detect`) the queue stays short; a plain tail-drop FIFO lets it fill up.

```text
Queue discipline under full load        Latency
WRED (random-detect)                    0.43 ms
WRED (random-detect), 2 Gbit/s shape    0.43 ms
Tail-drop FIFO                          1.66 ms
```

## Packet rate (TRex, UDP)

Packet rate is the hardest test for any router: small packets mean many more packets per second for the same bandwidth. All rates are in million packets per second (Mpps), both directions added together. "Many flows" uses 1,024 different connections so the hardware can spread them across its queues; "1 flow" is a single connection.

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

IMIX is a realistic packet-size mix (seven 64 B, four 570 B, one 1518 B). At 1518 B the 1.61 Mpps is about 19.6 Gbit/s, roughly 99 % of the two 10G links' wire speed. At 64 B, 256 flows already reach the full 6.08 Mpps, and the highest 64 B rate with zero loss when the generator is paced is 5.81 Mpps.

### Loss-free and maximum rates (RFC 2544 style)

- **NDR** (no-drop rate): the highest rate with at most 0.001 % loss.
- **PDR** (partial-drop rate): the highest rate with at most 0.5 % loss.
- **MRR** (maximum receive rate): what gets through when the generator sends at full line rate.

```text
Frame    Flows   NDR    PDR    MRR   (Mpps)
64 B     1       4.13   5.00   5.02
64 B     1024    5.81   6.04   6.08
512 B    1       2.88   3.68   3.64
512 B    1024    2.99   3.73   3.58
1518 B   1       1.43   1.61   1.61
1518 B   1024    1.41   1.60   1.61
```

At 512 B the MRR is slightly below the PDR: pushed past its limit, the router delivers a little less than it does just below it.

One-way UDP with no loss reaches **9.85 Gbit/s** (1518 B frames).

## Latency

The time a packet spends crossing the router, measured with X710 hardware timestamps.

```text
Condition                                     Latency
Idle                                          3.61 µs
Under load (bulk traffic at 90 % of NDR)      7.19 µs
```

## New connections per second

Each connection is a full TCP connect, an HTTP request, a response and a close, paced at a fixed rate for 10 seconds. New connections are handled by the CPU (ASK2 only takes over a connection once it has carried 16 packets), so this tests the software side that works alongside the hardware.

```text
Measure                                              Connections/s
Highest rate with p99 connect time <= 0.73 ms        17,500
Highest rate tested, 0 failed connections            29,989 (30,000 offered)
```

## Flow scaling

How fast the router takes many simultaneous connections into hardware, and whether it still forwards cleanly with them all active. Each step starts `N` two-way UDP flows with 64 B packets. "All in hardware after" is timed on the router's own clock, from the first packet to the moment every flow is offloaded (best of 3). The loss column is a 30-second trial at 3 Mpps (90 million packets) once all flows are in hardware.

```text
Flows      All in hardware after   Loss at 3 Mpps
2,048      1.2 s                   0.0031 %
16,384     2.1 s                   0.0000 %
65,536     8.4 s                   0.0004 %
131,072    17.8 s                  0.0006 %
262,144    38.7 s                  0.2667 %
```

A new flow goes to hardware once it has carried 16 packets, so short-lived connections (DNS lookups, probes) never use up hardware table space. The tiny loss figures are mostly the two generators starting and stopping a millisecond or two apart, not drops in the router. The shipping default table holds 131,072 two-way flows (`ask.max_flows` 262,144 directions); the 262,144-flow step was run with `ask.max_flows` and `nf_conntrack_max` raised to 1,048,576.

The next image turns off a second admission delay while the 16-packet rule is active, which brings the 2,048-flow step to about 0.2 to 0.3 s in tests.

### How far the flow table goes

The hardware table can go well beyond the shipping default when `ask.max_flows` is raised. This ladder (image `2026.11.27-0330`) kept pushing until something broke.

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

- **Up to 303,104 flows** forward with no meaningful loss. That is the router's maximum concurrent-state figure.
- **Up to 786,432 flows** every flow is still in hardware and none spill to the CPU, but loss rises because each of the 32,768 hash buckets per port has to hold a longer chain.
- **At 1,048,576 flows** the kernel runs out of 32-bit DMA memory (the LS1046A's `ZONE_DMA`, 1.47 GiB) for new hardware records after 837,356 flows. The rest fall back cleanly to software: no crash, no hang, and the table drains back to zero once the traffic stops.

## Traffic the hardware does not carry

Some traffic always goes through the CPU: ICMP, IP fragments, connections that need a protocol helper (FTP, SIP and similar), NAT46/NAT64, and anything sent to the router itself. For example, routed fragmented UDP (2,000-byte datagrams split to fit MTU 1500) runs at **0.95 Gbit/s**.
