#!/usr/bin/env python3
"""Host gate for Tier 1 & Tier 2 FDO + U-Boot rescue features:
1. FDO logical interface stats (VLAN/PPPoE/bridge) + physical port attribution + HW/CPU split UAPI
2. FDO multi-port bond ingress sibling FE records + immediate lower-state/carrier revocation
3. U-Boot 3-boot auto-rollback rescue (vyos-postinstall, vyos-1x-011, vyos-boot-confirm)
"""

from pathlib import Path
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parent.parent


def fail(msg: str) -> None:
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def check_fdo_stats_and_bond() -> None:
    fo = (REPO / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c").read_text()
    br = (REPO / "kernel/fdo/oot-modules/fdo/fdo_bridge.c").read_text()
    genl = (REPO / "kernel/fdo/oot-modules/fdo/fdo_genl.c").read_text()
    uapi_h = (REPO / "kernel/fdo/oot-modules/fdo/include/uapi/linux/fdo/fdo.h").read_text()
    uapi_yaml = (REPO / "kernel/fdo/uapi/fdo.yaml").read_text()

    required_fo = [
        ("phys_iif", "separate physical ingress ifindex for DPAA port stats on VLAN/PPPoE flows"),
        ("phys_oif", "separate physical egress ifindex for DPAA port stats on VLAN/PPPoE flows"),
        ("bond_peer_pids", "multi-port ingress bond sibling FE port_id tracking"),
        ("NETDEV_CHANGELOWERSTATE", "immediate bond slave carrier-drop flow revocation"),
        ("NETDEV_BONDING_FAILOVER", "immediate active-backup failover flow revocation"),
    ]
    for sym, desc in required_fo:
        if sym not in fo:
            fail(f"fdo_flow_offload.c missing {sym} ({desc})")

    if "fdo_port_stats_add" not in br:
        fail("fdo_bridge.c does not credit offloaded L2 bridge deltas via fdo_port_stats_add")

    for sym, where, text in [
        ("FDO_CMD_GET_PORT_STATS", "uapi fdo.h", uapi_h),
        ("get-port-stats", "uapi fdo.yaml", uapi_yaml),
        ("FDO_CMD_GET_PORT_STATS", "fdo_genl.c", genl),
    ]:
        if sym not in text:
            fail(f"{where} missing {sym} (HW vs CPU per-port counter split)")


def check_uboot_rescue() -> None:
    post = (REPO / "board/scripts/vyos-postinstall").read_text()
    confirm = REPO / "board/scripts/vyos-boot-confirm"
    if not confirm.exists():
        fail("board/scripts/vyos-boot-confirm missing")
    for var in ("vyos_env_load", "vyos_check", "vyos_load", "vyos_rescue_load", "vyos_rescue", "vyos_prev_image", "vyos_try"):
        if var not in post:
            fail(f"vyos-postinstall missing {var}")

    # Test write_vyos_env preserving vyos_prev_image when upgrading from an existing installed image
    script = f"""
set -eu
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
old_img="2026.12.10-0229-rolling"
new_img="2026.12.17-2300-rolling"
mkdir -p "$T/boot/$old_img" "$T/boot/$new_img"
touch "$T/boot/$old_img/vmlinuz" "$T/boot/$new_img/vmlinuz"
. "{REPO / 'board/scripts/vyos-postinstall'}"
write_vyos_env "$old_img" "$T" >/dev/null
write_vyos_env "$new_img" "$T" >/dev/null
grep -qxF "vyos_image=$new_img" "$T/boot/vyos.env"
grep -qxF "vyos_prev_image=$old_img" "$T/boot/vyos.env"
"""
    res = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    if res.returncode != 0:
        fail(f"write_vyos_env failed to record vyos_prev_image: {res.stderr or res.stdout}")


def main() -> None:
    check_fdo_stats_and_bond()
    check_uboot_rescue()
    print("PASS: test_tier1_tier2_fdo_and_boot")


if __name__ == "__main__":
    main()
