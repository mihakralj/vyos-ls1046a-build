"""Host fault-injection tests for fdo.ko retained FE-delete ownership."""

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c"
GENL = SOURCE.with_name("fdo_genl.c")
UAPI = SOURCE.parent / "include/uapi/linux/fdo/fdo.h"
HARNESS = ROOT / "tests/dut/fdo_fe_orphan.c"


def _function(source, signature):
    start = source.index(signature)
    return source[start:source.index("\n}", start) + 2]


@pytest.fixture(scope="module")
def fe_orphan_binary(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("fdo_fe_orphan")
    source = SOURCE.read_text()
    start = source.index("#define FDO_FE_CAP_VLAN")
    end = source.index("\n}", source.index("static void fdo_fe_orphan_exit(", start)) + 2
    (tmp_path / "fdo_fe_orphan_body.h").write_text(source[start:end])
    start = source.index("static int fdo_flow_fe_owner_status(")
    end = source.index("static int fdo_neigh_republish(", start)
    (tmp_path / "fdo_fe_owner_status.h").write_text(source[start:end])
    start = source.index("struct fdo_flush_victim {")
    end = source.index("/* Process context only.", start)
    flush = source[start:end]
    start = source.index("static int __fdo_flow_flush_matching_status(", end)
    end = source.index("static void fdo_pppoe_flush_fn(", start)
    (tmp_path / "fdo_fe_flush_body.h").write_text(flush + source[start:end])
    start = source.index("static bool fdo_nat44_withdraw_unresolved;", end)
    end = source.index("/* T-M6-SP4: is PPPoE offload armed", start)
    (tmp_path / "fdo_fe_nat_frag_flush_body.h").write_text(source[start:end])
    start = source.index("static unsigned int fdo_fe_orphan_count_get(")
    end = source.index("static bool fdo_ifindex_uses_phys_rcu(", start)
    (tmp_path / "fdo_fe_g3_body.h").write_text(
        _function(UAPI.read_text(), "enum fdo_revoke_state {") + ";\n"
        + _function(source, "static void fdo_flow_owner_forget_settled(u64 cookie)\n{") + "\n"
        + source[start:end]
        + _function(
            GENL.read_text(),
            "static int fdo_genl_flush_flows_doit(struct sk_buff *skb,\n"
            "     struct genl_info *info)\n{",
        )
        + "\n"
    )
    binary = tmp_path / "fdo_fe_orphan"
    subprocess.run(
        [
            "cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-pthread",
            "-Wno-unused-parameter", "-Wno-unused-function",
            "-I", str(tmp_path), str(HARNESS), "-o", str(binary),
        ],
        check=True,
    )
    return binary


def test_failed_fe_delete_retains_owner_and_blocks_reinsert(fe_orphan_binary):
    binary = fe_orphan_binary
    subprocess.run([str(binary)], check=True, timeout=30)
    subprocess.run([str(binary), "sw-remove-failure"], check=True, timeout=30)
    subprocess.run([str(binary), "pppoe"], check=True, timeout=30)
    subprocess.run([str(binary), "pppoe-sw-remove-failure"], check=True, timeout=30)
    subprocess.run([str(binary), "cap-scope"], check=True, timeout=30)


def test_fe_orphan_readmits_only_settled_retries(fe_orphan_binary):
    result = subprocess.run(
        [str(fe_orphan_binary), "readmit"], capture_output=True, text=True, check=True, timeout=30,
    )
    assert "readmit: OK" in result.stdout


@pytest.mark.parametrize("case", ["g3-clean-delete", "g3-failed-delete"])
def test_g3_flush_flows_delete_evidence(fe_orphan_binary, case):
    result = subprocess.run(
        [str(fe_orphan_binary), case], capture_output=True, text=True, check=True, timeout=30,
    )
    assert f"{case}: OK" in result.stdout
