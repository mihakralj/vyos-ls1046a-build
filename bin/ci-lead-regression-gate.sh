#!/bin/bash
# ci-lead-regression-gate.sh — T-OA-G1 host-side lead regression gate.
#
# Runs the fast, deterministic host checks protecting FDO's lead features
# and Milestone 1 release-contract invariants:
#   - Kernel fixup gate (bin/test-fixups.sh)
#   - G7 Track 0 Suricata/NFQUEUE guard (vyos-1x-062)
#   - G10 CEETM QoS VyOS CLI rendering (vyos-1x-061)
#   - Installer U-Boot / kdump / SGMII CDR host tests
#   - Milestone 1 gates (T-OA-A3/A4/B1/B2/B3/B4/B6/B7) & fan/harness tests
#   - Shell syntax (bash -n) and Python syntax (py_compile) across CI & scripts
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
# CI may supply an exact vyos-1x commit for this gate.

echo "=== [1/6] Kernel fixup gate ==="
python3 bin/test-fixups.sh

echo "=== [2/6] Lead feature host tests (G7 Track 0, G10 QoS CLI, SGMII CDR) ==="
python3 bin/test-g7-track0-guard.py
python3 bin/test-g10-vyos-cli.py
python3 bin/test-lynx10g-cdr.py

echo "=== [3/6] Static checks on auto-flowtable (058) and NetFlow warning (064) ==="
grep -q 'VYOS_FLOWTABLE_FDO_AUTO' data/vyos-1x-058-offload-auto-flowtable.patch
grep -q 'priority 10' data/vyos-1x-058-offload-auto-flowtable.patch
grep -q '21' data/vyos-1x-058-offload-auto-flowtable.patch
grep -q '5060' data/vyos-1x-058-offload-auto-flowtable.patch
grep -q '1723' data/vyos-1x-058-offload-auto-flowtable.patch
grep -q 'format_netflow_offload_warning' data/vyos-1x-064-netflow-offload-warning.patch
grep -q 'strongSwan 6.1.0' data/vyos-1x-065-strongswan-610-ikev1-warning.patch
grep -q 'mlkem768x25519-sha256' data/vyos-1x-066-ssh-pq-kex.patch
grep -q 'ke1_' data/vyos-1x-067-ipsec-hybrid-mlkem.patch
grep -q 'LS1046A-trixie-train' bin/ci-setup-vyos-build.sh
grep -qF "+                        xdp_api_params['mode'] = 'zero-copy'" data/vyos-1x-032-afxdp-bpf-prog.patch

echo "=== [4/6] Python syntax check on CI & board tooling ==="
python3 -m py_compile \
  bin/ci-verify-iso-manifest.py \
  bin/ci_vpn_packages.py \
  bin/qualify-iso.py \
  board/scripts/fdo-ipfix-exporter.py \
  data/vyos-1x-files/python/vyos/fdo_inspection_guard.py \
  data/vyos-1x-files/python/vyos/frontier_capability.py \
  data/vyos-1x-files/python/vyos/headscale.py \
  data/vyos-1x-files/python/vyos/tailscale.py \
  data/vyos-1x-files/python/vyos/wgfp.py \
  data/vyos-1x-files/src/conf_mode/vpn_headscale.py \
  data/vyos-1x-files/src/conf_mode/vpn_tailscale.py \
  data/vyos-1x-files/src/op_mode/headscale.py \
  data/vyos-1x-files/src/op_mode/tailscale.py

echo "=== [5/6] Shell syntax check on CI pipeline scripts ==="
for sh in \
  bin/ci-install-deps.sh \
  bin/ci-install-verify-tools.sh \
  bin/assemble-sources.sh \
  bin/prepare-sonar-workspace.sh \
  bin/verify-assembled.sh \
  bin/ci-setup-vyos1x.sh \
  bin/ci-build-packages.sh \
  bin/ci-build-accel-ppp.sh \
  bin/ci-build-oot-kmods.sh \
  bin/ci-build-strongswan.sh \
  bin/ci-build-vpp.sh \
  bin/ci-check-required-packages.sh \
  bin/ci-pick-packages.sh \
  bin/ci-build-iso.sh \
  bin/ci-lead-regression-gate.sh \
  kernel/common/scripts/sync-kernel-version.sh; do
  bash -n "$sh"
done

echo "=== [6/6] Host pytest suite (Milestone 1 gates, fan config, harness) ==="
pytest -p pytester -q --noconftest \
  tests/test_milestone1_gates.py \
  tests/test_vpn_packages.py \
  tests/vpn_headscale.py \
  tests/vpn_tailscale.py \
  tests/test_vpn_commands.py \
  tests/wgfp_cli.py \
  tests/wireguard_fastpath_rx.py \
  tests/wgfp_p6.py \
  tests/wgfp_flow_teardown.py \
  tests/test_wgfp_fastpath_audit.py \
  tests/test_fdo_fastpath_holdoffs.py \
  tests/fan_configuration.py \
  tests/show_hardware_fan.py \
  tests/vpp_fdo_mutex.py \
  tests/vpp_dpaa_mtu.py \
  tests/vpp_2610_packaging.py \
  tests/wireguard_psk_policy.py \
  tests/test_crypto_inventory.py \
  tests/fman_port_recover_offset.py \
  tests/fdo_check_klog.py \
  tests/test_board_layering.py \
  tests/test_capability_schema.py \
  tests/test_kernel_resolver.py \
  tests/test_vyview_readonly_contract.py \
  tests/fdo_fragment_policy.py \
  tests/test_p0_6_alloc_fault_model.py \
  tests/test_ipsec_p2g_vti_pcpu.py \
  tests/test_t_oa_d4_wgfp_wedge_guard.py \
  tests/test_w3_1_dscp_pcp.py \
  tests/test_w3_2_qinq.py \
  tests/test_w3_3_tunnels.py \
  tests/test_w3_4_pppoe_bridge.py \
  tests/test_w3_5_multicast.py
pytest -p pytester -q --noconftest \
  tests/_harness_tests.py \
  -k "not test_dhcp_options_preserve_authoritative_isolated_server"

echo "=== T-OA-G1 host lead regression gate PASSED ==="
