#!/usr/bin/env python3
"""Host gate for F-353 (passive dpaa per-cause drop counters in sysfs).

  - CLI gate against an already-staged tree: ``python3 tests/test_f353_dpaa_counters.py <kernel-tree>``
  - pytest: stages the three touched files from the base tree (KERNEL_TREE or
    work/assembled/linux) into tmp_path, applies F_353 twice and checks the
    generated sources and the CI registration.
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None
ROOT = Path(__file__).resolve().parents[1]
FIXUP = ROOT / "bin/kernel-fixups/F_353.py"
FILES = (
    "drivers/net/ethernet/freescale/fman/fman_port.c",
    "drivers/net/ethernet/freescale/fman/fman_port.h",
    "drivers/net/ethernet/freescale/dpaa/dpaa_eth_sysfs.c",
)
# Every key the collector maps (board/scripts/frontier-telemetry.py).
KEYS = (
    "fmbm_rstc_en", "fmbm_rfrc", "fmbm_rbfc", "fmbm_rlfc", "fmbm_rffc",
    "fmbm_rfdc", "fmbm_rfldec", "fmbm_rodc", "fmbm_tstc_en", "fmbm_tfrc",
    "fmbm_tfdc", "fmbm_tfledc", "fmbm_tfufdc", "rx_err_dme", "rx_err_fpe",
    "rx_err_fse", "rx_err_phe", "ern_cg_tdrop", "ern_wred", "ern_err_cond",
    "ern_early_window", "ern_late_window", "ern_fq_tdrop", "ern_fq_retired",
    "ern_orp_zero",
)


def _body(text: str, signature: str) -> str:
    assert signature in text, f"missing {signature!r}"
    return text.split(signature, 1)[1].split("\n}\n", 1)[0]


def check_generated_sources(root: Path) -> None:
    port_c = (root / FILES[0]).read_text()
    port_h = (root / FILES[1]).read_text()
    sysfs = (root / FILES[2]).read_text()

    struct = port_h.split("struct fman_port_bmi_stats {", 1)[1].split("};", 1)[0]
    assert "bool rx_stats_en;" in struct and "bool tx_stats_en;" in struct

    getter = _body(port_c, "int fman_port_get_bmi_stats(struct fman_port *port,")
    assert "out->rx_stats_en = !!(ioread32be(&rx->fmbm_rstc) & FMBM_RSTC_EN);" in getter
    assert "out->tx_stats_en = !!(ioread32be(&tx->fmbm_tstc) & FMBM_RSTC_EN);" in getter
    assert "iowrite" not in getter

    show = _body(sysfs, "static ssize_t dpaa_eth_show_counters(struct device *dev,")
    code = re.sub(r"/\*.*?\*/", "", show, flags=re.S)
    # Passive: no register write, no QMan command, no driver state reset.
    for banned in ("iowrite", "qman_", "cgr_data", "congested", "memset(&priv",
                   "spin_lock", "mutex_lock"):
        assert banned not in code, banned
    assert not re.search(r"\b(priv|pc|mac_dev)->[\w.\[\]]+\s*=[^=]", code), \
        "show() must not store into driver state"
    assert "fman_port_get_bmi_stats(mac_dev->port[RX], &rx)" in code
    assert "fman_port_get_bmi_stats(mac_dev->port[TX], &tx)" in code
    assert "for_each_possible_cpu(cpu)" in code
    for key in KEYS:
        assert f'"{key}"' in code, key
    attrs = sysfs.split("static struct device_attribute dpaa_eth_attrs[] = {", 1)[1]
    assert "__ATTR(dpaa_counters, 0444, dpaa_eth_show_counters, NULL)," in attrs.split("};", 1)[0]


def check_registration() -> None:
    setup = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    assert setup.index('kernel-fixups/F_352.py"') < setup.index('kernel-fixups/F_353.py"')
    assert 'tests/test_f353_dpaa_counters.py" "$(pwd)"' in setup
    manifest = json.loads((ROOT / "bin/kernel-fixups/manifest.json").read_text())
    assert "F_353.py" in json.dumps(manifest)


def _load_fixup():
    spec = importlib.util.spec_from_file_location("f_353", FIXUP)
    assert spec and spec.loader, f"fixup missing: {FIXUP}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_fixup_generates_passive_sysfs_export(tmp_path):
    from test_f344_sec_policer import _base_tree

    base = _base_tree()
    for rel in FILES:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((base / rel).read_text())
    fixup = _load_fixup()
    fixup.apply(tmp_path)
    first = {rel: (tmp_path / rel).read_text() for rel in FILES}
    fixup.apply(tmp_path)
    assert first == {rel: (tmp_path / rel).read_text() for rel in FILES}, "not idempotent"
    check_generated_sources(tmp_path)


def test_fixup_refuses_partial_application(tmp_path):
    from test_f344_sec_policer import _base_tree

    base = _base_tree()
    for rel in FILES:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((base / rel).read_text())
    hdr = tmp_path / FILES[1]
    hdr.write_text(hdr.read_text() + "\n/* F-353 */\n")
    with pytest.raises(ValueError, match="partial"):
        _load_fixup().apply(tmp_path)


def test_fixup_is_registered_in_ci():
    check_registration()


if __name__ == "__main__":
    tree = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    check_generated_sources(tree)
    check_registration()
    print("### F-353: passive dpaa_counters sysfs export verified")
