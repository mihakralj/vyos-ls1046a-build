"""F-360 (T-FR-X3): nft_payload_offload_{tcp,udp} accepts 4-byte sport+dport loads."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None

ROOT = Path(__file__).resolve().parents[1]
FILE = Path("net/netfilter/nft_payload.c")
FIXUP = ROOT / "bin/kernel-fixups/F_360.py"


def _candidate_trees() -> list[Path]:
    found = []
    for base in [
        *sorted((ROOT / "work").glob("linux-*")),
        Path("/mnt/builds/linux"),
    ]:
        cand = base / FILE
        if cand.is_file() and "F-360" not in cand.read_text(encoding="utf-8"):
            found.append(base)
    return found


def check_patched_tree(tree: Path) -> None:
    text = (tree / FILE).read_text(encoding="utf-8")
    assert "F-360" in text
    for fn in ("static int nft_payload_offload_tcp(", "static int nft_payload_offload_udp("):
        body = text[text.index(fn):]
        body = body[:body.index("\n}\n")]
        assert "if (priv->len == sizeof(__be32)) {" in body
        assert "nft_payload_offload_mask(reg, priv->len, sizeof(__be32))" in body
        assert "NFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, ports," in body
        assert "NFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, src," in body
        assert "NFT_OFFLOAD_MATCH(FLOW_DISSECTOR_KEY_PORTS, tp, dst," in body


def _replay(base: Path, tmp_path: Path) -> None:
    dst = tmp_path / FILE
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(base / FILE, dst)
    cmd = [sys.executable, str(FIXUP), str(tmp_path)]
    subprocess.run(cmd, check=True)
    once = dst.read_bytes()
    subprocess.run(cmd, check=True)
    assert dst.read_bytes() == once
    check_patched_tree(tmp_path)


def test_f360_applies_cleanly_and_is_idempotent(tmp_path):
    trees = _candidate_trees()
    if trees:
        for base in trees:
            _replay(base, tmp_path / base.name)
        return
    env_tree = os.environ.get("KERNEL_TREE")
    cand = Path(env_tree) if env_tree else ROOT / "work/assembled/linux"
    if (cand / FILE).is_file() and "F-360" in (cand / FILE).read_text(encoding="utf-8"):
        check_patched_tree(cand)
        return
    pytest.skip("no kernel source tree available")


def test_f360_refuses_drift_without_rewriting(tmp_path):
    dst = tmp_path / FILE
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("/* upstream anchor removed */\n", encoding="utf-8")
    before = dst.read_bytes()
    res = subprocess.run([sys.executable, str(FIXUP), str(tmp_path)],
                         capture_output=True, text=True)
    assert res.returncode == 1
    assert "found 0 times (expected 1)" in res.stdout
    assert dst.read_bytes() == before


def test_f360_ci_gates_it():
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text(encoding="utf-8")
    assert setup.index('bin/kernel-fixups/F_360.py"') < setup.index(
        'tests/test_f360_nft_payload_ports.py" "$(pwd)"'
    )


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_patched_tree(target)
    test_f360_ci_gates_it()
    print("### F-360: nft_payload_offload_{tcp,udp} 4-byte port offload verified")
