# W3-3 (`G11` / `#24`): 6in4 (`sit`) & 4in6 (`ip6_tnl`) Tunnel Offload Specification

**Status: encap-only offload implemented behind the default-off `tunnel_offload` switch: `fdo.ko` classifies and approves 6in4/4in6 encap flows delivered as `FLOW_ACTION_TUNNEL_ENCAP` (D1), and fixup `F-358` emits the `0x44` record. Decap stays in software (D2). Both channels carry the D1 delivery patch (`kernel/common/patches/fixes/186-nf-flow-offload-tunnel-path.patch`). No soft-parser code, no MURAM write. Silicon behaviour is unproven (board proof B1-B6).**

## 1. Owned Soft-Parser Arena (`T-M6-SP1` / `T-M6-SP2`)

- **Total budget:** `1984` bytes in FMan parser code RAM (`FMPR_RPIMAC` `0x01AC7844`).
- **Load invariant (`F-266`):** Never write parser code RAM while `PEN=1`; always execute `PEN 1→0` → wait `PSTAT=0` → load → `PEN 0→1`, and write `$nia` (RA bytes 93–95) on punt/redirect.
- **Non-overlapping arena reservations:**
  1. `0x40..0xc7` (`136` bytes): existing `F-266`/`F-334` shared control-punt image (TCP SYN/FIN/RST + IPv4 options + IPv6 Hop-by-Hop).
  2. `0x100..0x27f`: per-port `F-332` RSS punt bytecode (`10` words/port).
  3. Contiguous tunnel soft-parser slots (`>= 0x280`, strictly `< 1984`):
     - `6in4` (`sit`): IPv4 `proto == 0x29` hook advancing parse offset into inner IPv6 header.
     - `4in6` (`ip6_tnl`): IPv6 `nexthdr == 0x04` hook advancing parse offset into inner IPv4 header.

## 2. Encap / Decap & Fail-Closed Limits

- **Encap (`INSERT_L3_HDR` `0x44`):** pre-built outer IPv4 (20 B) or IPv6 (40 B) header template. Microcode 210.10.1 does **not** dynamically copy outer DF from inner packets; flows requiring dynamic outer DF, IPv4 options, IPv6 extension headers, or nested tunnels (`tunnel-in-tunnel`) MUST fall back to software (`unsupported_feature`).
- **Decap (`REMOVE_FIRST_IP_HDR` `0x19`):** strips outer IP header, followed by inner TTL/hop-limit decrement (`0x21`/`0x29`) and `INSERT_L2_HDR` (`0x41`).
- **Revocation:** tunnel endpoint route/neighbour change or `sit`/`ip6tnl` netdev down flushes all records referencing that tunnel netdev.

## 3. Default-Off Classifier in `fdo.ko`

