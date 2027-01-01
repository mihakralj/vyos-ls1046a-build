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

import pytest
from _c_coverage import run_harness

pytestmark = pytest.mark.host

ROOT = Path(__file__).resolve().parents[1]
FDO = ROOT / "kernel/fdo/oot-modules/fdo"
MC_H = FDO / "include/fdo_mc.h"
MC_CORE = FDO / "fdo_mc_core.c"
MC_GLUE = FDO / "fdo_mc.c"
HARNESS = ROOT / "tests/dut/fdo_mc_core.c"
ENC_H = ROOT / "kernel/common/files/include/linux/fsl/fman_pcd_mc.h"
ENC_HARNESS = ROOT / "tests/dut/fman_pcd_mc_enc.c"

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
    key: tuple[str, str, int]  # (src_or_star, group, iif)
    listeners: list[tuple[int, int]] = field(default_factory=list)  # (oif, vid)
    down: set = field(default_factory=set)  # listeners whose port is down
    host: bool = False  # local member: phase 1 keeps the group in software
    iif_down: bool = False
    sync_count: int = 0

    def chain(self) -> list[tuple[int, int]]:
        """Installed replication chain; empty means the group stays in software."""
        if self.iif_down or self.host:
            return []
        return [m for m in sorted(self.listeners) if m not in self.down]


class McReplicationTable:
    def __init__(self, max_groups: int = FDO_MC_MAX_GROUPS, max_listeners: int = FDO_MC_MAX_LISTENERS):
        self.max_groups = max_groups
        self.max_listeners = max_listeners
        self.groups: dict[tuple[str, str, int], McGroup] = {}

    def _retire(self, grp: McGroup, before: list[tuple[int, int]]) -> None:
        # Make-before-break: a replaced installed chain needs INV0 SYNC
        # before its listener nodes are freed.
        if before and grp.chain() != before:
            grp.sync_count += 1

    def join(self, key: tuple[str, str, int], oif: int, vid: int = 0, *, host: bool = False) -> tuple[int, str]:
        reason = group_admit(key[1])
        if reason:
            return -95, reason
        grp = self.groups.get(key)
        if grp is None:
            if len(self.groups) >= self.max_groups:
                return -28, "table_full"
            grp = McGroup(key=key)
            self.groups[key] = grp
        if host:
            before = grp.chain()
            grp.host = True
            self._retire(grp, before)
            return -95, "host"
        member = (oif, vid)
        if member in grp.listeners:
            return 0, ""  # idempotent: zero duplicates
        if len(grp.listeners) >= self.max_listeners:
            return -28, "table_full"
        grp.listeners.append(member)
        return 0, ""

    def leave(self, key: tuple[str, str, int], oif: int, vid: int = 0) -> None:
        grp = self.groups.get(key)
        if not grp:
            return
        before = grp.chain()
        member = (oif, vid)
        if member in grp.listeners:
            grp.listeners.remove(member)
            grp.down.discard(member)
            self._retire(grp, before)
        if not grp.listeners and not grp.host:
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
            if not grp.listeners and not grp.host:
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


def test_host_member_keeps_group_in_software():
    """Spec A5 phase 1: no copy-to-CPU node; a local member retires the chain."""
    tbl = McReplicationTable()
    k = ("*", "239.2.2.2", 5)
    tbl.join(k, oif=6)
    assert tbl.groups[k].chain() == [(6, 0)]
    assert tbl.join(k, oif=0, host=True) == (-95, "host")
    assert tbl.groups[k].chain() == []
    assert tbl.groups[k].sync_count == 1


# --- C core (fdo.ko) -------------------------------------------------------


def _define(name: str) -> str:
    m = re.search(rf"(?m)^#define\s+{name}\s+(\S+)", MC_H.read_text())
    assert m, f"{name} missing from {MC_H.relative_to(ROOT)}"
    return m.group(1)


