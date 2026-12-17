"""A DPAA1 port in VPP refuses an MTU it cannot receive: runs the helper that patch 069 adds."""
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
PATCH = next(p for d in ('../data', '.') for p in (Path(__file__).parent / d).glob('vyos-1x-069-*.patch'))


@pytest.mark.parametrize('driver, mtu, data_size, refused', [
    ('fsl_dpa', '1500', '2048', False),
    ('fsl_dpa', '1766', '2048', False),  # 1792-byte frame, the limit the kernel reports on attach
    ('fsl_dpa', '1767', '2048', True),
    ('fsl_dpa', '3000', 2048, True),
    ('fsl_dpa', '3000', '3584', False),
    ('mlx5_core', '9000', '2048', False),
])
def test_limit_follows_the_buffer_size(driver, mtu, data_size, refused):
    added = '\n'.join(l[1:] for l in PATCH.read_text().splitlines() if l.startswith('+') and not l.startswith('+++'))
    body = re.search(r'^def verify_vpp_xdp_mtu.*?(?=^\S(?!ef verify_vpp_xdp))', added + '\nend', re.M | re.S).group(0)
    scope = {'_vpp_iface_driver': lambda iface: driver, 'ConfigError': ValueError}
    exec(body, scope)
    if refused:
        with pytest.raises(ValueError, match='exceeds the maximum'):
            scope['verify_vpp_xdp_mtu']('eth3', mtu, data_size)
    else:
        scope['verify_vpp_xdp_mtu']('eth3', mtu, data_size)


def test_both_commit_paths_call_it():
    sections = PATCH.read_text().split('diff --git ')
    for script in ('src/conf_mode/vpp.py', 'src/conf_mode/interfaces_ethernet.py'):
        section = next(s for s in sections if s.startswith(f'a/{script}'))
        assert re.search(r'^\+ +verify_vpp_xdp_mtu\(', section, re.M)
