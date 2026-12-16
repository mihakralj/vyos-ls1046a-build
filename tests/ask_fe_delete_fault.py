"""Verify the synthetic G3 delete fault is isolated to debug builds."""

from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.host
SOURCE = Path(__file__).resolve().parents[1] / "kernel/ask/oot-modules/ask/ask_flow_offload.c"


@pytest.mark.parametrize("debug", [False, True], ids=["production", "debug"])
def test_delete_fault_is_scoped_and_leaves_matching_record_untouched(tmp_path, debug):
    source = SOURCE.read_text()
    start = source.index("/* G3 fault injection:")
    end = source.index("\n}", source.index("static int ask_fe_flow_remove(", start)) + 2
    (tmp_path / "remove.h").write_text(source[start:end])
    harness = tmp_path / "test.c"
    harness.write_text(r"""
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <stdint.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
struct ask_flow_key { u8 port_id, table_idx, l4_proto; uint16_t dport; };
struct fman { int unused; };
static struct fman fman;
static unsigned int deletes;
#define ASK_FE_KEY_SIZE_DUAL 50
#define ASK_FE_KEY_SIZE_G4_UDP 13
#define FMAN_PCD_FE_OWNER_ASK 1
#ifdef CONFIG_NET_ASK_DEBUG_FS
#define module_param_named(...)
#define MODULE_PARM_DESC(...)
#define cmpxchg(ptr, old, new) __sync_val_compare_and_swap((ptr), (old), (new))
#else
#define module_param_named(...) _Static_assert(0, "delete fault exposed in production")
#define MODULE_PARM_DESC(...)
#endif
#define ask_fe_build_key_dual(key, buf) ((buf)[0] = (key)->port_id)
#define ask_fe_build_key_g4_udp(key, buf) ask_fe_build_key_dual(key, buf)
#define ask_hw_get_fman() (&fman)
#define fman_pcd_fe_class_flow_del_identified(fm, port, table, key, len, owner, token) \
    (assert((fm) == &fman && (key)[0] == (port) && (len) && (token)), ++deletes, 0)
#include "remove.h"

int main(void)
{
    struct ask_flow_key key = {.port_id = 0x10, .l4_proto = IPPROTO_TCP,
                               .dport = htons(5288)};
    assert(!ask_fe_flow_remove(&key, 1));
#ifdef CONFIG_NET_ASK_DEBUG_FS
    ask_fault_fe_delete_tcp = (0x10u << 16) | 5288;
    key.port_id = 0x11;
    assert(!ask_fe_flow_remove(&key, 2));
    key.port_id = 0x10;
    key.dport = htons(5290);
    assert(!ask_fe_flow_remove(&key, 3));
    key.dport = htons(5288);
    key.l4_proto = IPPROTO_UDP;
    assert(!ask_fe_flow_remove(&key, 4));
    key.l4_proto = IPPROTO_TCP;
    assert(ask_fe_flow_remove(&key, 5) == -ETIMEDOUT);
    assert(deletes == 4 && ask_fault_fe_delete_tcp == 0);
    assert(!ask_fe_flow_remove(&key, 5));
    assert(deletes == 5);
#endif
    return 0;
}
""")
    binary = tmp_path / "test"
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
         *(["-DCONFIG_NET_ASK_DEBUG_FS"] if debug else []),
         str(harness), "-o", str(binary)],
        check=True,
    )
    subprocess.run([str(binary)], check=True, timeout=30)
