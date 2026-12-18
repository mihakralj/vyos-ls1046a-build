# W2-5 (`T-M6-FR`): Fragment Handling Software-Policy Disposition

**Disposition: CLOSED AS SOFTWARE POLICY (fragments punt cleanly to Linux kernel software forwarding; no hardware IP reassembly; vendor reassembly module closed as no-go absent measured need).**

## 1. Architectural Distinction

Two distinct mechanisms exist on LS1046A and must not be conflated:

1. **Egress MTU-shrink fragmentation (SUPPORTED in hardware):**
   - `F-262` (routed/PPPoE/VLAN egress MTU-shrink fragmentation via owned frag-info + RX triple `params misc |= 0x40000000`, `RCMNE 0x0e`, `RFENE 0x22`), with `fdo.ipv6_hw_frag=1` default, `fdo_v6frag_*` (`8fd38128`, board-verified in `P0-2`), and synchronous fail-closed `1->0` withdrawal.
   - `F-342` (`W1-6a` post-SEC O/H fragmentation via `FMAN_PCD_VLANF_FRAG_DISABLE` + `FMAN_PCD_VLANF_OH_FRAG`, board-verified in `W1-7`).
2. **Ingress IP fragment-flow acceleration and hardware reassembly (OUT OF SCOPE — SOFTWARE POLICY):**
   - Non-first IPv4 fragments (`frag_off > 0`) and IPv6 Fragment Extension Headers (`nexthdr == 44`) lack L4 ports for 5-tuple ehash matching and are punted cleanly to the Linux kernel software stack (`nf_defrag_ipv4` / `nf_defrag_ipv6`, conntrack, netfilter firewall/NAT).
   - The vendor NXP ASK IP reassembly microcode/module is not an established production requirement and is closed as a **no-go** unless a measured real-world workload requires hardware reassembly.

## 2. Safety & Acceptance Battery (`A11` — `tests/fdo_fragment_policy.py`)

Engaged FDO ports MUST punt all ingress fragment classes cleanly to software with zero hardware ehash hits, zero silent drops, and intact firewall/NAT/conntrack enforcement:

1. **First + non-first in-order fragments (IPv4 & IPv6):** reassembled by Linux and delivered intact once.
2. **Out-of-order fragments:** second/trailing fragment arrives before first; reassembled cleanly in software.
3. **Overlapping fragments:** RFC 1858 / RFC 5722 / RFC 8200 Linux kernel overlap policy enforced (IPv6 overlapping fragments dropped cleanly).
4. **Tiny fragments:** first fragment too small to carry L4 header; punted to software and handled by kernel policy without FE match corruption.
5. **Reassembly timeout / incomplete fragment exhaustion:** partial fragments expire cleanly via `ipfrag_time` / `ip6frag_time` without leaking BMan/MURAM/FE resources.
6. **Firewall & NAT safety:** firewall drop rules and NAT44/NAT66 translations apply identically to reassembled flows with zero hardware bypass.