- **Switch:** module parameter `tunnel_offload` (bool, default `0`, `0644`). With it off, `fdo_flow_offload_replace()` never calls into `fdo_tunnel.c`, so behaviour is unchanged.
- **Gate:** with the switch on, `fdo_tnl_replace_gate()` runs after `fdo_parse_action()` and after the conntrack-zone hold. A flow whose `META` ingress is a `sit` netdev (`ARPHRD_SIT`, kind `sit`) or an `ip6tnl` netdev (`ARPHRD_TUNNEL6`, kind `ip6tnl`, proto `0` or `IPPROTO_IPIP`), whose egress is one, or that carries a `FLOW_ACTION_TUNNEL_ENCAP` entry, gets exactly one verdict, counted in the read-only `tunnel_stats` parameter. The gate returns `1` only for an approved encap (`ok`), `0` for a non-tunnel flow, and `-EOPNOTSUPP` (`unsupported_action` fallback) otherwise. Verdicts beyond the template rules: `decap_software` (D2), `no_path` (tunnel netdev handed over without the D1 encap entry: the kernel hook refused the header or the underlay, or the outer next hop is not resolved yet), `transit` (outer protocol 41/4 flow of a tunnel the router only forwards), `path_mismatch` (encap entry disagrees with the tunnel netdev, or the redirect is not a plain Ethernet FMan port, or the route to the remote endpoint leaves elsewhere or the cached neighbour differs from the rule's MAC), `combo` (NAT, VLAN edit, IPsec or PPPoE on the same flow), `mtu` (A.5) and `no_emitter` (the kernel's `fman_pcd` lacks `F-358`).
- **D1 driver contract:** the encap rule must carry exactly one `FLOW_ACTION_TUNNEL_ENCAP` whose `ip_tunnel_info` is a TX key with no tunnel id, ports, options, nexthop object or FOU/GUE encapsulation (`fdo_tnl_info_params()`), a `REDIRECT` to the lower Ethernet port and Ethernet mangles that write both underlay MACs completely (`fdo_tnl_eth_mangle()`/`fdo_tnl_eth_ok()`, decoded in the raw-memory layout of `flow_offload_eth_src/dst()`). The tuple cookie's NEIGH `ifidx` names the tunnel netdev, whose parameters must match the encap key (`fdo_tnl_params_match()`; ECN bits ignored).
- **Underlay next hop:** an approved flow skips the inner next-hop lookup and resolves the outer next hop through the normal neighbour path (as an outbound IPsec flow does), so `follows_neigh` republishes on a MAC change. REPLACE falls back with `-EAGAIN` when the resolved port or MACs differ from the rule's REDIRECT and mangles.
- **MTU rule (`fdo_tnl_mtu_ok()`):** the largest IP packet the ingress MAC admits must not exceed the tunnel MTU, and with the outer header it must fit the underlay MTU, for both families. That size is `max(port MTU, 1500) + 8` (`fdo_tnl_rx_max_ip()`, after `dpaa_apply_max_frame()` in patch `0177`), because a frame above the port MTU still reaches the record and `0x44` does not check it (B4). A 1500 B LAN therefore needs a tunnel MTU of at least 1508 and an underlay MTU of at least 1528 (6in4) or 1548 (4in6); over a 1500 B underlay every flow stays in software. The `F-262` block re-checks it against the egress MTU.
- **Revocation:** `tnl_ifindex` joins the device-change hit set (`NETDEV_DOWN`, `NETDEV_UNREGISTER`, `NETDEV_CHANGE` and `NETDEV_CHANGEMTU` on a `sit`/`ip6tnl` netdev queue it; lower-port changes use the existing paths), the remote endpoint joins the FIB-change match, and underlay neighbour changes follow the existing `nh_ifindex`/`nh_ip` path.
- **Static-template rules (`fdo_tnl_check()`):** refuse a wildcard endpoint (including ISATAP), FOU/GUE or `collect_md` encapsulation, a non-Ethernet underlay or tunnel-to-tunnel flow, an inherited TTL/hop limit (`0`), an inherited TOS/traffic class, dynamic DF (`sit` with DF and MTU below `1280`), an inherited flow label, the `ip6tnl` encapsulation-limit option (any tunnel without `IP6_TNL_F_IGN_ENCAP_LIMIT`; VyOS defaults `encaplimit` to `4`, so `encaplimit none` is required), and decap DSCP copy (`RCV_DSCP_COPY`). The inner family must match the mode: IPv6 for 6in4, IPv4 for 4in6.
- **W2-6 holds:** the tunnel netdev and its underlay must pass `fdo_flow_ingress_eligible_rcu()` (no VRF, macvlan, `rx_handler` or foreign namespace). Decap requires no `XFRM_POLICY_IN` policy and no default block in the inbound direction. Encap applies the same rule to `XFRM_POLICY_OUT`, so traffic that IPsec protects outside the tunnel cannot leave in cleartext. The non-default conntrack zone hold runs before the gate.
- **Template (`fdo_tnl_build_outer()`):** a 20 B IPv4 or 40 B IPv6 outer header, matching the vendor `tnl_build_header()`. IPv4 total length, identification and checksum, and IPv6 payload length, are `0` so the microcode can fill them per packet. ECN is Not-ECT, and DF is never set (D5). An inherited TOS stays refused until B3 shows what inherit TC copies.
- **ECN deviation:** Linux copies inner ECT into the outer header per packet. A fixed template cannot, so an offloaded flow runs in RFC 6040 compatibility mode (outer Not-ECT, D3).
- **Emitter (`F-358`):** `struct fman_pcd_fe_flow_action` gains `tnl_type` (1 = 4o6, 2 = 6o4), `tnl_hdr_len` and `tnl_hdr[40]`, advertised by `FMAN_PCD_FE_TNL_INSERT`. `fe_flow_add` emits `0x44` (`calc_cksum` for 6o4, identification start 1, statistics pointer 0) after NAT and before `0x41`, switches the `0x41` EtherType to the outer family and sets the enqueue `hdr_xpnd_sz` to the header length. It requires an L2 rewrite and refuses with `-EOPNOTSUPP` an egress MTU, policer, DSCP map, VLAN push, PPPoE, bridge, OH fragmentation, NAT-T or fragment-disable on the same record, and with `-E2BIG` a record over the 256 B budget. A record with `tnl_type` 0 is byte-identical to before.
- **Kernel side of D1 (`fixes/186`):** `sit` and `ip6_tnl` report a `DEV_PATH_TUNNEL` hop from `ndo_fill_forward_path` only to a caller that sets `ctx->tunnel`; for any other caller the path ends at the tunnel netdev, so the software flow is unchanged. `nf_flow_offload_rule_alloc()` asks for the hop for every rule it builds and keeps nothing in the flow. The hook refuses a header that differs per packet, a `fwmark`, FOU/GUE, an IPsec-protected or IPv6-gateway outer route, and the builder refuses any underlay that is not a plain Ethernet port. The rule then keeps its previous form and the flow stays in software.
- **Checks:** `tests/flowtable-tunnel-e2e/run.sh` (qemu guest, both kernels: software flow, `TUNNEL_ENCAP` key, underlay port and MACs, next-hop change, refusals, reference and leak checks), KUnit `fdo_tunnel_suite` (`tests/fdo_test_tunnel.c`: templates, refusals, mangle decode, `ip_tunnel_info` lowering, MTU table), host `tests/test_w3_3_tunnels.py` (which locks the C golden templates and MTU table to the host model) and `tests/test_f358_tunnel_insert.py` (applies `F-358` to the assembled `fman_pcd`).

