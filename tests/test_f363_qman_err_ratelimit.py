"""F-363: the QMan error details must be rate-limited, the ECC details must not."""

import subprocess
import sys
from pathlib import Path

try:
    import pytest
    pytestmark = pytest.mark.host
except ImportError:
    pytest = None

ROOT = Path(__file__).resolve().parents[1]
FILE = Path("drivers/soc/fsl/qbman/qman_ccsr.c")
FIXUP = ROOT / "bin/kernel-fixups/F_363.py"
SAMPLE = """static void log_additional_error_info(struct device *dev, u32 isr_val,
""" + 2 * """\t\t\tdev_warn(dev, "ErrInt: %s id %d\\n",
\t\t\tdev_warn(dev, "ErrInt: ecir.fqid 0x%x\\n",
\t\t\tdev_warn(dev, "ErrInt: EADR Memory: %s, 0x%x\\n",
"""


def check_patched_tree(tree: Path) -> None:
    text = (tree / FILE).read_text(encoding="utf-8")
    for line in ("%s id %d", "ecir.fqid 0x%x"):
        assert text.count(f'dev_warn_ratelimited(dev, "ErrInt: {line}\\n"') == 2, line
        assert f'dev_warn(dev, "ErrInt: {line}\\n"' not in text, line
    assert text.count('dev_warn(dev, "ErrInt: EADR Memory') == 2


def _tree(tmp_path, text):
    dst = tmp_path / FILE
    dst.parent.mkdir(parents=True)
    dst.write_text(text)
    return dst


def test_f363_applies_once(tmp_path):
    dst = _tree(tmp_path, SAMPLE)
    cmd = [sys.executable, str(FIXUP), str(tmp_path)]
    subprocess.run(cmd, check=True)
    once = dst.read_bytes()
    subprocess.run(cmd, check=True)
    assert dst.read_bytes() == once
    check_patched_tree(tmp_path)


def test_f363_refuses_drift_without_rewriting(tmp_path):
    drifted = SAMPLE.replace("ecir.fqid", "fqid", 1)
    dst = _tree(tmp_path, drifted)
    run = subprocess.run([sys.executable, str(FIXUP), str(tmp_path)], capture_output=True, text=True)
    assert run.returncode != 0 and "FATAL" in run.stderr
    assert dst.read_text() == drifted


if __name__ == "__main__":
    check_patched_tree(Path(sys.argv[1]))
    print("F-363 QMan error rate limit PASS")
