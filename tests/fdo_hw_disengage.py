"""Host checks for FDO hardware bring-up, cookie faults and FE disengage."""

import os
from pathlib import Path
import subprocess

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "kernel/fdo/oot-modules/fdo/fdo_hw.c"
GENL = ROOT / "kernel/fdo/oot-modules/fdo/fdo_genl.c"
HARNESS = ROOT / "tests/dut/fdo_hw_disengage.c"
BRINGUP_HARNESS = ROOT / "tests/dut/fdo_hw_bringup.c"


def _slice(source, start, end):
    i = source.index(start)
    j = source.index(end, i) + len(end)
    return source[i:j]


def test_bringup_does_not_create_unused_global_tx_fq(tmp_path):
    source = SOURCE.read_text()
    (tmp_path / "fdo_hw_bringup_body.h").write_text(
        _slice(source, "int fdo_hw_pcd_bringup(void)\n{", "\n}\n")
    )
    binary = tmp_path / "fdo_hw_bringup"
    subprocess.run(
        [
            "cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
            "-Wno-unused-function", "-Wno-unused-parameter",
            "-I", str(tmp_path), str(BRINGUP_HARNESS), "-o", str(binary),
        ],
        check=True,
    )
    subprocess.run([str(binary)], check=True, timeout=30)