## Addendum: resolved design

This addendum answers the four open items of the held prototype (commit `7809a0c0`, section 4 of its copy of this spec): flowtable delivery, the `0x44`/`0x19` record emitter, soft-parser ownership, and ECN/MTU/revocation. Nothing here is silicon-proven yet. The board proof each answer still needs is listed at the end, and every MURAM or parser-RAM write is an open decision.

### A.1 Delivery of the tunnel to the flow-offload path

What the kernels deliver without `fixes/186`:

- 6.18 (`rolling`): neither `sit` nor `ip6_tnl` implements `ndo_fill_forward_path`. `nft_dev_fill_forward_path()` sends a non-Ethernet `dst->dev` to `out:` with a zero MAC (`net/netfilter/nf_flow_table_path.c:56-59`), and in 6.18 a failed walk is ignored (`nft_dev_forward_path()`, lines 194-206). So a flow routed into a tunnel is still added, with `xmit_type` NEIGH and the tunnel netdev as egress. The `FLOW_CLS_REPLACE` reaches `fdo.ko` with the tunnel netdev in the redirect action and, for the decap direction, as the `FLOW_DISSECTOR_KEY_META` ingress. That differs from what the prototype's section 4 item 3 says.
- 7.4 (`trixie`): `ip6_tnl_fill_forward_path()` handles only IPv6 inside IPv6 and returns `-EOPNOTSUPP` for an IPv4 inner (`net/ipv6/ip6_tunnel.c:1839-1862`). In 7.4 a failed walk aborts `nft_flow_route()` with `-ENOENT` (`nf_flow_table_path.c:225-239`, `:313-327`), so a 4in6 flow is not added at all, even to the software flowtable. A `sit` flow walks to a single `DEV_PATH_ETHERNET` entry for the `sit` device (`net/core/dev.c` `dev_fill_forward_path()`), and `tun_num` stays 0. `nf_flow_offload_unsupported()` refuses only `tun_num != 0` (`nf_flow_table_offload.c:1190-1196`), which is why the hardware refusal the prototype describes never triggers for 6in4 or 4in6.
- `fdo.ko` binds through `flow_indr_dev` for every netdev, then decides inside REPLACE. A device with no BMI port returns `-ENODEV`, and the flow stays software-only (`kernel/fdo/oot-modules/fdo/fdo_flow_offload.c:8686-8760`). That is the correct fail-closed default, and tunnel offload must remain an explicit opt-in on top of it.

