"""Host tests for #25 (W3-5 / G6): bounded REPLICATE_PKT (0x02) multicast groups, MACs, and lifecycle.

The Python model is the reference; the C core (``fdo_mc_core.c``) is built
with ASan/UBSan and driven through the same scenarios by
``tests/dut/fdo_mc_core.c``.
"""

from __future__ import annotations

import re
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

pytestmark = pytest.mark.host

ROOT = Path(__file__).resolve().parents[1]
FDO = ROOT / "kernel/fdo/oot-modules/fdo"
MC_H = FDO / "include/fdo_mc.h"
MC_CORE = FDO / "fdo_mc_core.c"
MC_GLUE = FDO / "fdo_mc.c"
HARNESS = ROOT / "tests/dut/fdo_mc_core.c"

OPC_REPLICATE_PKT = 0x02
# Vendor ceiling (cdx_ehash.c:982-996, docs/flowtable/multicast.md:437).
FDO_MC_MAX_LISTENERS = 8
FDO_MC_MAX_GROUPS = 256


def multicast_mac_v4(group_ip: str) -> str:
    b = socket.inet_pton(socket.AF_INET, group_ip)
    if (b[0] & 0xF0) != 0xE0:
        raise ValueError(f"not an IPv4 multicast address: {group_ip}")
    return f"01:00:5e:{b[1] & 0x7f:02x}:{b[2]:02x}:{b[3]:02x}"


def multicast_mac_v6(group_ip: str) -> str:
    b = socket.inet_pton(socket.AF_INET6, group_ip)
    if b[0] != 0xFF:
        raise ValueError(f"not an IPv6 multicast address: {group_ip}")
    return f"33:33:{b[12]:02x}:{b[13]:02x}:{b[14]:02x}:{b[15]:02x}"


def group_admit(group_ip: str) -> str:
    """Admission verdict for a routed group: '' or the fallback reason."""
    if ":" in group_ip:
        b = socket.inet_pton(socket.AF_INET6, group_ip)
        if b[0] != 0xFF:
            return "not_multicast"
        return "link_local" if (b[1] & 0x0F) <= 2 else ""
    b = socket.inet_pton(socket.AF_INET, group_ip)
    if (b[0] & 0xF0) != 0xE0:
        return "not_multicast"
    return "link_local" if b[:3] == bytes((224, 0, 0)) else ""


@dataclass
class McGroup:
    key: Tuple[str, str, int]  # (src_or_star, group, iif)
    listeners: List[Tuple[int, int]] = field(default_factory=list)  # (oif, vid)
    down: set = field(default_factory=set)  # listeners whose port is down
    copy_to_cpu: bool = False
    iif_down: bool = False
    sync_count: int = 0

    def chain(self) -> List[Tuple[int, int]]:
        """Installed replication chain; empty means the group stays in software."""
        if self.iif_down:
            return []
        active = [m for m in sorted(self.listeners) if m not in self.down]
        return active + ([(0, 0)] if active and self.copy_to_cpu else [])


