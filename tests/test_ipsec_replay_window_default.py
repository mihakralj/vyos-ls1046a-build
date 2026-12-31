"""VyOS tunnels get a replay window the SEC supports and reordering peers do not overrun."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
PATCHES = sorted((ROOT / "data").glob("vyos-1x-*ipsec-replay-window*.patch"))


def test_default_is_the_largest_window_the_sec_takes():
    assert len(PATCHES) == 1
    patch = PATCHES[0].read_text()
    changed = re.findall(r"(?m)^([-+]) +<defaultValue>(\d+)</defaultValue>$", patch)
    assert changed == [("-", "32"), ("+", "128")]
    driver = (ROOT / "kernel/common/files/drivers/crypto/caam/esp_sa.c").read_text()
    windows = re.search(r"switch \(p->replay_window\) \{\n\tcase (0: case .*?):\n\t\treturn 0;", driver).group(1)
    assert max(int(n) for n in re.findall(r"\d+", windows)) == 128


def test_every_expected_smoketest_value_follows():
    assert len(PATCHES) == 1
    lines = PATCHES[0].read_text().splitlines()
    old = [l for l in lines if re.match(r"-\s+f?'replay_window = 32',", l)]
    new = [l for l in lines if re.match(r"\+\s+f?'replay_window = 128',", l)]
    assert old and len(old) == len(new)
