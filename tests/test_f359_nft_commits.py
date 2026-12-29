"""F-359: nft.commits moves after rules, policies and sets are switched."""

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FILES = ("include/net/netns/nftables.h", "net/netfilter/nf_tables_api.c")


def test_commit_counter_is_last(tmp_path):
    trees = sorted((ROOT / "work").glob("linux-6.18.*/net/netfilter/nf_tables_api.c"))
    if not trees:
        pytest.skip("no kernel source tree available")
    base = trees[-1].parents[2]
    for rel in FILES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base / rel, tmp_path / rel)
    fixup = [sys.executable, str(ROOT / "bin/kernel-fixups/F_359.py"), str(tmp_path)]
    subprocess.run(fixup, check=True)
    once = [(tmp_path / rel).read_text() for rel in FILES]
    subprocess.run(fixup, check=True)
    assert once == [(tmp_path / rel).read_text() for rel in FILES]
    commit = once[1][once[1].index("static int nf_tables_commit("):]
    commit = commit[:commit.index("\n}\n")]
    order = [commit.index(step) for step in (
        "net->nft.gencursor = ", "nft_chain_commit_drop_policy(",
        "nft_set_commit_update(&set_update_list)", "smp_store_release(&net->nft.commits")]
    assert order == sorted(order)
    assert "smp_load_acquire(&init_net.nft.commits)" in (
        ROOT / "kernel/common/files/drivers/net/wireguard/fastpath.c").read_text()
