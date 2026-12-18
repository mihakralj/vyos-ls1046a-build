# W3-4 (`#23`): PPPoE-Session Bridging & PPPoE Relay Disposition

## 1. PPPoE Relay (`REPLACE_PPPOE_HDR` `0x45`) — **CLOSED AS EVIDENCED NO-GO**

- `mono-1.7.2` deleted PPPoE relay as dead code (`pppoe.md:450-452`).
- Mainline Linux and VyOS have no in-kernel PPPoE session-to-session relay owner (only userspace `pppoe-relay`), so there is no kernel authority to own session creation, keepalive/PADT teardown, or hardware invalidation (`plans/FDO-MASTER-PLAN.md` §2, §4.6.1).
- Therefore, **PPPoE relay is closed as an evidenced no-go** unless a Linux/VyOS in-kernel owner is introduced first.

## 2. PPPoE-Session Bridging (`ETH_P_PPP_SES` `0x8864`) — **IMPLEMENTED BEHIND OPT-IN `W2-3` GATE**

- Implemented in `kernel/fdo/oot-modules/fdo/fdo_bridge.c` behind `fdo.bridge_pppoe_session` (default `false` — production bridge offload stays IPv4/IPv6-only until `W2-3` clears short non-IP bridge frames on cold silicon).
- When `fdo.bridge_pppoe_session=1`, `fdo_bridge_ethertype_ok()` admits `ETH_P_PPP_SES` (`0x8864`) for same-VLAN and access↔trunk bridging while **unconditionally refusing** `ETH_P_PPP_DISC` (`0x8863`) so PADI/PADO/PADR/PADS/PADT discovery and teardown frames always reach the kernel.
- Host test: `tests/test_w3_4_pppoe_bridge.py` (wired into `bin/ci-lead-regression-gate.sh`).