The kernel must therefore describe the tunnel to the driver. Two shapes are possible:

1. **Kernel path hop (recommended).** A local kernel patch gives `sit` and `ip6_tnl` (ipip6) an `ndo_fill_forward_path` that pushes a `DEV_PATH_TUNNEL` hop. The hop records the outer family, protocol (41 or 4), TTL, TOS, flags (inherit TOS, DF, encap limit, DSCP copy, flow-label hash), the source and destination addresses, the next hop, the lower ifindex and the next-hop MAC. The walk then continues on the underlay device, and an unresolved underlay neighbour returns `-EAGAIN` so the flow is retried rather than offloaded with a zero MAC.
   - The vendor carries exactly this as `struct nf_flow_tunnel` (`we-are-mono/ASK:patches/kernel/6.18/143-ask-flowtable-tunnel-path.patch`, lines 77-120 and 195-236).
   - That patch rides on the vendor's `FLOW_CLS_HAS_NF_CONTEXT` ABI (`nf_dst`, `nf_session`), and our tree does not carry it: neither `include/net/flow_offload.h` in the assembled tree nor `fdo.ko` uses those fields. Port only the data model, `DEV_PATH_TUNNEL` and the tunnel record kept in `flow_offload_tuple` and `nf_flow_route`.
   - Hand the record to the driver through the hardware rule, not through the software tuple. `nf_flow_rule_route_ipv4/ipv6` appends a `FLOW_ACTION_TUNNEL_ENCAP` or `FLOW_ACTION_TUNNEL_DECAP` entry (already defined; `nf_flow_table_offload.c:664-731` uses them today for lwtunnel). The entry carries an `ip_tunnel_info` built from the record. In the encap direction the rule also points `REDIRECT` and the Ethernet mangles at the lower device and the underlay next hop. In the decap direction `META.ingress_ifindex` is the lower device.
   - As implemented, the record is resolved again for every hardware rule and is not kept in `flow_offload_tuple` or `nf_flow_route`. A record stored with the flow would keep the old next-hop MAC after an underlay change, REPLACE would refuse it with `-EAGAIN` on every refresh, and the flow could not re-offload (B5). `FLOW_ACTION_TUNNEL_DECAP` is not emitted while decap stays in software (D2).
   - The software tuple keeps the tunnel netdev as its NEIGH egress, so the software fast path still encapsulates through `sit` or `ip6_tnl`. On 7.4 the same patch also makes `ip6_tnl` accept an IPv4 inner, which removes the `-ENOENT` above.
2. **Driver-side resolve.** `fdo.ko` maps the tunnel netdev to the underlay itself: it reads the parms, does a FIB lookup on the remote endpoint, and looks up the neighbour. No kernel patch is needed. The cost is that the driver's lookup can disagree with the kernel's own transmit path, for example on policy routing, VRF or `fwmark`, and nothing then tells the driver it was wrong. The vendor rejected this approach for that reason (patch 143 commit message, lines 8-60).

The key format needs no new scheme. Production uses one match-all scheme with the 46-byte dual-lane generic key: a family byte (L3 byte 0 masked `0xF0`), the validated IPv4 src/dst lane (`0x0b`), the validated IPv6 src/dst lanes (`0x1b`), the protocol byte, and the L4 ports (qdrant 2026-08-21 and 2026-09-06; `F-224`/`F-243`). The hard parser follows protocol 41 into the IPv6 HXS and protocol 4 into the IPv4 HXS when the outer header is the first IP header (RM §5.9.4.7.7, Tables 5-344/5-346). So for a 6in4 frame:

- The family byte is `0x40` and the IPv4 lane holds the outer addresses.
- The IPv6 lanes hold the inner addresses.
- The protocol byte and the ports come from the inner L4 header.

4in6 is the mirror image, with family `0x60`, the IPv6 lanes outer and the IPv4 lane inner. That is the vendor tunnel key (outer protocol and addresses plus the inner tuple; `cdx/cdx_pcd.c:206-226`, `cdx/cdx_ehash.c:1437-1460`), produced by the existing extract commands. A plain IPv4 or IPv6 record always has the other family's lane zero, so a tunnel record cannot alias a native one. The decap record goes in the per-port table of the underlay ingress port.

