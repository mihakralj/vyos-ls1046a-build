"""Verify FDO FE faults are scoped one-shots compiled out of production."""

from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.host
SOURCE = Path(__file__).resolve().parents[1] / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c"


def _function(source, name):
    start = source.rindex(f"static int {name}(")
    return source[start:source.index("\n}", start) + 2]


def _faults(source):
    start = source.index("#ifdef CONFIG_NET_FDO_DEBUG_FS\nstatic unsigned int fdo_fault_fe_add_tcp;")
    return source[start:source.index("\n#endif", start) + len("\n#endif")] + "\n"


@pytest.mark.parametrize("debug", [False, True], ids=["production", "debug"])
def test_add_fault_refuses_before_publication(tmp_path, debug):
    source = SOURCE.read_text()
    (tmp_path / "install.h").write_text(_faults(source) + _function(source, "fdo_flow_fe_install"))
    harness = tmp_path / "test.c"
    harness.write_text(r"""
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
struct fdo_flow_key {
    u8 port_id, table_idx, l4_proto, n_bond_peers;
    u8 bond_peer_pids[4], bond_peer_tidx[4];
    uint16_t dport;
};
#define FDO_MAX_BOND_PEERS 4
struct net_device { int unused; };
static unsigned int inserts;
static int sink_rc;
#define lockdep_assert_held(...) ((void)0)
#define fdo_pr_warn(...) ((void)cookie)
#define fdo_hw_get_enq_fe_off() 42UL
static int fdo_hw_flow_get_sink_fqid(u32 hw_id, u32 *fqid)
{
    assert(hw_id == 7);
    *fqid = 23;
    return sink_rc;
}

static int fdo_fe_flow_insert(const struct fdo_flow_key *key, unsigned long enq,
                              u32 fqid, const struct net_device *dev, u64 token)
{
    assert(key && enq == 42 && fqid == 23 && !dev && token == 13);
    inserts++;
    return 0;
}
static int fdo_fe_flow_remove_one_retain(const struct fdo_flow_key *key,
                                         u64 cookie, u64 fe_token,
                                         const char *what)
{
    (void)key;
    (void)cookie;
    (void)fe_token;
    (void)what;
    return 0;
}

#ifdef CONFIG_NET_FDO_DEBUG_FS
#define module_param_named(...)
#define MODULE_PARM_DESC(...)
#define cmpxchg(ptr, old, new) __sync_val_compare_and_swap((ptr), (old), (new))
#else
#define module_param_named(...) _Static_assert(0, "FE fault exposed in production")
#define MODULE_PARM_DESC(...)
#endif
#include "install.h"

static int install(const struct fdo_flow_key *key)
{
    return fdo_flow_fe_install(key, 7, NULL, 11, 13);
}

int main(void)
{
    struct fdo_flow_key key = {.port_id = 0x10, .l4_proto = IPPROTO_TCP,
                               .dport = htons(5288)};
    assert(!install(&key) && inserts == 1);
#ifdef CONFIG_NET_FDO_DEBUG_FS
    (void)fdo_fault_fe_delete_tcp;
    struct fdo_flow_key zero = {.l4_proto = IPPROTO_TCP};
    assert(!fdo_fe_fault_tcp(&fdo_fault_fe_add_tcp, &zero));
    fdo_fault_fe_add_tcp = (0x10u << 16) | 5288;
    key.port_id = 0x11;
    assert(!install(&key));
    key.port_id = 0x10;
    key.dport = htons(5289);
    assert(!install(&key));
    key.dport = htons(5288);
    key.l4_proto = IPPROTO_UDP;
    assert(!install(&key));
    key.l4_proto = IPPROTO_TCP;
    sink_rc = -ENODEV;
    assert(install(&key) == -EAGAIN && fdo_fault_fe_add_tcp != 0 && inserts == 4);
    sink_rc = 0;
    assert(install(&key) == -EAGAIN && fdo_fault_fe_add_tcp == 0 && inserts == 4);
    assert(!install(&key) && inserts == 5);
#endif
    return 0;
}
""")
    _compile_and_run(harness, debug)

    for call in ("rc = fdo_flow_fe_install(key, hw_id,",
                 "rc = fdo_flow_fe_install(&key, hw_id,"):
        start = source.index(call)
        rollback = source[start:source.index("return rc;", start)]
        assert "fdo_flow_withdraw_owned(" in rollback
        assert "rc != -EAGAIN," in rollback


def _compile_and_run(harness, debug):
    binary = harness.with_suffix("")
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
         *(["-DCONFIG_NET_FDO_DEBUG_FS"] if debug else []),
         str(harness), "-o", str(binary)],
        check=True,
    )
    subprocess.run([str(binary)], check=True, timeout=30)


@pytest.mark.parametrize("debug", [False, True], ids=["production", "debug"])
def test_delete_fault_is_scoped_and_leaves_matching_record_untouched(tmp_path, debug):
    source = SOURCE.read_text()
    (tmp_path / "remove.h").write_text(_faults(source) + _function(source, "fdo_fe_flow_remove"))
    harness = tmp_path / "test.c"
    harness.write_text(r"""
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
struct fdo_flow_key { u8 port_id, table_idx, l4_proto; uint16_t dport; };
struct fman { int unused; };
static struct fman fman;
static unsigned int deletes;
#define FDO_FE_KEY_SIZE_DUAL 50
#define FDO_FE_KEY_SIZE_G4_UDP 13
#define FMAN_PCD_FE_OWNER_FDO 1
#ifdef CONFIG_NET_FDO_DEBUG_FS
#define module_param_named(...)
#define MODULE_PARM_DESC(...)
#define cmpxchg(ptr, old, new) __sync_val_compare_and_swap((ptr), (old), (new))
#else
#define module_param_named(...) _Static_assert(0, "delete fault exposed in production")
#define MODULE_PARM_DESC(...)
#endif
#define fdo_fe_build_key_dual(key, buf) ((buf)[0] = (key)->port_id)
#define fdo_fe_build_key_g4_udp(key, buf) fdo_fe_build_key_dual(key, buf)
#define fdo_flow_hw_port(key) ((key)->port_id)
#define fdo_hw_get_fman() (&fman)
#define fman_pcd_fe_class_flow_del_identified(fm, port, table, key, len, owner, token) \
    (assert((fm) == &fman && (key)[0] == (port) && (len) && (token)), ++deletes, 0)
#include "remove.h"

int main(void)
{
    struct fdo_flow_key key = {.port_id = 0x10, .l4_proto = IPPROTO_TCP,
                               .dport = htons(5288)};
    assert(!fdo_fe_flow_remove(&key, 1));
#ifdef CONFIG_NET_FDO_DEBUG_FS
    (void)fdo_fault_fe_add_tcp;
    fdo_fault_fe_delete_tcp = (0x10u << 16) | 5288;
    key.port_id = 0x11;
    assert(!fdo_fe_flow_remove(&key, 2));
    key.port_id = 0x10;
    key.dport = htons(5290);
    assert(!fdo_fe_flow_remove(&key, 3));
    key.dport = htons(5288);
    key.l4_proto = IPPROTO_UDP;
    assert(!fdo_fe_flow_remove(&key, 4));
    key.l4_proto = IPPROTO_TCP;
    assert(fdo_fe_flow_remove(&key, 5) == -ETIMEDOUT);
    assert(deletes == 4 && fdo_fault_fe_delete_tcp == 0);
    assert(!fdo_fe_flow_remove(&key, 5));
    assert(deletes == 5);
#endif
    return 0;
}
""")
    _compile_and_run(harness, debug)
