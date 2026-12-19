import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("profile", ["default", "dhcp", "full", "vpp"])
def test_factory_ssh_requires_operator_owned_key(profile):
    config = (ROOT / f"board/vyos-config/config.boot.{profile}").read_text()
    if re.search(r"^\s*public-keys\s", config, re.M):
        pytest.fail(f"{profile} pre-enrolls an SSH key", pytrace=False)
    ssh = re.search(r"^    ssh \{\n(.*?)^    }", config, re.M | re.S)
    assert ssh is not None
    assert "disable-password-authentication" in ssh[1].split()
