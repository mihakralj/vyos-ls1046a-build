# W3-1 (`G12` / `#21`): DSCP→PCP Offload Contract & Pre-Silicon Gate

**Status: Host compiler, conflict-resolution model, and wire-test vectors implemented; silicon MURAM map write gated on cold-boot wire-PCP capture.**

## 1. Silicon Mechanism & Linux Ownership

- **Linux owner:** VLAN netdev `egress-qos-map` (`vlan_dev_priv(dev)->egress_priority_map`) combined with DSCP→`skb->priority` classification (`tc skbedit` / nft `meta priority`). Never use CDX-style port-global CLI state.
- **Microcode opcode:** `INSERT_VLAN_HDR` (`0x42`) control word bit 30 (`0x40000000`) enables a 64-entry DSCP-indexed (6-bit DSCP `0..63` → 3-bit PCP `0..7`) MURAM table lookup per physical egress port.
- **Per-port homogeneity invariant (fail-closed):** Because the 64-entry DSCP→PCP MURAM table is scoped per physical egress port, `fdo.ko` may set bit 30 **only** when every active VLAN netdev on that physical egress port maps DSCP→PCP identically. If two VLANs on the same physical port define conflicting `egress-qos-map` tables, flows on the conflicting VLAN MUST clear bit 30 and fall back to software (`fallback_reason: unsupported_feature`).
- **Scope exclusions:** Untagged egress (802.1p priority-tagged VID 0) is out of scope unless a VLAN netdev explicitly requests VID 0.

## 2. Pre-Silicon Cold-Boot Gate (device A)

Before enabling bit 30 writes in `fdo.ko` / `fman_pcd.c`:
1. Capture wire PCP bits on tagged egress (`eth4.20`) for EF (DSCP `46` → PCP `5`), AF41 (`34` → `4`), AF31 (`26` → `3`), AF21 (`18` → `2`), and BE (`0` → `0`).
2. Verify on a stacked (2-tag) egress frame whether bit 30 updates the outer S-tag PCP, inner C-tag PCP, or both.
3. Confirm single-tag `num_hdrs=1` records with no DSCP→PCP map remain byte-identical (bit 30 == 0).