Two consequences follow:

- Whether the protocol byte (`0x72`, `IP_PID_NO_V`) and the validated lanes select the first or the last header of a family is not proven for a two-header frame. That is board proof B1.
- A transit IPv4 protocol-41 flow (a tunnel that only passes through the router) is already keyed by its inner tuple in hardware, so an IPv4 record built with protocol 41 and zero ports never hits. That is harmless: the record misses, the frame goes to the host, and nothing is misdelivered. The driver should still refuse to offload transit protocol 41/4 flows rather than install a dead record.

```mermaid
sequenceDiagram
    participant CT as nft flowtable
    participant TN as sit / ip6_tnl ndo_fill_forward_path
    participant RT as nf_flow_rule_route
    participant FDO as fdo.ko REPLACE
    participant HW as fman_pcd ehash
    CT->>TN: walk from the tunnel netdev
    TN-->>CT: DEV_PATH_TUNNEL record, continue on the underlay (-EAGAIN if no neighbour)
    CT->>RT: software tuple keeps the tunnel netdev as NEIGH egress
    RT->>FDO: META ingress, TUNNEL_ENCAP/DECAP(ip_tunnel_info), REDIRECT lower dev, eth mangles
    FDO->>FDO: gate on tunnel_offload, refuse list (A.4), MTU rule (A.5)
    FDO->>HW: 46 B dual-lane key, opcode chain (A.2), per-port table of the underlay port
```

### A.2 Header emitter for `0x44` and `0x19`

`0x44` (`INSERT_L3_HDR`) and `0x19` (`REMOVE_FIRST_IP_HDR`) are FE-VM ehash data opcodes. They sit in the per-flow record's opcode bytes, like `0x05` and `0x41`, and they are not HMCD controller commands (qdrant 2026-08-29; SDK `fm_ehash.h:158` and `:171`). Their parameters live inline in the DDR record's parameter area. No separate MURAM template exists.

`0x44` parameter (`en_ehash_insert_l3_hdr`, SDK `fm_ehash.h:452-473`), big-endian:

| Word | Bits | Field |
| --- | --- | --- |
| 0 | 28 | `calc_cksum`: compute the outer IPv4 header checksum |
| 0 | 27 | inherit TC: copy the inner TOS/traffic class into the outer header |
| 0 | 26 | DF (ignored by 210.10.1, see A.5) |
| 0 | 25..24 | type: 0 custom, 1 = 4o6, 2 = 6o4 |
| 0 | 23..16 | header length (20 or 40) |
| 0 | 15..0 | IPv4 identification start value (vendor uses 1) |
| 1 | 31..24 | route-destination offset |
| 1 | 23..0 | statistics pointer, a MURAM offset; 0 = none |
| 2.. | | outer header bytes, padded to 4 B |

`0x19` parameter: one word. Bits 31..24 hold flags (bit 24 copies the outer DSCP to the inner header), and bits 23..0 hold the statistics MURAM offset, where 0 means none.

The microcode updates the length fields and the IC `0xd4` delta on insert (qdrant 2026-09-09). The vendor encoders are `create_tunnel_insert_hm`/`create_tunnel_remove_hm` (`cdx/cdx_ehash.c:2862-2944`), and the template layout matches the prototype's `fdo_tnl_build_outer()`: length, ID and checksum zero, ECN Not-ECT.

The vendor chain order is fixed (`cdx/cdx_ehash.c:1160-1215`), and the enqueue FE's header-expansion size is the tunnel header length (`:3193`):

```mermaid
flowchart LR
    subgraph Decap["Decap record (underlay port table)"]
        D1[strip Eth/VLAN/PPPoE] --> D2["0x19 REMOVE_FIRST_IP_HDR"] --> D3["0x21 / 0x29 inner TTL or hop limit"] --> D4["0x41 INSERT_L2_HDR"] --> D5[ENQ]
    end
    subgraph Encap["Encap record (LAN port table)"]
        E1[strip Eth/VLAN] --> E2["0x21 / 0x29 or NAT"] --> E3["0x44 INSERT_L3_HDR"] --> E4["0x41 INSERT_L2_HDR (underlay MAC)"] --> E5["ENQ, hdr_xpnd = 20 or 40"]
    end
```

