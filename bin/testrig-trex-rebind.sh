#!/usr/bin/env bash
# testrig-trex-rebind.sh — safely return generator X710 NICs from DPDK/TRex (vfio-pci)
# back to kernel i40e, perform a mandatory X710 global reset (globr) to clear DPDK's
# corrupted GLQF_HASH_INSET RSS hash state, restore root-ns and netns n106 networking,
# and re-apply generator tuning.
#
# Usage: bin/testrig-trex-rebind.sh [gen1|gen2|both]   (default: both)
# Env:   X710_PCIS="0000:01:00.0 0000:01:00.1"  SKIP_RSS_CHECK=0|1
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/testrig-env.sh"
rig_require GEN1 GEN2

TARGET=${1:-both}
case "$TARGET" in
  gen1|dell1) HOSTS=("$GEN1") ;;
  gen2|dell2) HOSTS=("$GEN2") ;;
  both)       HOSTS=("$GEN1" "$GEN2") ;;
  *) echo "Usage: $0 [gen1|gen2|both]" >&2; exit 2 ;;
esac

X710_PCIS=${X710_PCIS:-"0000:01:00.0 0000:01:00.1"}
SSHO=(-o BatchMode=yes -o ConnectTimeout=8)
[ -z "$RIG_KEY" ] || SSHO+=(-i "$RIG_KEY")

for h in "${HOSTS[@]}"; do
  echo "=== rebind + globr: $h ==="
  ssh "${SSHO[@]}" "$h" "sudo bash -s -- '$X710_PCIS'" <<'EOS'
set -euo pipefail
pcis=$1
pkill -x _t-rex-64 2>/dev/null || true
sleep 1
if [ -x /opt/trex/dpdk_nic_bind.py ]; then
  python3 /opt/trex/dpdk_nic_bind.py -b i40e $pcis
else
  for p in $pcis; do
    [ -e "/sys/bus/pci/drivers/vfio-pci/$p" ] && echo "$p" > /sys/bus/pci/drivers/vfio-pci/unbind || true
    [ -e "/sys/bus/pci/drivers/i40e/$p" ] || echo "$p" > /sys/bus/pci/drivers/i40e/bind
  done
fi
sleep 2

# Mandatory X710 global reset: DPDK/TRex leaves GLQF_HASH_INSET corrupted on untagged IPv4,
# spraying single flows across all 8 RX queues (reordering + SACK collapse) even after rebind.
first_pci=${pcis%% *}
cmd="/sys/kernel/debug/i40e/$first_pci/command"
if [ ! -e "$cmd" ]; then
  echo "ERROR: $cmd missing; cannot issue X710 globr reset" >&2
  exit 1
fi
t_mark=$(dmesg | tail -n 1 | sed -n 's/^\[\s*\([0-9.]*\)\].*/\1/p')
echo globr > "$cmd"
sleep 4

if dmesg | awk -v m="${t_mark:-0}" '/i40e.*(eeprom check failed|capability discovery failed)/{
  ts = $0; sub(/^\[[ ]*/, "", ts); sub(/\].*/, "", ts)
  if (ts + 0 > m + 0) { print; bad = 1 }
} END{ exit bad+0 }'; then
  :
else
  echo "ERROR: i40e failed to recover from globr (eeprom/capability -EIO); reboot this generator to restore clean X710 state" >&2
  exit 1
fi

nmcli con up lab-185-p1 >/dev/null 2>&1 || true
nmcli con up lab-185-vlan >/dev/null 2>&1 || true
[ -x /usr/local/sbin/lab-n106-setup ] && /usr/local/sbin/lab-n106-setup >/dev/null 2>&1 || true
systemctl restart lab-n106-iperf3 lab-n106-iperf2 2>/dev/null || true
for dev in enp1s0f0np0; do
  ip link show "$dev" >/dev/null 2>&1 || continue
  tc qdisc replace dev "$dev" root fq 2>/dev/null || true
  /usr/sbin/ethtool --set-priv-flags "$dev" disable-fw-lldp on 2>/dev/null || true
done
if ip netns list | grep -qw n106; then
  ip netns exec n106 tc qdisc replace dev enp1s0f1np1 root fq 2>/dev/null || true
  ip netns exec n106 /usr/sbin/ethtool --set-priv-flags enp1s0f1np1 disable-fw-lldp on 2>/dev/null || true
fi
EOS
done

"$HERE/testrig-gen-tune.sh" apply
if [ "${SKIP_RSS_CHECK:-0}" != 1 ]; then
  "$HERE/testrig-gen-tune.sh" rss-check
fi
