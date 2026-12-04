"""Host regression test for F-334 (IPv4 IP options & IPv6 Hop-by-Hop soft-parser punt)."""

import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
CTL_XML = ROOT / "specs/reference/ask2-sp/ctl_punt.xml"


def _pcd_c(ktree: Path | None = None) -> Path:
    base = ktree or Path(os.environ.get("KSRC", ROOT / "work/linux-6.18.62"))
    return base / "drivers/net/ethernet/freescale/fman/fman_pcd.c"


def test_ctl_punt_xml_has_ip_options_and_hbh():
    xml = CTL_XML.read_text()
    assert "ipv4.hlen != 5" in xml
    assert "ipv6.nexthdr == 0" in xml


def test_fman_pcd_punt_code_has_ip_options_and_hbh(ktree: Path | None = None):
    src = _pcd_c(ktree).read_text()
    m = re.search(
        r"static const u32 fman_pcd_punt_code\[\]\s*=\s*\{([\s\S]*?)\};",
        src,
    )
    assert m, "fman_pcd_punt_code[] not found"
    words = [int(w, 16) for w in re.findall(r"0x([0-9a-fA-F]+)", m.group(1))]
    assert len(words) == 34, f"expected 34 words (134B+pad), got {len(words)}"
    # Must stay strictly below F-323 parser arena at 0x100 (0x040 + 34*4 = 0x0C8 < 0x100)
    assert 0x040 + len(words) * 4 <= 0x100
    # Verify exact fmc --sp_only -t 0x20 words for ipv4.hlen != 5 (8386 5040 0005)
    # and ipv6.nexthdr == 0 (9b8e 4058 0000)
    raw = b"".join(w.to_bytes(4, "big") for w in words)
    assert bytes.fromhex("0000838650400005") in raw, "missing ipv4.hlen != 5 check"
    assert bytes.fromhex("00009b8e40580000") in raw, "missing ipv6.nexthdr == 0 check"
    # Verify IPv6 label updated from 0x047 to 0x04b
    assert re.search(
        r"\{\s*FMAN_PCD_PUNT_TTL,\s*6,\s*0x04b\s*\}",
        src,
        re.IGNORECASE,
    ), "IPv6 punt label must be 0x04b"


if __name__ == "__main__":
    ktree = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    test_ctl_punt_xml_has_ip_options_and_hbh()
    test_fman_pcd_punt_code_has_ip_options_and_hbh(ktree)
    print("PASS test_ctl_punt_ip_opts (2/2)")