Record budget: records are 320 B with the key at offset 8. The opcodes sit at `8 + ALIGN(key, 4)` and the parameters 16 bytes after that. The 6-bit ×4 `PARAM_OFFSET` caps the parameter area at 252 B, and the build budget is 256 B (`fman_pcd.c:2430-2433`, `:3241`, `:3318-3324`). The FE record key for the dual-lane scheme is `FDO_FE_KEY_SIZE_DUAL` = 50 B, so the parameters start at offset 76, and a 4in6 `0x44` parameter is 48 B (8 + 40). That fits next to `0x05`, `0x21`/`0x29` and the `0x41` L2 header. The emitter must extend the existing `BUILD_BUG_ON`/runtime budget check, not bypass it.

The statistics pointer stays 0. That makes the emitter DDR-only: no MURAM is allocated or written for tunnel records. Per-flow counters keep coming from the record's existing stats flag.

### A.3 Soft-parser ownership

No soft-parser code is needed to parse or key 6in4/4in6. The hard parser already walks into the inner header (A.1), and RM §5.9.4.7.7 supports exactly two IP layers, which matches this feature's no-nesting rule.

The vendor soft parser (`we-are-mono/ASK:config/pcd/cdx_sp.xml:79-150`) adds only policy checks on a tunnel frame. It punts TTL 0/1 and IPv4 options, and on `nextp == 0x29` it punts an outer-CE frame on receive ports before exiting to the IPv6 HXS. The IPv6 schema handles 4in6, with an encap-limit destination option, the same way. Those punts are what A.4 needs for RFC 6040 decap.

If tunnel SP code is added, `fman_pcd` owns it alongside the existing images. The rules are:

- It goes in a contiguous slot at or above `0x280` (`0x40..0xc7` is `F-266`/`F-334` and `0x100..0x27f` is `F-332`). The total stays below 1984 B, and the section 1 validator enforces both.
- It is loaded with the `F-266` sequence: PEN 1→0, wait for `PSTAT` idle, load, PEN 0→1.
- It punts by writing `$nia` (RA bytes 93–95), not only `$hpnia` (qdrant 2026-10-20). The vendor's "unconfirmed exit" punt depends on LCV confirmation, which the single match-all scheme does not use (`F-226`), so it cannot be copied as is.

The PEN toggle stops the parser for every port. A live parser stop has wedged RX (qdrant 2026-08-20), and the `F-266` hook has not yet been seen firing on silicon. Tunnel SP code therefore waits for `F-266` proof and is an approval item (D2).

### A.4 ECN

- **Encap.** With inherit TC clear, the outer header carries the template's fixed DSCP and Not-ECT. That is RFC 6040 compatibility mode, which is legal, but it differs from Linux: `ip_tunnel` copies the inner ECN in normal mode, so ECN marks on the underlay are lost. With inherit TC set, the outer TOS/TC is the inner byte, DSCP and ECN together. That equals Linux for a `tos inherit` tunnel, so inherit TC becomes the supported mode for such tunnels instead of a refusal. What bit 27 copies is board proof B3. A fixed-TOS tunnel stays offloadable in compatibility mode only behind the default-off `tunnel_offload` switch (D3).
- **Decap.** `0x19` can copy DSCP but has no ECN logic. RFC 6040 §4.2 requires an outer CE to set CE on an ECT inner and to drop a Not-ECT inner, and a blind strip does neither. Until an SP CE punt exists (A.3), decap records are not installed: 6in4/4in6 offload is encap-only, and decap stays in software. This is decision D2.

### A.5 MTU and PMTU

210.10.1 fills the IPv4 fragment field itself and ignores the template DF, so the outer IPv4 header never carries DF (`cdx/cdx_flowtable_hw.c:450-474`). Outer DF therefore cannot be honoured, and the oversize decision must be made before the frame grows. The rules per direction:

