#!/usr/bin/env bash
# testrig-dual-trex-ladder.sh KIND FLOWS...: flow-admission ladder with one TRex port per generator, timed on the DUT
# (bin/trex/dual_trex_ladder.py). Run on gen2 from the deployed testrig dir (~/testrig, with trex/ beside it).
#   KIND fdo:    X710 p0 (0000:01:00.0) of gen1 -> FDO_DUT eth3, p0 of gen2 -> eth4 (legacy alias: ask2)
#   KIND vendor: X710 p1 (0000:01:00.1) of gen1 -> VENDOR_DUT eth3, p1 of gen2 -> eth4 (the n106 ports)
# Both functions of each X710 share an IOMMU group, so both go to vfio-pci; every other rig use of the X710s stops
# until the exit trap returns them to i40e (bin/testrig-trex-rebind.sh both). Env: REPS (1), output dir RIG_OUT.
# Example: REPS=3 bin/testrig-dual-trex-ladder.sh fdo 2048 16384
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/testrig-env.sh"
rig_require GEN1
KIND=${1:?usage: $0 fdo|vendor FLOWS...}; shift
case $KIND in fdo|ask2) KIND=fdo; PCI=0000:01:00.0 ;; vendor) PCI=0000:01:00.1 ;; *) echo "KIND must be fdo or vendor" >&2; exit 2 ;; esac
[ $# -ge 1 ] || { echo "usage: $0 fdo|vendor FLOWS..." >&2; exit 2; }
DUT=$(rig_dut "$KIND")
OUT=$RIG_OUT/dual-ladder-$KIND-$(date -u +%Y%m%d-%H%M).txt
mkdir -p "$RIG_OUT"
# shellcheck disable=SC2206  # RIG_SSHK is "-i KEY" or empty, split on purpose
G1=(ssh -o BatchMode=yes -o ConnectTimeout=10 $RIG_SSHK "$GEN1")

teardown(){
  trap - EXIT INT TERM HUP
  "${G1[@]}" "sudo pkill -x _t-rex-64 || true" < /dev/null || true
  sudo pkill -x _t-rex-64 || true
  sleep 1
  "$HERE/testrig-trex-rebind.sh" both 2>&1 | tee -a "$OUT" || true
}
trap teardown EXIT INT TERM HUP

cfg(){ # gen_ip dut_ip: TRex config for one real port plus a dummy
  printf -- '- version: 2\n  interfaces: ["%s", "dummy"]\n  port_info:\n    - ip: %s\n      default_gw: %s\n    - ip: 10.99.254.1\n      default_gw: 10.99.254.2\n  platform:\n    master_thread_id: 0\n    latency_thread_id: 1\n    dual_if:\n      - socket: 0\n        threads: [2, 3]\n' "$PCI" "$1" "$2"
}
# Stop rig services on the ports, move the n106 port back to the root namespace, bind both functions, start TRex.
PREP="sudo pkill -x pppoe-server || true; sudo systemctl stop lab-n106-iperf3 lab-n106-iperf2 2>/dev/null || true
sudo ip -n $VENDOR_NS link set $GEN_IF_NS netns 1 2>/dev/null || true; sudo modprobe vfio-pci
sudo python3 /opt/trex/dpdk_nic_bind.py --force -b vfio-pci 0000:01:00.0 0000:01:00.1
cd /opt/trex && sudo setsid -f ./t-rex-64 -i --cfg /tmp/trex_ladder.yaml --no-scapy-server </dev/null >/tmp/trex-ladder.log 2>&1"
cfg 10.99.1.112 10.99.1.185 | "${G1[@]}" 'cat > /tmp/trex_ladder.yaml'
cfg 10.99.2.113 10.99.2.185 > /tmp/trex_ladder.yaml
"${G1[@]}" "$PREP" < /dev/null
bash -c "$PREP"
for h in g1 g2; do   # TRex RPC port up
  for _ in $(seq 30); do
    if [ $h = g1 ]; then "${G1[@]}" 'ss -ltn | grep -q :4501' < /dev/null && break; else ss -ltn | grep -q :4501 && break; fi
    sleep 1
  done
done
python3 "$HERE/trex/dual_trex_ladder.py" --s1 "${GEN1#*@}" --s2 127.0.0.1 --dut "$DUT" --kind "$KIND" \
  --key "$RIG_KEY" --reps "${REPS:-1}" "$@" 2>&1 | grep --line-buffered -v -e CryptographyDeprecationWarning -e TripleDES | tee -a "$OUT"
