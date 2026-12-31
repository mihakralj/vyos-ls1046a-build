"""Host test: outbound IPsec must refuse IPv6 flows the LAN MAC can feed oversize packets."""

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
FDO = Path(__file__).resolve().parents[1] / "kernel/fdo/oot-modules/fdo"

# LAN MTU, physical port MTU, route MTU, outer v6, inner v6, refused
CASES = (
    (1400, 1400, 1426, 0, 1, True),    # the MAC still admits 1508 B
    (1400, 1400, 1426, 1, 0, True),
    (1500, 1500, 1426, 0, 1, True),
    (1500, 1500, 1508, 0, 1, False),   # nothing the MAC admits is oversize
    (1400, 1600, 1604, 0, 1, True),    # VLAN on a larger port
    (1400, 1400, 1426, 0, 0, False),   # inner IPv4 is correct in hardware
    (1500, 1500, 1426, 0, 0, False),
    (1800, 1800, 1700, 0, 0, True),    # over the SEC buffer bound
)


def test_ipv6_guard_uses_what_the_mac_admits(tmp_path):
    flow = (FDO / "fdo_flow_offload.c").read_text()
    guard = re.search(r"if \((!max_in_mtu \|\|[\s\S]*?emtu == 0xffff)\) \{", flow).group(1)
    helper = re.search(r"(?m)^unsigned int fdo_tnl_rx_max_ip\([\s\S]*?\n\}\n",
                       (FDO / "fdo_tunnel.c").read_text()).group(0)
    checks = "".join(
        f"assert(refused({log}, {phys}, {emtu}, {nh}, {v6}) == {int(want)});\n"
        for log, phys, emtu, nh, v6, want in CASES)
    (tmp_path / "t.c").write_text(f"""
#include <assert.h>
#include <stdbool.h>
#define ETH_DATA_LEN 1500
#define VLAN_HLEN 4
#define FDO_IPSEC_MIN_MTU 1280U
#define max(a, b) ((a) > (b) ? (a) : (b))
#define max_t(t, a, b) ((t)(a) > (t)(b) ? (t)(a) : (t)(b))
{helper}
static bool refused(unsigned int log_mtu, unsigned int phys_mtu, unsigned int emtu, bool nh_v6, bool is_v6)
{{
	unsigned int max_in_mtu = 1778;
	return {guard};
}}
int main(void) {{ {checks} return 0; }}
""")
    subprocess.run(["cc", "-std=gnu11", str(tmp_path / "t.c"), "-o", str(tmp_path / "t")], check=True)
    subprocess.run([str(tmp_path / "t")], check=True, timeout=15)