class McReplicationTable:
    def __init__(self, max_groups: int = FDO_MC_MAX_GROUPS, max_listeners: int = FDO_MC_MAX_LISTENERS):
        self.max_groups = max_groups
        self.max_listeners = max_listeners
        self.groups: Dict[Tuple[str, str, int], McGroup] = {}

    def _retire(self, grp: McGroup, before: List[Tuple[int, int]]) -> None:
        # Make-before-break: a replaced installed chain needs INV0 SYNC
        # before its listener nodes are freed.
        if before and grp.chain() != before:
            grp.sync_count += 1

    def join(self, key: Tuple[str, str, int], oif: int, vid: int = 0, *, copy_to_cpu: bool = False) -> Tuple[int, str]:
        reason = group_admit(key[1])
        if reason:
            return -95, reason
        grp = self.groups.get(key)
        if grp is None:
            if len(self.groups) >= self.max_groups:
                return -28, "table_full"
            grp = McGroup(key=key)
            self.groups[key] = grp
        if copy_to_cpu:
            grp.copy_to_cpu = True
            return 0, ""
        member = (oif, vid)
        if member in grp.listeners:
            return 0, ""  # idempotent: zero duplicates
        if len(grp.listeners) >= self.max_listeners:
            return -28, "table_full"
        grp.listeners.append(member)
        return 0, ""

    def leave(self, key: Tuple[str, str, int], oif: int, vid: int = 0) -> None:
        grp = self.groups.get(key)
        if not grp:
            return
        before = grp.chain()
        member = (oif, vid)
        if member in grp.listeners:
            grp.listeners.remove(member)
            grp.down.discard(member)
            self._retire(grp, before)
        if not grp.listeners and not grp.copy_to_cpu:
            del self.groups[key]

    def port_state(self, ifindex: int, down: bool) -> None:
        """Link down/up: listeners are parked, not forgotten, so a flap restores them."""
        for grp in self.groups.values():
            before = grp.chain()
            if grp.key[2] == ifindex:
                grp.iif_down = down
            for m in grp.listeners:
                if m[0] == ifindex:
                    (grp.down.add if down else grp.down.discard)(m)
            self._retire(grp, before)

    def port_down(self, ifindex: int) -> None:
        self.port_state(ifindex, True)

    def port_up(self, ifindex: int) -> None:
        self.port_state(ifindex, False)

    def port_remove(self, ifindex: int) -> None:
        """Unregister: the port is gone for good."""
        for key in list(self.groups.keys()):
            grp = self.groups[key]
            before = grp.chain()
            if key[2] == ifindex:
                self._retire(grp, before)
                del self.groups[key]
                continue
            grp.listeners = [m for m in grp.listeners if m[0] != ifindex]
            grp.down = {m for m in grp.down if m[0] != ifindex}
            self._retire(grp, before)
            if not grp.listeners and not grp.copy_to_cpu:
                del self.groups[key]


def test_multicast_mac_derivation():
    assert multicast_mac_v4("239.1.2.3") == "01:00:5e:01:02:03"
    assert multicast_mac_v4("224.129.2.3") == "01:00:5e:01:02:03"
    assert multicast_mac_v6("ff05::1:3") == "33:33:00:01:00:03"


def test_bounded_listeners_dedup_port_down_and_table_full():
    tbl = McReplicationTable(max_groups=2, max_listeners=3)
    k = ("10.99.1.112", "239.1.2.3", 5)

    assert tbl.join(k, oif=6, vid=10) == (0, "")
    assert tbl.join(k, oif=6, vid=10) == (0, "")  # duplicate ignored
    assert tbl.join(k, oif=7, vid=20) == (0, "")
    assert tbl.join(k, oif=8, vid=0) == (0, "")
    assert len(tbl.groups[k].listeners) == 3

    # 4th listener exceeds bound -> table_full fallback
    assert tbl.join(k, oif=9, vid=0) == (-28, "table_full")

    # Port-down drops the listener from the chain and triggers INV0 SYNC
    tbl.port_down(7)
    assert (7, 20) not in tbl.groups[k].chain()
    assert tbl.groups[k].sync_count == 1

    # Ingress port-down uninstalls the whole chain
    tbl.port_down(5)
    assert tbl.groups[k].chain() == []
    assert tbl.groups[k].sync_count == 2

    # Ingress unregister retires the entire group
    tbl.port_remove(5)
    assert k not in tbl.groups

    # Group cap enforcement
    assert tbl.join(("10.0.0.1", "239.0.0.1", 5), oif=6) == (0, "")
    assert tbl.join(("10.0.0.2", "239.0.0.2", 5), oif=6) == (0, "")
    assert tbl.join(("10.0.0.3", "239.0.0.3", 5), oif=6) == (-28, "table_full")


def test_listener_bound_is_vendor_ceiling():
    tbl = McReplicationTable()
    k = ("*", "239.9.9.9", 3)
    for oif in range(10, 10 + FDO_MC_MAX_LISTENERS):
        assert tbl.join(k, oif=oif) == (0, "")
    assert tbl.join(k, oif=99) == (-28, "table_full")
    assert len(tbl.groups[k].chain()) == FDO_MC_MAX_LISTENERS


