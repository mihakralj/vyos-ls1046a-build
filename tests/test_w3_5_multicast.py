"""Host tests for #25 (W3-5 / G6): bounded REPLICATE_PKT (0x02) multicast groups, MACs, and lifecycle."""

from __future__ import annotations

import socket
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

OPC_REPLICATE_PKT = 0x02
FDO_MC_MAX_LISTENERS = 16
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


@dataclass
class McGroup:
    key: Tuple[str, str, int]  # (src_or_star, group, iif)
    listeners: List[Tuple[int, int]] = field(default_factory=list)  # (oif, vid)
    copy_to_cpu: bool = False
    sync_count: int = 0


class McReplicationTable:
    def __init__(self, max_groups: int = FDO_MC_MAX_GROUPS, max_listeners: int = FDO_MC_MAX_LISTENERS):
        self.max_groups = max_groups
        self.max_listeners = max_listeners
        self.groups: Dict[Tuple[str, str, int], McGroup] = {}

    def join(self, key: Tuple[str, str, int], oif: int, vid: int = 0, *, copy_to_cpu: bool = False) -> Tuple[int, str]:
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
        member = (oif, vid)
        if member in grp.listeners:
            grp.listeners.remove(member)
            grp.sync_count += 1  # INV0 SYNC before freeing retired listener
        if not grp.listeners and not grp.copy_to_cpu:
            del self.groups[key]

    def port_down(self, ifindex: int) -> None:
        for key in list(self.groups.keys()):
            grp = self.groups[key]
            if key[2] == ifindex:
                grp.sync_count += 1
                del self.groups[key]
                continue
            before = len(grp.listeners)
            grp.listeners = [m for m in grp.listeners if m[0] != ifindex]
            if len(grp.listeners) != before:
                grp.sync_count += 1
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

    # Port-down prunes listener and triggers INV0 SYNC
    tbl.port_down(7)
    assert (7, 20) not in tbl.groups[k].listeners
    assert tbl.groups[k].sync_count == 1

    # Ingress port-down retires entire group
    tbl.port_down(5)
    assert k not in tbl.groups

    # Group cap enforcement
    assert tbl.join(("10.0.0.1", "239.0.0.1", 5), oif=6) == (0, "")
    assert tbl.join(("10.0.0.2", "239.0.0.2", 5), oif=6) == (0, "")
    assert tbl.join(("10.0.0.3", "239.0.0.3", 5), oif=6) == (-28, "table_full")
