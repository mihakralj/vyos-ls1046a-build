import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FACTORY_PUBLIC_KEY = (
    "AAAAC3NzaC1lZDI1NTE5AAAAIBTFXhL3cM7V4TqClTrl2AEI80Jcv6Fuyimm++VyOS++"
)


@pytest.mark.parametrize("profile", ["default", "dhcp", "full", "vpp"])
def test_factory_ssh_enrolls_vanity_key(profile):
    config = (ROOT / f"board/vyos-config/config.boot.{profile}").read_text()
    key = re.search(
        r'^\s*public-keys\s+"?vanityssh@vyos"?\s*\{(.*?)^\s*\}',
        config,
        re.M | re.S,
    )
    assert key is not None
    assert re.search(rf'^\s*key\s+"?{re.escape(FACTORY_PUBLIC_KEY)}"?\s*$', key[1], re.M)
    assert re.search(r'^\s*type\s+"?ssh-ed25519"?\s*$', key[1], re.M)
    ssh = re.search(r"^    ssh \{\n(.*?)^    }", config, re.M | re.S)
    assert ssh is not None
    assert "disable-password-authentication" in ssh[1].split()
