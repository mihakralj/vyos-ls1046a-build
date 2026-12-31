"""Host test: inbound IPsec stays in software if a decrypted packet can exceed the LAN MTU."""

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
FDO = Path(__file__).resolve().parents[1] / "kernel/fdo/oot-modules/fdo"

# WAN MTU, LAN MTU (0: unknown), worst-case ESP overhead, refused
CASES = (
    (1500, 1500, 57, False),    # AES-GCM over IPv4, the normal case
    (1500, 1500, 105, False),   # AES-CBC, SHA-512, IPv6 outer, NAT-T
    (1500, 1480, 57, True),     # as before: LAN MTU below the WAN MTU
    (1400, 1400, 57, True),     # the MAC still admits a 1508 B ESP packet
    (1400, 1450, 57, True),
    (1400, 1500, 57, False),
    (1600, 1600, 57, False),
    (1400, 0, 57, False),
)


def test_guard_counts_what_the_wan_mac_admits(tmp_path):
    flow = (FDO / "fdo_flow_offload.c").read_text()
    guard = re.search(r"if \((key\.in_xfrm_id && emtu &&[\s\S]*?)\) \{", flow).group(1)
    functions = [re.search(rf"(?m)^unsigned int {name}\([\s\S]*?\n\}}\n", (FDO / source).read_text()).group()
                 for name, source in (("fdo_tnl_rx_max_ip", "fdo_tunnel.c"), ("fdo_xfrm_in_max_ip", "fdo_xfrm.c"))]
    checks = "".join(f"assert(refused({wan}, {lan}, {oh}) == {int(want)});\n" for wan, lan, oh, want in CASES)
    (tmp_path / "t.c").write_text(f"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef uint64_t u64;
#define U32_MAX UINT32_MAX
#define ETH_DATA_LEN 1500
#define VLAN_HLEN 4
#define max_t(t, a, b) ((t)(a) > (t)(b) ? (t)(a) : (t)(b))
#define spin_lock_bh(l) ((void)0)
#define spin_unlock_bh(l) ((void)0)
struct fdo_xfrm_sa {{ uint16_t esp_oh; }} sa;
static struct fdo_xfrm_sa *fdo_xfrm_find(u64 id) {{ return id == 7 ? &sa : NULL; }}
{"".join(functions)}
static bool refused(unsigned int in_mtu, unsigned int emtu, unsigned int oh)
{{
	struct {{ u64 in_xfrm_id; }} key = {{ 7 }};

	sa.esp_oh = oh;
	return {guard};
}}
int main(void)
{{
	{checks}
	/* Never below what a real SA can deliver: AES-CBC pads 0 to 15 bytes, GCM 0 to 3. */
	sa.esp_oh = 20 + 8 + 16 + 16 + 1 + 16;
	assert(fdo_xfrm_in_max_ip(7, 1400) >= 1508 - (20 + 8 + 16 + 2 + 16));
	sa.esp_oh = 20 + 8 + 8 + 4 + 1 + 16;
	assert(fdo_xfrm_in_max_ip(7, 1400) >= 1508 - (20 + 8 + 8 + 2 + 16));
	assert(fdo_xfrm_in_max_ip(8, 1500) == U32_MAX);	/* deleted SA: refuse */
	return 0;
}}
""")
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", str(tmp_path / "t.c"), "-o", str(tmp_path / "t")],
                   check=True)
    subprocess.run([str(tmp_path / "t")], check=True, timeout=15)
