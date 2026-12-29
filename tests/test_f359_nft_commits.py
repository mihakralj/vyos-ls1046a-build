"""F-359: nft.commits moves after rules, policies, sets and owner releases."""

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
FILES = ("include/net/netns/nftables.h", "net/netfilter/nf_tables_api.c")

TREES = sorted(
    p.parents[2]
    for p in (ROOT / "work").glob("linux-*/net/netfilter/nf_tables_api.c")
    if "F-359" not in p.read_text()
)


def check_patched_tree(tree: Path) -> None:
    hdr = (tree / FILES[0]).read_text()
    api = (tree / FILES[1]).read_text()
    assert "unsigned int\t\tcommits;\t/* F-359:" in hdr
    commit = api[api.index("static int nf_tables_commit("):]
    commit = commit[:commit.index("\n}\n")]
    done = commit.index("smp_store_release(&net->nft.commits")
    for step in ("net->nft.gencursor = ", "nft_chain_commit_drop_policy(",
                 "nft_unregister_flowtable_net_hooks(", "nft_set_commit_update(&"):
        assert commit.rindex(step) < done, step
    urelease = api[api.index("static int nft_rcv_nl_event("):]
    urelease = urelease[:urelease.index("\n}\n")]
    assert (urelease.index("__nft_release_table(")
            < urelease.index("smp_store_release(&net->nft.commits")
            < urelease.index("nft_gc_seq_end("))


def replay(base: Path, tmp_path: Path) -> None:
    for rel in FILES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base / rel, tmp_path / rel)
    fixup = [sys.executable, str(ROOT / "bin/kernel-fixups/F_359.py"), str(tmp_path)]
    subprocess.run(fixup, check=True)
    once = [(tmp_path / rel).read_text() for rel in FILES]
    subprocess.run(fixup, check=True)
    assert once == [(tmp_path / rel).read_text() for rel in FILES]
    check_patched_tree(tmp_path)


def test_commit_counter_is_last(tmp_path):
    if TREES:
        for base in TREES:
            replay(base, tmp_path / base.name)
        return
    env_tree = os.environ.get("KERNEL_TREE")
    cand = Path(env_tree) if env_tree else ROOT / "work/assembled/linux"
    if (cand / FILES[1]).is_file() and "F-359" in (cand / FILES[1]).read_text():
        check_patched_tree(cand)
        return
    pytest.skip("no kernel source tree available")


def test_wireguard_polls_the_counter_and_ci_gates_it():
    assert "smp_load_acquire(&init_net.nft.commits)" in (
        ROOT / "kernel/common/files/drivers/net/wireguard/fastpath.c").read_text()
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    assert setup.index('bin/kernel-fixups/F_359.py"') < setup.index(
        'tests/test_f359_nft_commits.py" "$(pwd)"')


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_patched_tree(target)
    test_wireguard_polls_the_counter_and_ci_gates_it()
    print("### F-359: nftables commit & owner-release counter verified")