- **6in4 encap (outer IPv4).** Make the ENQ MTU the underlay MTU and enable host-pass on oversize (`BPID_ENABLE` clear, DF-honor `OpMask`), so an oversize frame reaches the host, which sends the ICMPv6 Packet Too Big. For IPv4 this host-pass is measured (qdrant 2026-10-09, `F-262`). Whether it fires on the post-insert outer IPv4 header is board proof B4. If it does not, refuse.
- **4in6 encap (outer IPv6).** The IPv6 fragmenter has no host-pass and drops silently (`F-262`). Offload only when the largest packet the ingress MAC admits plus 40 is at most the underlay MTU, so no inner frame can exceed it. Otherwise refuse with `unsupported_feature`.
- **Decap.** The frame shrinks. The existing routed-flow egress rules apply to the inner header: IPv4 DF-honor host-pass, and IPv6 flows that need an egress MTU stay refused (`F-262`).

The tunnel netdev MTU, the underlay MTU and the ingress MTU are captured at REPLACE. `NETDEV_CHANGEMTU` on any of them revokes the flow (A.6).

### A.6 Revocation

A tunnel record depends on the tunnel netdev, the lower device, the underlay route and the underlay neighbour. Each of these events flushes every record whose captured tunnel or lower ifindex matches, through the existing retirement path:

- `NETDEV_DOWN`, `NETDEV_UNREGISTER`, `NETDEV_CHANGE` (parameter changes through `ip_tunnel_update()` raise `netdev_state_change()`) or `NETDEV_CHANGEMTU` on the tunnel or lower device;
- a FIB event for the remote endpoint (`fdo_fib_event()`, `fdo_flow_offload.c:5271`);
- `NETEVENT_NEIGH_UPDATE` for the underlay next hop (`fdo_neigh.c`).

The flowtable re-offers the flow on its next refresh, and the kernel path hop (A.1) then sees the new underlay, or returns `-EAGAIN` while the neighbour is unresolved. With shape 2 the driver must also re-run its own lookup on every such event. That is a further reason to prefer shape 1.

The prototype refusal list stays: wildcard/ISATAP/6rd, FOU/`collect_md`, nesting, inherited flow label, encap limit, dynamic DF, multicast, and TTL 0 (inherit). The vendor's `ft_tunnel_hop()` refuses the same set (`cdx/ask_flowtable_core.c:1583-1680`).

### Decisions (approved)

D1-D4 are approved with the recommended options below; D5 follows from the microcode.


- **D1. Delivery shape.** Recommendation: shape 1, a local kernel patch for both channels that adds the `DEV_PATH_TUNNEL` hop and passes the tunnel to the driver as `FLOW_ACTION_TUNNEL_ENCAP`/`DECAP` plus the lower-device redirect. This is the vendor data model without the vendor `FLOW_CLS_HAS_NF_CONTEXT` ABI. On 7.4 the patch also lets `ip6_tnl` accept an IPv4 inner. It is a kernel patch, so it needs approval.
- **D2. Tunnel soft-parser code and decap.** Recommendation: ship encap-only first, and decap no earlier than `F-266` silicon proof plus an approved SP slot at or above `0x280` for the outer-CE and TTL punts. Loading parser RAM toggles the global PEN and needs approval.
- **D3. ECN on fixed-TOS encap.** Recommendation: allow RFC 6040 compatibility mode (outer Not-ECT) behind the default-off `tunnel_offload` switch, documented as a deviation, and use inherit TC for `tos inherit` tunnels once B3 passes.
- **D4. MURAM.** Recommendation: statistics pointer 0 in both `0x44` and `0x19`. A per-tunnel MURAM counter is a MURAM write and needs separate approval.
- **D5. Outer DF.** It is never set, which is not configurable on 210.10.1. A tunnel with `pmtudisc` (the Linux default) is offloaded only under the A.5 MTU rules. The deviation is that the far side sees DF clear.

### Board proof required

All runs use a cold boot, eth3 only, and a few pings or a short flow, never a flood.