@pytest.mark.parametrize("debug", [False, True], ids=["production", "debug"])
def test_cookie_faults_require_debug_and_snapshot_interval(tmp_path, debug):
    source = SOURCE.read_text()
    (tmp_path / "cookie_alloc.h").write_text(_slice(
        source, "\n/*\n * T-M6-A4 fault injection", "EXPORT_SYMBOL_GPL(fdo_hw_cookie_alloc);",
    ))
    harness = tmp_path / "cookie_test.c"
    harness.write_text(r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

typedef uint32_t u32;
struct fdo_hw_pcd { unsigned int flow_cookies; };
struct fdo_hw_flow_cookie { unsigned int port; };
static struct fdo_hw_flow_cookie allocated_entry;
static void *fdo_hw_cookie_cache;
static unsigned int allocated;

typedef int atomic_t;
#define ATOMIC_INIT(n) (n)
#define atomic_inc_return(p) (++*(p))
#ifdef CONFIG_NET_FDO_DEBUG_FS
#define module_param_named(...)
#define MODULE_PARM_DESC(...)
static int disarm;
static inline unsigned int snapshot(unsigned int *value)
{
    unsigned int previous = *value;
    if (disarm)
        *value = 0;
    return previous;
}
#define READ_ONCE(value) snapshot(&(value))
#else
#define module_param_named(...) _Static_assert(0, "fault parameter exposed in production")
#define MODULE_PARM_DESC(...)
#endif

#define GFP_KERNEL 0
#define XA_LIMIT(first, last) (first)
#define U32_MAX UINT32_MAX
#define kzalloc(size, flags) (++allocated, &allocated_entry)
#define kmem_cache_zalloc(cache, flags) (++allocated, &allocated_entry)
#define kfree(ptr) ((void)(ptr))
#define kmem_cache_free(cache, ptr) ((void)(ptr))
#define xa_alloc(array, id, ptr, limit, gfp) (*(id) = ++*(array), 0)
#define EXPORT_SYMBOL_GPL(...)
#include "cookie_alloc.h"

int main(void)
{
    struct fdo_hw_pcd hw = {0};
    struct fdo_hw_flow_cookie src = {0};
    assert(fdo_hw_cookie_alloc(&hw, &src) == 1);
#ifdef CONFIG_NET_FDO_DEBUG_FS
    fdo_fault_cookie_nth = 2;
    assert(fdo_hw_cookie_alloc(&hw, &src) == 2);
    assert(fdo_hw_cookie_alloc(&hw, &src) == 0);
    assert(allocated == 2);
    assert(fdo_hw_cookie_alloc(&hw, &src) == 3);
    disarm = 1;
    assert(fdo_hw_cookie_alloc(&hw, &src) == 0);
    assert(fdo_fault_cookie_nth == 0 && allocated == 3);
    assert(fdo_hw_cookie_alloc(&hw, &src) == 4);
#endif
    return 0;
}
""")
    binary = tmp_path / "cookie_test"
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
         *(["-DCONFIG_NET_FDO_DEBUG_FS"] if debug else []),
         str(harness), "-o", str(binary)],
        check=True,
    )
    subprocess.run([str(binary)], check=True, timeout=30)


@pytest.mark.parametrize(
    ("initial", "message"),
    [("", "use a KUnit/debug image"), ("7", "is not 0 at start")],
    ids=["production", "already-armed"],
)
def test_cookie_fault_preflight_leaves_injector_untouched(tmp_path, initial, message):
    log = tmp_path / "ssh.log"
    ssh = tmp_path / "ssh"
    ssh.write_text(
        "#!/bin/bash\n"
        'cmd="${@: -1}"\n'
        'printf "%s\\n" "$cmd" >> "$TEST_SSH_LOG"\n'
        '[[ $cmd == "cat "* ]] || exit 99\n'
        '[ -n "$TEST_INITIAL" ] || exit 1\n'
        'printf "%s\\n" "$TEST_INITIAL"\n'
    )
    ssh.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "bin/testrig-a4-fault.sh")],
        capture_output=True, text=True, timeout=10,
        env=dict(
            os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}",
            TESTRIG_ENV=str(tmp_path / "no-profile"), FDO_DUT="dut", DUT="dut", GEN1="gen1",
            GEN2="gen2", TEST_SSH_LOG=str(log), TEST_INITIAL=initial,
        ),
    )
    assert result.returncode == 2, result
    assert log.read_text().replace("'", "").splitlines() == [
        "cat /sys/module/fdo/parameters/fault_cookie_nth"
    ]
    assert message in result.stderr


def test_failed_disengage_is_reported_and_retained(tmp_path):
    source = SOURCE.read_text()
    body = "\n".join((
        _slice(source, "u8 fdo_hw_get_udp_class(",
               "\n/*\n * W1-6c:").removesuffix("\n/*\n * W1-6c:"),
        _slice(source, "static void fdo_hw_set_family_locked(",
               "\n}\n\n/* Flow admission").removesuffix("\n\n/* Flow admission"),
        _slice(source, "void fdo_hw_offload_set_family(u8 hw_port_id,",
               "EXPORT_SYMBOL_GPL(fdo_hw_offload_set_family);"),
        _slice(source, "void fdo_hw_pcd_teardown(void)\n{",
               'fdo_pr_dbg("hw: pcd teardown complete\\n");\n}'),
        _slice(source, "static int fdo_hw_fe_engage_locked(struct fdo_hw_pcd *h, struct fdo_hw_port *p,\n"
               "\t\t\t\t   enum fman_pcd_fe_profile profile)\n{",
               "\n}\n\nstatic int fdo_punt_rate_stats_get(").removesuffix(
                   "\n\nstatic int fdo_punt_rate_stats_get("),
        _slice(source, "static int fdo_hw_offload_engage_profile(u8 hw_port_id,",
               "\n}\n\nint fdo_hw_offload_engage(").removesuffix(
                   "\n\nint fdo_hw_offload_engage("),
        _slice(source, "int fdo_hw_offload_role_prepare(u8 hw_port_id,",
               "\n}\n\n/* T-M6-2 B2").removesuffix("\n\n/* T-M6-2 B2"),
        _slice(source, "struct fdo_hw_fe_transition {",
               "\n}\n\nint fdo_hw_offload_disengage(").removesuffix(
                   "\n\nint fdo_hw_offload_disengage("),
        _slice(source, "int fdo_hw_offload_disengage(u8 hw_port_id)\n{",
               "EXPORT_SYMBOL_GPL(fdo_hw_offload_disengage);"),
        _slice(source, "int fdo_hw_fe_reengage(u8 hw_port_id)\n{",
               "EXPORT_SYMBOL_GPL(fdo_hw_fe_reengage);"),
        _slice(source, "static bool fdo_hw_g4_restore_allowed_locked(",
               "\n/*\n * Add or remove one bridge record").removesuffix(
                   "\n/*\n * Add or remove one bridge record"),
    ))
    (tmp_path / "fdo_hw_disengage_body.h").write_text(body)
    genl = GENL.read_text()
    (tmp_path / "fdo_genl_engage_body.h").write_text(
        _slice(genl, "static int fdo_genl_engage_doit(struct sk_buff *skb, struct genl_info *info)\n{",
               "\n}\n\nstatic int fdo_genl_disengage_doit(").removesuffix(
                   "\n\nstatic int fdo_genl_disengage_doit(")
    )
    binary = tmp_path / "fdo_hw_disengage"
    subprocess.run(
        [
            "cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
            "-Wno-unused-function", "-Wno-unused-parameter",
            "-fsanitize=address,undefined",
            "-I", str(tmp_path), str(HARNESS), "-o", str(binary),
        ],
        check=True,
    )
    subprocess.run([str(binary)], check=True, timeout=30)
