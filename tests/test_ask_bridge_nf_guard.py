"""Host ASan/UBSan regression test for ASK2 bridge netfilter filter guard (A476)."""

from pathlib import Path
import re
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
BRIDGE_C = ROOT / "kernel/ask/oot-modules/ask/ask_bridge.c"
HARNESS = ROOT / "tests/dut/ask_bridge_nf_guard.c"


def test_ask_bridge_nf_filtered():
    src = BRIDGE_C.read_text()
    body = ""
    for fn in ("ask_bridge_nft_chain_noop", "ask_bridge_nf_filtered"):
        m = re.search(rf"(?m)^static bool {fn}\([\s\S]*?\n\}}", src)
        assert m, f"{fn}() not found in ask_bridge.c"
        body += m.group(0) + "\n"
    with tempfile.TemporaryDirectory(prefix="ask-br-nf-") as tmp:
        tmp = Path(tmp)
        (tmp / "br_nf_body.h").write_text(body)
        bin_path = tmp / "ask_bridge_nf_guard"
        subprocess.run(
            [
                "cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined",
                "-I", str(tmp), str(HARNESS), "-o", str(bin_path),
            ],
            check=True,
        )
        subprocess.run([str(bin_path)], check=True, timeout=15)


def test_ask_bridge_hook_and_flow_ok_wired():
    src = BRIDGE_C.read_text()
    m_helper = re.search(
        r"(?m)^static inline bool ask_skb_has_nf_bridge\([\s\S]*?\n\}",
        src,
    )
    assert m_helper, "ask_skb_has_nf_bridge helper not found"
    assert "IS_ENABLED(CONFIG_BRIDGE_NETFILTER)" in m_helper.group(0)
    assert "nf_bridge_info_exists(skb)" in m_helper.group(0)

    m_hook = re.search(
        r"(?m)^static unsigned int ask_bridge_hook\([\s\S]*?\n\}",
        src,
    )
    assert m_hook, "ask_bridge_hook not found"
    assert "ask_skb_has_nf_bridge(skb)" in m_hook.group(0), (
        "ask_bridge_hook must refuse frames intercepted by br_netfilter"
    )
    assert "ask_bridge_nf_filtered()" not in m_hook.group(0), (
        "ask_bridge_hook runs per frame; the hook-table walk belongs to ask_bridge_flow_ok"
    )
    m_ok = re.search(
        r"(?m)^static bool ask_bridge_flow_ok\([\s\S]*?\n\}",
        src,
    )
    assert m_ok, "ask_bridge_flow_ok not found"
    assert "ask_bridge_nf_filtered()" in m_ok.group(0), (
        "ask_bridge_flow_ok must retire existing pairs when bridge filter hooks appear"
    )