def test_c_bounds_match_model():
    assert int(_define("FDO_MC_MAX_LISTENERS"), 0) == FDO_MC_MAX_LISTENERS
    assert int(_define("FDO_MC_MAX_GROUPS"), 0) == FDO_MC_MAX_GROUPS
    enc = ENC_H.read_text()
    m = re.search(r"(?m)^#define\s+FMAN_PCD_MC_OPC_REPLICATE_PKT\s+(\S+)", enc)
    assert m and int(m.group(1), 0) == OPC_REPLICATE_PKT
    m = re.search(r"(?m)^#define\s+FMAN_PCD_MC_MAX_MEMBERS\s+(\S+)", enc)
    assert m and int(m.group(1), 0) == FDO_MC_MAX_LISTENERS
    assert _define("FDO_MC_CHAIN_MAX") == "FDO_MC_MAX_LISTENERS", "no copy-to-CPU node"


def test_c_reason_names():
    core = MC_CORE.read_text()
    for name in ("host", "mtu", "ttl_threshold", "dup_egress", "table_full"):
        assert f'= "{name}",' in core, name


def test_c_core_asan_ubsan(tmp_path):
    out = run_harness(HARNESS, tmp_path / "fdo_mc_core", MC_CORE,
                      extra_flags=("-O1", "-g", "-I", str(FDO / "include")), extra_sources=(MC_CORE,))
    assert "fdo_mc_core: all checks passed" in out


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


# --- F-355 record encoders (fman_pcd_mc.h) ---------------------------------

REC_USED = 112


def _be(v: int, n: int) -> bytes:
    return v.to_bytes(n, "big")


def member_record(fqid: int, eth_type: int, dst: bytes, src: bytes, nxt: int, ctx: int) -> bytes:
    """Spec A3 member: 41 INSERT_L2_HDR, 01 ENQUEUE_PKT, next link at +2."""
    r = bytearray(REC_USED)
    r[0:2] = _be((8 >> 2) << 6 | (24 >> 2), 2)
    r[2:4] = _be((nxt >> 32) & 0xFFFF, 2)
    r[4:8] = _be(nxt & 0xFFFFFFFF, 4)
    r[8:10] = bytes((0x41, 0x01))
    r[24:28] = _be(0x4000000E, 4)
    r[28:34] = dst
    r[34:40] = src
    r[40:42] = _be(eth_type, 2)
    r[44:46] = b"\xff\xff"
    r[48:52] = _be(fqid & 0xFFFFFF, 4)
    r[60:68] = _be(ctx, 8)
    return bytes(r)


def root_record(key: bytes, eth_type: int, stats_off: int, first: int, ctx: int) -> bytes:
    """Spec A3 root: 04 11 12 21|29 02; REPLICATE param 8-aligned at +96."""
    assert len(key) == 50
    r = bytearray(REC_USED)
    r[0:2] = _be((60 >> 2) << 6 | (76 >> 2), 2)
    r[8:58] = key
    r[60:65] = bytes((0x04, 0x11, 0x12, 0x21 if eth_type == 0x0800 else 0x29, OPC_REPLICATE_PKT))
    r[76:80] = _be(stats_off & 0xFFFFFF, 4)
    r[84:88] = _be(stats_off & 0xFFFFFF, 4)  # STRIP_ALL_VLAN: vid 0, stats, VALIDATE
    r[96:104] = _be(first, 8)
    r[104:112] = _be(ctx, 8)
    return bytes(r)