def test_link_local_and_non_multicast_groups_refused():
    tbl = McReplicationTable()
    assert tbl.join(("*", "224.0.0.251", 3), oif=4) == (-95, "link_local")
    assert tbl.join(("*", "ff02::fb", 3), oif=4) == (-95, "link_local")
    assert tbl.join(("*", "ff01::1", 3), oif=4) == (-95, "link_local")
    assert tbl.join(("*", "10.0.0.1", 3), oif=4) == (-95, "not_multicast")
    assert tbl.join(("*", "224.0.1.1", 3), oif=4) == (0, "")
    assert tbl.join(("*", "ff05::1:3", 3), oif=4) == (0, "")
    assert len(tbl.groups) == 2


def test_port_flap_restores_listener_and_ingress():
    tbl = McReplicationTable()
    k = ("10.0.0.1", "239.1.1.1", 5)
    tbl.join(k, oif=6)
    tbl.join(k, oif=7)
    full = tbl.groups[k].chain()

    tbl.port_down(7)
    assert tbl.groups[k].chain() == [(6, 0)]
    tbl.port_up(7)
    assert tbl.groups[k].chain() == full

    tbl.port_down(5)
    assert tbl.groups[k].chain() == []
    tbl.port_up(5)
    assert tbl.groups[k].chain() == full
    # down(7), up(7) and down(5) replaced an installed chain; up(5) only publishes.
    assert tbl.groups[k].sync_count == 3


def test_copy_to_cpu_rides_an_installed_chain_only():
    tbl = McReplicationTable()
    k = ("*", "239.2.2.2", 5)
    tbl.join(k, oif=0, copy_to_cpu=True)
    assert tbl.groups[k].chain() == []  # host only: software delivers
    tbl.join(k, oif=6)
    assert tbl.groups[k].chain() == [(6, 0), (0, 0)]


# --- C core (fdo.ko) -------------------------------------------------------


def _define(name: str) -> str:
    m = re.search(rf"(?m)^#define\s+{name}\s+(\S+)", MC_H.read_text())
    assert m, f"{name} missing from {MC_H.relative_to(ROOT)}"
    return m.group(1)


def test_c_bounds_match_model():
    assert int(_define("FDO_MC_MAX_LISTENERS"), 0) == FDO_MC_MAX_LISTENERS
    assert int(_define("FDO_MC_MAX_GROUPS"), 0) == FDO_MC_MAX_GROUPS
    assert int(_define("FDO_MC_OPC_REPLICATE_PKT"), 0) == OPC_REPLICATE_PKT


def test_c_core_asan_ubsan(tmp_path):
    bin_path = tmp_path / "fdo_mc_core"
    subprocess.run(
        [
            "cc", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            "-I", str(FDO / "include"),
            str(HARNESS), str(MC_CORE), "-o", str(bin_path),
        ],
        check=True,
    )
    out = subprocess.run([str(bin_path)], check=True, timeout=30, capture_output=True, text=True)
    assert "fdo_mc_core: all checks passed" in out.stdout


def test_mc_offload_default_off_and_never_claims_offload():
    glue = MC_GLUE.read_text()
    assert re.search(r"(?m)^static bool fdo_mc_offload;$", glue), "mc_offload must default to off"
    assert "module_param_named(mc_offload, fdo_mc_offload, bool, 0444);" in glue
    init = re.search(r"(?m)^int fdo_mc_init\(void\)\n\{[\s\S]*?\n\}", glue)
    assert init, "fdo_mc_init() not found"
    body = init.group(0)
    off = body.index("if (!fdo_mc_offload)")
    assert off < body.index("register_"), "nothing may be registered while mc_offload is off"
    # Shadow intake only: never tell the bridge or ipmr the entry is offloaded.
    assert "handled" not in glue
    assert "MFC_OFFLOAD" not in glue
    kbuild = (FDO / "Kbuild").read_text()
    assert "fdo_mc_core.o" in kbuild and "fdo_mc.o" in kbuild
    main = (FDO / "fdo_main.c").read_text()
    assert "fdo_mc_init();" in main and "fdo_mc_exit();" in main