- **B1. Key.** Send one 6in4 frame and one 4in6 frame to an armed port, capture the key with `hash_probe`, and compare it with the crc64 of the predicted 46 B key: outer lane, inner lane, inner protocol, inner ports.
- **B2. Encap record.** One 6in4 and one 4in6 flow get a hardware hit. Check the wire bytes against `fdo_tnl_build_outer()` (length, ID, checksum) and confirm that MURAM used is unchanged.
- **B3. Inherit TC.** With bit 27 set, show which bits the outer header receives from inner TOS values `0x00`, `0xb8`, `0x01` and `0x03`.
- **B4. Oversize.** A 6in4 frame over the underlay MTU reaches the host, which sends a PTB. For 4in6, the refusal is logged when the MTU invariant fails.
- **B5. Revocation.** Take the tunnel down, change the remote endpoint, flap the underlay neighbour, and change the MTU. Each one must remove the records, and the flow must re-offload after the change.
- **B6. 7.4 software path.** A 4in6 flow is added to the software flowtable. This passes in the qemu guest and still needs a board run.

### Board results

Images 2026.12.31-0238 on 6.18.70 and 7.4.0, cold boot, same result on both.

- **B1:** not compared byte by byte. Hits on both families show that the predicted key matches.
- **B2: pass.** Both families get a hardware hit, the outer lengths and the IPv4 checksum are correct, and MURAM used is unchanged.
- **B3:** not run. Nothing in the driver sets bit 27.
- **B4: fail with the rule based on the port MTU.** With the port MTU at 1400, inner packets above the tunnel limit left as 1501 B outer packets on a 1500 B link or were lost, and no ICMP was sent. The MTU rule above fixes this. **Pass with it** on images 2026.12.31-0505 (6.18.70 and 7.4.0, cold boot): over a 1500 B underlay with the port MTU at 1400, both families stay in software with verdict `mtu`, and oversize packets get an ICMP reply. With an underlay MTU of 1600 and tunnel MTU 1508, both families are offloaded and 1500 B inner packets arrive. Offload over a 1500 B underlay needs the `F-262` host pass on the post-insert header for 6in4, which is not proven; 4in6 has no host pass.
- **B5: pass.** Each change removed or republished the record within about 0.3 s, and the flow offloaded again afterwards.
- **B6: pass.**

### Evidence

- qdrant 2026-08-29: `0x44` and `0x19` are FE-VM ehash data opcodes, not HMCD.
- qdrant 2026-09-09: FE-VM INSERT updates the lengths and the IC `0xd4` delta.
- qdrant 2026-08-21 (`F-224`) and 2026-09-06 (`F-243`): the 46 B dual-lane GEC key; family bytes `0x40`/`0x60` measured on silicon; a lane absent from the frame is zero-filled.
- qdrant 2026-10-09 (`F-262`): IPv4 oversize host-pass works, and the IPv6 fragmenter drops silently.
- qdrant 2026-10-15 and 2026-10-20 (`F-266`/`F-334`): the PEN load sequence and the requirement to write `$nia`. qdrant 2026-08-20: a live parser stop wedged RX.
- LS1046A DPAA RM §5.9.4.7.7 and Tables 5-344/5-346: protocol 41 goes to the IPv6 HXS and protocol 4 to the IPv4 HXS when the outer header is the first IP header, with two IP layers supported.
- `arch/fman-microcode-210-programming-reference.md` §7 (FE types) and §10.2 (record); `specs/fman-keygen-flow-key-spec.md` §4.1 (outer and inner KG fields).
- SDK `fm_ehash.h:151-171`, `:446-480`. ASK `cdx/cdx_ehash.c:1160-1215`, `:1437-1460`, `:2862-2944`, `:3193`; `cdx/cdx_pcd.c:206-226`; `cdx/cdx_flowtable_hw.c:329`, `:450-474`; `cdx/ask_flowtable_core.c:1583-1680`; `config/pcd/cdx_sp.xml:79-150`; `patches/kernel/6.18/143-ask-flowtable-tunnel-path.patch`.
- Assembled 6.18: `net/netfilter/nf_flow_table_path.c:45-70`, `:194-230`; `nf_flow_table_offload.c:664-731`; `drivers/net/ethernet/freescale/fman/fman_pcd.c:2430-2450`, `:3225-3345`.
- 7.4: `net/ipv6/ip6_tunnel.c:1839-1882`; `net/netfilter/nf_flow_table_path.c:225-327`; `nf_flow_table_offload.c:1190-1196`; `net/core/dev.c` `dev_fill_forward_path()`.
- `fdo.ko`: `fdo_flow_offload.c:5271` (FIB events), `:8686-8760` (indirect bind, `-ENODEV` fallback).