def test_f355_record_encoders_match_byte_model(tmp_path):
    bin_path = tmp_path / "fman_pcd_mc_enc"
    subprocess.run(
        [
            "cc", "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            "-I", str(ROOT / "kernel/common/files/include"),
            str(ENC_HARNESS), "-o", str(bin_path),
        ],
        check=True,
    )
    out = subprocess.run([str(bin_path)], check=True, timeout=30, capture_output=True, text=True)
    assert "fman_pcd_mc_enc: all checks passed" in out.stdout
    got = dict(line.split(" ", 1) for line in out.stdout.splitlines() if " " in line and ":" not in line)
    v4 = bytes.fromhex("01005e010203")
    v6 = bytes.fromhex("33335e010203")
    mac = bytes.fromhex("021122334455")
    key = bytes(range(0xA0, 0xA0 + 50))
    assert bytes.fromhex(got["member_next"]) == member_record(
        0x1000, 0x0800, v4, mac, 0x0000001234567800, 0x0000001234567540)
    assert bytes.fromhex(got["member_last"]) == member_record(
        0xABCDEF, 0x86DD, v6, mac, 0, 0x0000000087654340)
    assert bytes.fromhex(got["root_v4"]) == root_record(
        key, 0x0800, 0x00123456, 0x0000004000000200, 0x0000004000000140)
    assert bytes.fromhex(got["root_v6"]) == root_record(
        key, 0x86DD, 0x7F001000, 0x0000FFFFFFFFFF00, 0x40)
    # The 0x11 strip is never opcode 0 (wedges the RX port on 210.10.1).
    assert bytes.fromhex(got["root_v4"])[60] != 0x11


def test_hw_stage_is_gated_and_owner_scoped():
    glue = MC_GLUE.read_text()
    assert "fman_pcd_fe_mc_root_add(" in glue and "fman_pcd_fe_mc_root_update(" in glue
    assert "FMAN_PCD_FE_OWNER_MC" in glue
    hw = (FDO / "fdo_hw.c").read_text()
    assert hw.count("fdo_mc_dev_quiesce(") == 4, "quiesce on port owners, CEETM pre-change, unregister and its rebroadcast"


ROOTS_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64; typedef int32_t s32;
#include "fdo_mc.h"
#define HZ 100
#define READ_ONCE(x) (x)
#define ASSERT_RTNL() assert(rtnl)
#define DECLARE_HASHTABLE(n, b) int n
#define hash_del(n) ((void)(n))
#define mutex_lock(m) do { assert(!*(m)); *(m) = true; } while (0)
#define mutex_unlock(m) (*(m) = false)
#define spin_lock_bh(m) mutex_lock(m)
#define spin_unlock_bh(m) mutex_unlock(m)
#define time_after(a, b) ((long)((b) - (a)) < 0)
#define FMAN_PCD_FE_OWNER_MC 1
struct hlist_node { int x; };
struct fman { int x; };
struct fman_pcd_mc_member { u32 tx_fqid; u16 eth_type; u8 dst[6], src[6]; };
static unsigned long jiffies = 1000;
static bool rtnl, fdo_mc_hw_mutex, fdo_mc_lock, fenced;
static int adds, dels, del_rc, pins;
#define THIS_MODULE 0
static bool try_module_get(int m) { (void)m; pins++; return true; }
static void module_put(int m) { (void)m; assert(pins > 0); pins--; }
static struct fman fman0;
static void rtnl_lock(void) { assert(!rtnl && !fdo_mc_hw_mutex); rtnl = true; }
static void rtnl_unlock(void) { rtnl = false; }
static bool fdo_flow_policy_admission_fenced(void) { return fenced; }
static struct fman *fdo_hw_get_fman(void) { return &fman0; }
static u64 fman_pcd_fe_alloc_token(void) { return 42; }
#include "types.h"
static struct fdo_mc_hw hw, *fdo_mc_hw = &hw;
static struct fdo_mc_table tbl, *fdo_mc_tbl = &tbl;
static int fman_pcd_fe_flow_del_identified(struct fman *f, u8 p, const u8 *k, int n, int o, u64 t)
{ (void)f; (void)p; (void)k; (void)n; (void)o; assert(t == 42 && rtnl && !fdo_mc_lock); dels++; return del_rc; }
static int fman_pcd_fe_mc_root_add(struct fman *f, u8 p, const u8 *k, int n, struct fman_pcd_mc_member *m, int c, u64 t)
{ (void)f; (void)p; (void)k; (void)n; (void)m; (void)c; (void)t; adds++; return 0; }
static int fman_pcd_fe_mc_root_update(struct fman *f, u8 p, const u8 *k, int n, struct fman_pcd_mc_member *m, int c, u64 t)
{ (void)f; (void)p; (void)k; (void)n; (void)m; (void)c; (void)t; return 0; }
int fdo_mc_stream_group(const struct fdo_mc_table *t, const struct fdo_mc_key *s) { (void)t; (void)s; return 0; }
int fdo_mc_chain_build(const struct fdo_mc_group *g, struct fdo_mc_node *out)
{ (void)g; memset(out, 0, sizeof(*out)); out->oif = 7; return 1; }
bool fdo_mc_root_key(const struct fdo_mc_key *s, const u8 l4[4], u8 key[FDO_MC_ROOT_KEY_SIZE])
{ (void)s; (void)l4; (void)key; return true; }
static int fdo_mc_admit(const struct fdo_mc_root *r, const struct fdo_mc_node *c, unsigned int n, u8 *port, struct fman_pcd_mc_member *m)
{ (void)r; (void)c; (void)n; (void)m; *port = 0x10; return 0; }
#define hash_add(t, n, k) ((void)(t), (void)(n), (void)(k))
static u32 fdo_mc_root_hash(const struct fdo_mc_key *k, const u8 *l4) { (void)k; (void)l4; return 0; }
static struct fdo_mc_root *fdo_mc_root_find(const struct fdo_mc_key *k, const u8 *l4) { (void)k; (void)l4; return NULL; }
static void fdo_mc_hw_kick(unsigned long delay) { (void)delay; }
#include "body.h"
static void pending(struct fdo_mc_root *r)
{ memset(r, 0, sizeof(*r)); r->state = FDO_MC_RS_PENDING; r->seen[0] = 7; r->nseen = 1; hw.live++; }
static void reconcile(struct fdo_mc_root *r) { rtnl = true; fdo_mc_root_reconcile(r); rtnl = false; }
int main(void)
{
	struct fdo_mc_root *r = &hw.r[0];

	pending(r); reconcile(r);
	assert(adds == 1 && r->state == FDO_MC_RS_INSTALLED && pins == 1);

	/* Revocation deletes installed roots and forgets pre-revocation verdicts. */
	pending(&hw.r[1]);
	fenced = true;
	assert(!fdo_mc_policy_revoke());
	assert(dels == 1 && r->state == FDO_MC_RS_FREE && hw.r[1].state == FDO_MC_RS_FREE && !hw.live);
	assert(!pins);

	/* Nothing installs behind the fence. */
	pending(r); reconcile(r);
	assert(adds == 1 && r->state == FDO_MC_RS_FREE);

	/* A failed delete is reported, stays owned, and a later revocation settles it. */
	fenced = false;
	pending(r); reconcile(r);
	assert(adds == 2);
	fenced = true; del_rc = -EIO;
	assert(fdo_mc_policy_revoke() == -EBUSY && r->state == FDO_MC_RS_UNSETTLED);
	assert(pins == 1);	/* only this module knows the token */
	rtnl = true; assert(fdo_mc_dev_quiesce(0xff, 7) == -EBUSY); rtnl = false;
	del_rc = 0;
	assert(!fdo_mc_policy_revoke() && r->state == FDO_MC_RS_FREE && !pins);
	assert(!rtnl && !fdo_mc_hw_mutex && !fdo_mc_lock);

	/* A forwarded packet teaches a stream only while the fence is open. */
	{
		struct fdo_mc_key k = { .iif = 5 };
		const u8 l4[4] = { 1, 2, 3, 4 };

		fdo_mc_learn(&k, l4, 7);
		assert(!hw.live && r->state == FDO_MC_RS_FREE);
		fenced = false;
		fdo_mc_learn(&k, l4, 7);
		assert(hw.live == 1 && r->state == FDO_MC_RS_PENDING && r->seen[0] == 7);
	}

	fdo_mc_hw = NULL;	/* mc_offload=0 */
	assert(!fdo_mc_policy_revoke());
	puts("roots ok");
	return 0;
}
"""


def _glue_fn(src: str, name: str) -> str:
    m = re.search(rf"^(?:static )?(?:unsigned )?\w+ {name}\([^;{{]*\)\n\{{.*?^\}}\n", src, re.MULTILINE | re.DOTALL)
    assert m, f"{name}() missing from fdo_mc.c"
    return m.group()


def test_policy_revocation_and_fence_cover_multicast_roots(tmp_path):
    src = MC_GLUE.read_text()
    types = src[src.index("#define FDO_MC_MAX_ROOTS"):src.index("static DEFINE_MUTEX(fdo_mc_hw_mutex);")]
    (tmp_path / "types.h").write_text(types)
    (tmp_path / "body.h").write_text("".join(_glue_fn(src, n) for n in (
        "fdo_mc_root_free", "fdo_mc_root_delete", "fdo_mc_root_fail", "fdo_mc_oif_in",
        "fdo_mc_root_reconcile", "fdo_mc_dev_quiesce", "fdo_mc_policy_revoke",
        "fdo_mc_root_seen", "fdo_mc_learn")))
    (tmp_path / "t.c").write_text(ROOTS_HARNESS)
    subprocess.run(["cc", "-std=gnu11", "-g", "-Wall", "-Wextra", "-Werror", "-Wno-sign-compare",
                    "-Wno-unused-function", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-I", str(FDO / "include"), str(tmp_path / "t.c"), "-o", str(tmp_path / "t")], check=True)
    out = subprocess.run([str(tmp_path / "t")], check=True, timeout=30, capture_output=True, text=True)
    assert "roots ok" in out.stdout


def _code(text: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/", "", text)


def test_streams_are_learnt_after_nat_and_never_for_ipsec():
    glue = _code(MC_GLUE.read_text())
    assert glue.count(".hooknum = NF_INET_POST_ROUTING") == 2 and "NF_INET_FORWARD" not in glue
    hook = _glue_fn(glue, "fdo_mc_nf_hook")
    learn = hook.index("fdo_mc_learn(")
    for gate in ("fdo_mc_skb_rewritten(skb)", "!fdo_mc_xfrm_allows()", "ip->ihl != 5",
                 "IPSKB_FORWARDED", "IP6SKB_FORWARDED"):
        assert hook.index(gate) < learn, gate
    # At POST_ROUTING st->in is the egress vif (IPv6) or NULL (IPv4).
    assert "st->in" not in hook and "k.iif = skb->skb_iif;" in hook
    rewritten = _glue_fn(glue, "fdo_mc_skb_rewritten")
    for gate in ("IPS_NAT_MASK", "secpath_exists(skb)", "dst_xfrm(skb_dst(skb))"):
        assert gate in rewritten, gate
    admit = _glue_fn(glue, "fdo_mc_admit")
    assert "fdo_mc_xfrm_allows()" in admit and "fdo_hw_port_ttl_punt(*port)" in admit
    assert "XFRM_POLICY_FWD" in (FDO / "fdo_tunnel.c").read_text()


def test_unicast_withdraw_failure_does_not_skip_multicast():
    for name in ("fdo_hw.c", "fdo_flow_offload.c"):
        code = _code((FDO / name).read_text())
        for m in re.finditer(r"fdo_mc_dev_quiesce\(", code):
            before = code[:m.start()].rstrip().splitlines()[-2:]
            assert not any(re.search(r"\bif \(", line) for line in before), (name, before)
    withdraw = _glue_fn((FDO / "fdo_flow_offload.c").read_text(), "fdo_tc_qdisc_withdraw_dev")
    assert "fdo_mc_dev_quiesce(0xff, dev->ifindex)" in withdraw


INTAKE_HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;
#define U16_MAX 0xffff
#define READ_ONCE(x) (x)
#define min_t(t, a, b) ((t)(a) < (t)(b) ? (t)(a) : (t)(b))
/* include/uapi/linux/rtnetlink.h, include/net/ip6_fib.h */
enum { RT_TABLE_DEFAULT = 253, RT_TABLE_MAIN = 254 };
#define RT6_TABLE_MAIN RT_TABLE_MAIN
#define RT6_TABLE_DFLT RT6_TABLE_MAIN
enum { FDO_MC_IP4, FDO_MC_IP6 };

/* IFF_UP && __LINK_STATE_START, and the operstate linkwatch keeps. */
struct net_device { bool running, oper_up; unsigned int mtu; };
static struct net_device *by_index;
static int init_net;
#define netif_running(d) ((d)->running)
#define netif_oper_up(d) ((d)->oper_up)
#define dev_get_by_index_rcu(net, i) ((void)(net), (void)(i), by_index)
#include "body.h"

int main(void)
{
	struct net_device d = { .running = true, .oper_up = true, .mtu = 1500 };
	u16 mtu;

	/* ipmr's default table is 253, ip6mr's is the main table. */
	assert(fdo_mc_dflt_table(FDO_MC_IP4, RT_TABLE_DEFAULT));
	assert(!fdo_mc_dflt_table(FDO_MC_IP4, RT_TABLE_MAIN));
	assert(fdo_mc_dflt_table(FDO_MC_IP6, RT6_TABLE_DFLT));
	assert(!fdo_mc_dflt_table(FDO_MC_IP6, RT_TABLE_DEFAULT));
	assert(!fdo_mc_dflt_table(FDO_MC_IP4, 100) && !fdo_mc_dflt_table(FDO_MC_IP6, 100));

	by_index = &d;
	assert(fdo_mc_dev_up(&d) && !fdo_mc_ifindex_down(1, &mtu) && mtu == 1500);
	/* "ip link set down": NETDEV_DOWN comes before linkwatch runs. */
	d.running = false;
	assert(!fdo_mc_dev_up(&d) && fdo_mc_ifindex_down(1, &mtu));
	/* Cable pulled, and up again without a carrier yet. */
	d.running = true; d.oper_up = false;
	assert(!fdo_mc_dev_up(&d) && fdo_mc_ifindex_down(1, &mtu));
	by_index = NULL;
	assert(fdo_mc_ifindex_down(1, &mtu) && !mtu);
	puts("intake ok");
	return 0;
}
"""


def test_default_tables_and_admin_down(tmp_path):
    src = MC_GLUE.read_text()
    (tmp_path / "body.h").write_text("".join(_glue_fn(src, n) for n in (
        "fdo_mc_dflt_table", "fdo_mc_dev_up", "fdo_mc_ifindex_down")))
    (tmp_path / "t.c").write_text(INTAKE_HARNESS)
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    str(tmp_path / "t.c"), "-o", str(tmp_path / "t")], check=True)
    out = subprocess.run([str(tmp_path / "t")], check=True, timeout=30, capture_output=True, text=True)
    assert "intake ok" in out.stdout
    # Every table and link check goes through the two helpers.
    code = _code(src)
    assert len(re.findall(r"!fdo_mc_dflt_table\(kind, \w+->tb_id\)", code)) == 2
    assert code.count("RT_TABLE_DEFAULT") == 1 and code.count("RT6_TABLE_DFLT") == 1
    assert code.count("netif_oper_up(") == 1
    assert "!fdo_mc_dev_up(dev)" in _glue_fn(code, "fdo_mc_nd_event")
    assert "!fdo_mc_dev_up(dev)" in _glue_fn(code, "fdo_mc_sd_event")
