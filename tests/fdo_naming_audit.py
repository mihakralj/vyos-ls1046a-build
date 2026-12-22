#!/usr/bin/env python3
"""Tracked-repository FDO naming audit (CLI and @pytest.mark.host gate).

Scans `git ls-files` (skipping binary files and explicitly exempt/historical
paths), filters ordinary English words and non-ASK mask/task substrings,
classifies every remaining `ask` / `ASK2` token into explicit categories,
and fails on any UNCLASSIFIED hit.

Usage:
    python3 tests/fdo_naming_audit.py [--phase N] [--verbose] [--json]

With no --phase (or --phase 5 / FDO_AUDIT_PHASE=5), strict mode is enforced and
all unclassified hits fail (which must fail on the pre-rename tree in Phase 0).
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import pytest

pytestmark = pytest.mark.host

REPO_ROOT = Path(__file__).resolve().parents[1]

# Paths skipped completely (historical evidence, frozen patches, NXP/Mono
# imports, and unrelated upstream migrations).
EXEMPT_PREFIXES: Tuple[str, ...] = (
    "plans/archive/",
    "docs/superpowers/",
    "decomp/",
    "kernel/ask/patches/",
    "kernel/common/patches/",
    "specs/reference/nxp-ask-fmc/",
    "tests/askd_agent/",
    "tests/golden/",
)

EXEMPT_EXACT: frozenset[str] = frozenset({
    "REVIEW-vyos-customizations-2026-10-16.md",
    "benchmarks.md",
    "tests/abi_snapshot.py",
    "tests/dpa_startup.py",
    "tests/profile_isp.py",
    "tests/mwifiex_rx_dut.py",
    "kernel/common/scripts/build-ask-modules.sh",
    "kernel/common/scripts/build-ask-iptables.sh",
    "kernel/common/scripts/build-ask-ppp.sh",
    "kernel/common/scripts/build-kernel.sh",
    "kernel/common/scripts/run-pipeline.sh",
    "kernel/common/scripts/apply-to-tree.sh",
    "kernel/common/scripts/diff-vyos-config.sh",
    "version-nxp.json",
    "data/vyos-1x-files/src/migration-scripts/interfaces/36-to-37",
    "data/vyos-1x-files/src/migration-scripts/interfaces/37-to-38",
    "data/vyos-1x-006-install-image-reserve-gap.patch",
    "data/vyos-1x-007-prefer-emmc-default.patch",
    "data/vyos-1x-039-offload-ask-to-family-migration.patch",
    # Self-referential contract / audit / rename plan definitions
    "tests/fdo_namespace_contract.py",
    "tests/fdo_naming_audit.py",
    "plans/FDO-RENAMING-PLAN.md",
})

EXEMPT_GLOBS: Tuple[str, ...] = (
    "tests/flowtable_*.py",
    "tests/_flowtable_*.py",
    "tests/ipsec_*.py",
)

# tests/ask_orch/ is exempt except for FDO wiring checks in lab.py and pytest_plugin.py.
ASK_ORCH_FDO_WIRING_FILES: frozenset[str] = frozenset({
    "tests/ask_orch/lab.py",
    "tests/ask_orch/pytest_plugin.py",
})

TOKEN_RE = re.compile(r"\b[A-Za-z0-9_]*ask[A-Za-z0-9_]*\b", re.IGNORECASE)
NON_ASK_SUBSTR_RE = re.compile(r"(?:task|mask|flask|cask|bask|hask|askpass|haskatex|unask)", re.IGNORECASE)
PROSE_ASK_ENGLISH = frozenset({"ask", "asks", "asked", "asking"})
CODE_ASK_CONTEXT_RE = re.compile(
    r"(?:--family\s+ask\b|/sys/module/ask\b|\bask\.ko\b|\bask\.conf\b|\bask\.yaml\b"
    r"|\bask\.[A-Za-z0-9_]+=|\bname:\s*ask\b|\bvalue:\s*ask\b|linux/ask/ask\.h"
    r"|\boffload\s+ask\b|['\"]ask['\"])",
    re.IGNORECASE,
)

# --- Explicit classification matchers ---

NXP_MONO_TOKENS = frozenset({
    "ask_flowtable", "nxp_ask", "nxpask", "ask_proc_root", "ask_regen_abi_snapshot",
    "ask_orch", "askd_agent", "libask_fci", "ask_cdx_flowtable",
    "ask_ucode_package_number", "ask_conntrack_fix", "ask_modules_load",
    "ask_kmemleak_filter", "ask_mwifiex_rx_test", "ask_ls1046a",
    "ask_ipsec_inbound", "ask_dnat_test", "ask_snat_test", "ask_double_nat_test",
    "ask_tcp_snat_test", "ask_nat6", "ask_poc6", "ask_jumbo_nat", "ask_vlan_nat",
    "ask_recovery_observe", "ask_recovery_ndp", "ask_mcast_tcpdump",
    "ask_mcast_silence_", "ask_mc_quiet", "ask_mc_cpu", "ask_mroute",
    "ask_mroute_", "ask_mroute_pair", "ask_tunnel", "ask_tunnel_outer",
    "ask_ft_", "askmcv1", "askmcw1", "askdetour0", "askmcb", "askmcl",
    "ask1", "lane_ask1", "cmd_ask1_fastpath", "ask41", "ask30",
    "ask_api_token", "ask_transport", "ask_waive_caps", "ask_kernel_source",
    "ask_runner_role", "ask_runner_netns", "ask_ssh_known_hosts",
    "ask_suite_sha256", "ask_lab_dut", "ask_lab_execute", "ask_dut_kind",
    "ask_target_ip", "ask_target_dev", "ask_target_agent_dev",
    "ask_target_lan_if", "ask_target_wan_if", "ask_lan_vm", "ask_lan_nic",
    "ask_lan_address", "ask_lan_address6", "ask_lan_netns", "ask_wan_ip",
    "ask_wan_iperf_ip", "ask_wan_ipv6", "ask_wan_inject_if", "ask_wan_wire_if",
    "ask_wan_netns", "ask_pppoe_server_if", "ask_mroute_wan_if",
    "ask_mroute_wan_vid", "ask_dhcp_wan_if", "ask_target_ssh_host",
    "ask_dut_ssh_host", "ask_dut_ssh_user", "ask_dut_ssh_key",
    "ask_lan_ssh_host", "ask_wan_ssh_host", "ask_test_run_dir",
    "ask_test_artifacts", "ask_test_artifact_days", "ask_test_args",
    "ask_flowtable_artifacts", "ask_flowtable_baseline",
    "ask_flowtable_churn", "ask_flowtable_churn_seconds",
    "ask_flowtable_min_gbps", "ask_flowtable_dport", "ask_flowtable_sport",
    "ask_flowtable_vlan_id", "ask_flowtable_bridge_vid",
    "ask_flowtable_pppoe_vid", "ask_flowtable_pppoe_lan_vid",
    "ask_flowtable_pppoe_dport6", "ask_flowtable_pppoe_sport6",
    "ask_flowtable_pppoe_qos_port", "ask_flowtable_pppoe_untagged_sport",
    "ask_flowtable_qos_cap_mbit", "ask_flowtable_qos_port",
    "ask_flowtable_qos_unshaped_gbps", "ask_flowtable_qos_wred_mbit",
    "ask_ipsec_iperf", "ask_ipsec_iperf_bps", "ask_ipsec_kmemleak_grace_s",
    "ask_ipsec_local_ip", "ask_pppoe_inner_local6", "ask_pppoe_inner_remote6",
    "ask_kernel_tag", "ask_iter", "ask_iteration",
    "_ask_broken", "_ask_failed", "_ask_lab_preflight",
    "ask_pppoe_inner_local", "ask_virt_ipv6", "ask_iperf_duration",
    "ask_profile_home", "ask_lan_", "askh",
})

NXP_MONO_PREFIXES: Tuple[str, ...] = (
    "ask_dut_ssh_",
    "ask_lan_ssh_",
    "ask_wan_ssh_",
    "ask_profile_home_",
    "ask_flowtable_",
    "ask_mcast_",
    "ask_mroute_",
    "ask_ipsec_",
    "askft",
    "askwan",
)

SHARED_TRUST_TOKENS = frozenset({
    "ask_key_store",
    "ask_key_dir",
    "ask_key_pem",
    "ask_key_x509",
    "ask_key_skid",
    "ask_persist_dir",
    "ask_persist_pem",
    "ask_persist_x509",
    "ask_persist_skid",
    "ask_signer_skid",
})

PRESERVED_UPSTREAM_TOKENS = frozenset({
    "ask_yes_no",
    "ask_single_disk",
    "ask_input",
})


@dataclass(frozen=True)
class AuditHit:
    path: str
    line_no: int
    token: str
    category: str
    line_text: str


def _git_ls_files(root: Path) -> List[str]:
    out = subprocess.check_output(["git", "ls-files"], cwd=root, text=True)
    return out.splitlines()


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return b"\x00" in fh.read(8192)
    except OSError:
        return True


def _is_exempt_path(rel: str) -> bool:
    if rel in EXEMPT_EXACT:
        return True
    if rel.startswith(EXEMPT_PREFIXES):
        return True
    if any(fnmatch.fnmatch(rel, pat) for pat in EXEMPT_GLOBS):
        return True
    if rel.startswith("tests/ask_orch/") and rel not in ASK_ORCH_FDO_WIRING_FILES:
        return True
    return False


def _is_real_ask_token(token: str, line: str) -> bool:
    low = token.lower()
    stripped = NON_ASK_SUBSTR_RE.sub("", low)
    if "ask" not in stripped:
        return False
    if low in PROSE_ASK_ENGLISH:
        # Uppercase "ASK" is always a backend/system identifier.
        if token.isupper():
            return True
        # Lowercase "ask" is flagged only in code/spec/path/CLI contexts.
        return bool(CODE_ASK_CONTEXT_RE.search(line))
    return True


def _is_historical_comparison_file(rel: str) -> bool:
    return rel in {
        "bin/ask-vendor-ladder-sampler.sh",
        "bin/verify-ask1-vs-ask2.sh",
        "bin/testrig-cps.py",
        "bin/vlan-offload-standard-test.sh",
        "arch/nxp-ask-vs-fdo-module-comparison.md",
        "plans/BSD-PORT-ANALYSIS.md",
        "plans/MONO-MATRIX-BENCHMARK-PLAN.md",
    }


def _classify_ask_orch_line(rel: str, line: str, token: str, full_text: str) -> Optional[str]:
    """Return classification for FDO-wiring tokens in tests/ask_orch/{lab,pytest_plugin}.py.

    Returns None when the token belongs to exempted Mono orchestration rather than FDO wiring.
    """
    low = token.lower()
    if rel == "tests/ask_orch/lab.py":
        if "/sys/module/ask" in line:
            return "unclassified"
        if low == "ask2" and '"ask2":' in line:
            if "/sys/module/fdo" in full_text and '"fdo":' in full_text:
                return "transition_compat"
            return "unclassified"
        return None
    if rel == "tests/ask_orch/pytest_plugin.py":
        if low == "ask_include_non_ask":
            if "FDO_INCLUDE_NON_FDO" in full_text:
                return "transition_compat"
            return "unclassified"
        if low == "ask2" and ("get_closest_marker" in line or "ASK2" in line):
            if '"fdo"' in full_text and "FDO_INCLUDE_NON_FDO" in full_text:
                return "transition_compat"
            return "unclassified"
        return None
    return None


def _deferred_phase_for_file(rel: str) -> Optional[int]:
    """Map tracked paths to the phase in SPEC.md that finishes cleaning them."""
    if rel.startswith("kernel/ask/"):
        return 1
    if rel in {
        "board/scripts/vyos-offload-ask",
        "board/scripts/ask-check",
        "board/scripts/ask-ipfix-exporter.py",
        "board/scripts/caam-check",
        "board/scripts/dpaa1-check",
        "board/scripts/support-bundle",
        "board/scripts/pcd-snapshot",
        "board/scripts/hit-test.sh",
        "board/scripts/monoledd",
        "board/scripts/fan-check",
        "data/hooks/97-ask-modules.chroot",
        "data/vyos-1x-055-firewall-hardware-offload-delay.patch",
        "data/vyos-1x-063-flowtable-min-packets.patch",
        "bin/ci-build-oot-kmods.sh",
        "bin/ci-pick-packages.sh",
        "bin/ci-check-required-packages.sh",
        "bin/local-build.sh",
        "bin/qualify-iso.py",
        ".agents/skills/deploy-dut/scripts/deploy-dut.py",
        ".agents/skills/deploy-dut/SKILL.md",
        ".agents/skills/build-image/SKILL.md",
    }:
        return 2
    if rel in {
        "kernel/fdo/uapi/ask.yaml",
        "kernel/fdo/oot-modules/fdo/include/uapi/linux/ask/ask.h",
        "board/ynl/VENDORED.md",
        "bin/ci-setup-vyos-build.sh",
        "bin/ci-verify-iso-manifest.py",
        "bin/test-g7-track0-guard.py",
        "bin/test-g10-vyos-cli.py",
        "bin/test-g10-phase5b-wbfs.py",
        "data/vyos-1x-files/python/vyos/ask_inspection_guard.py",
        "data/vyos-1x-files/src/op_mode/show_ask_offload.py",
        "data/vyos-1x-files/src/op_mode/show_offload.py",
        "data/vyos-1x-files/src/op_mode/show_hardware_dpaa.py",
        "data/vyos-1x-files/op-mode-definitions/show-offload.xml.in",
    } or re.match(r"^data/vyos-1x-(012|031|033|034|036|037|038|043|044|051|052|053|054|058|061|062|064|070)-", rel):
        return 3
    if rel in {
        "bin/kernel-fixups/F_280.py",
        "bin/kernel-fixups/F_286.py",
        "bin/kernel-fixups/F_287.py",
        "tests/dut/fman_ehash_identity.c",
        "tests/dut/fman_ehash_owner.c",
        "tests/dut/fman_debugfs_owner.c",
        "bin/test-ehash-delete.py",
    }:
        return 4
    if rel.startswith(("plans/", "specs/", "arch/", "bin/", "tests/", "kernel/", ".github/", "board/")) or rel in {
        "AGENTS.md", "CLI-AND-TOOLS.md", "CONFIG.MD", "HW-OFFLOADING.md", "HWCTL.md",
        "README.md", "INSTALL.md", ".gitignore",
    }:
        return 5
    return None


def classify_hit(rel: str, line: str, token: str, full_text: str, phase: int) -> str:
    low = token.lower()

    # 1. Shared signing trust infrastructure
    if (
        low in SHARED_TRUST_TOKENS
        or "ask-persistent-keys" in line
        or "ASK_SIGNING_" in token
    ):
        return "shared_trust"

    # 2. Preserved upstream / anchor / historical metadata
    if low in PRESERVED_UPSTREAM_TOKENS:
        return "preserved_historical"
    if rel == "board/scripts/vyos-postinstall" and low == "ask_boot":
        return "preserved_historical"
    if rel == "bin/test-f326-dpaa-srcu.py" and "External flow-offload backend registration (ASK2)." in line:
        return "preserved_historical"
    if rel == "data/vyos-build-010-persist-chroot.patch" and "ask-modules" in line:
        return "preserved_historical"
    if rel == "LICENSING.md" and "imported ASK test snapshot" in line:
        return "preserved_historical"
    if "ask20@vyos-ls1046a-build" in line or low == "ask20":
        return "preserved_historical"
    if "formerly ASK2" in line or "ASK2 in this historical record" in line or "plans/archive/" in line:
        return "preserved_historical"
    if rel == "plans/frontier-scorecard.jsonl" or rel == "perf/catalogue.csv" or rel == "benchmarks/mono-gateway-performance.csv":
        return "preserved_historical"
    if rel.startswith("kernel/common/files/") or rel == "kernel/common/kernel-config/00-board.config":
        return "preserved_historical"
    if rel == "board/dtb/mono-gateway-dk.dts":
        return "preserved_historical"
    if rel == "bin/kernel-fixups/F_227.py":
        return "preserved_historical"
    if rel.startswith("bin/kernel-fixups/") and rel not in {
        "bin/kernel-fixups/F_280.py",
        "bin/kernel-fixups/F_286.py",
        "bin/kernel-fixups/F_287.py",
    }:
        return "preserved_historical"
    if rel == "bin/perf-catalogue-render.py" and ("vyos_ask2" in line or "| ASK2 |" in line):
        return "preserved_historical"
    if rel == "bin/test-f227-fixup.py" and "ask.ko" in line:
        return "preserved_historical"
    if rel in {
        "bin/kernel-fixups/F_280.py",
        "bin/kernel-fixups/F_286.py",
        "bin/kernel-fixups/F_287.py",
    } and (
        "/*" in line or " *" in line or "ASK," in line or "an ASK" in line
        or "OWNER_ASK" in line or "ask.ko" in line
    ):
        return "preserved_historical"
    if rel == "board/scripts/fdo-check" and "offload ask" in line:
        return "preserved_historical"
    if rel == "data/vyos-1x-031-offload-fdo-cli.patch" and ("v3:" in line or "v4:" in line):
        return "preserved_historical"
    if rel == "kernel/common/vyos-base/00-filesystems.config" and "fresh ASK2 ISO" in line:
        return "preserved_historical"
    if rel == "bin/ci-setup-kernel.sh" and (
        "ASK2 (rewrite-in-progress)" in line
        or "ASK2 v2" in line
        or "ASK-consume" in line
        or "ASK kernel" in line
        or "askN" in line
        or "ASK vendor" in line
        or "vmalloc space (the ASK" in line
        or "ASK 11324c2" in line
        or "ASK-flavor" in line
        or "retired-ASK-tree" in line
        or "we-are-mono/ASK" in line
        or "ASK-specific patches were archived" in line
        or "plans/archive/ASK2" in line
        or "ASK-modified" in line
        or "vendor's real ASK" in line
    ):
        return "preserved_historical"

    # 3. NXP / Mono ASK & legacy chroot guards
    if low in NXP_MONO_TOKENS or low.startswith(NXP_MONO_PREFIXES):
        return "nxp_mono_ask"
    if (
        rel == "specs/w3-2-qinq-8021ad-spec.md"
        and "we-are-mono/ASK:" in line
    ):
        return "nxp_mono_ask"
    if (
        "/proc/ASK" in line
        or "/etc/ask" in line
        or "ASK 1.x" in line
        or "ASK 1.0" in line
        or "nxp-ask" in line
        or "NXP ASK" in line
        or "NXP's ASK" in line
        or "we-are-mono/ASK" in line
        or "vendor ASK" in line
        or "FDO-VENDOR-ASK-REVIEW.md" in line
        or "LS1046A-nxpask" in line
        or "ask-flowtable" in line
    ):
        return "nxp_mono_ask"
    if rel in {
        "kernel/common/scripts/common.sh",
        "kernel/common/scripts/patch-health.sh",
        "kernel/common/scripts/publish-binaries.sh",
    }:
        return "nxp_mono_ask"
    if rel in {
        "bin/ci-build-iso.sh",
        "bin/ci-pick-packages.sh",
        "bin/ci-compile-mono-dtb.sh",
        "bin/local-build.sh",
        "bin/ci-build-packages.sh",
    } and (
        "ASK_KERNEL_TAG" in line
        or "ASK kernel" in line
        or "ASK-consume" in line
        or "prebuilt ASK" in line
    ):
        return "nxp_mono_ask"
    if rel == "bin/ci-setup-vyos-build.sh" and "CDX/FMC config XMLs, ASK module" in line:
        return "nxp_mono_ask"
    if rel in {
        "bin/testrig-compare.sh",
        "bin/testrig-compare-report.py",
        "bin/fman-full-capture.py",
        "bin/verify-106-offload.sh",
        "bin/owrt-strip-network.sh",
        "bin/owrt-testrig-config.sh",
        "bin/opnsense-testrig-config.php",
    } and (
        "ASK master" in line
        or "tuned ASK" in line
        or "NXP-ASK" in line
        or "OpenWrt+ASK" in line
        or "ASK hardware" in line
        or "ASK state" in line
        or "ASK HW" in line
        or "--- ASK" in line
    ):
        return "nxp_mono_ask"
    if rel in {
        "tests/profile_homelab.py",
        "tests/_topology.py",
        "tests/_ipsec_offload_egress_device.py",
        "tests/_mcast_e2e.py",
        "tests/_mroute_capture.py",
        "tests/reassembly_storm.py",
        "tests/ipv6_reassembly_storm.py",
    } and (
        "ask-home-" in line
        or "ASK-profile" in line
        or "/tmp/ask_" in line
        or "ASK-sa-egress-device" in line
        or "ASK-A158" in line
        or "ASK-private" in line
        or "ASK forwarding" in line
        or "ASK code" in line
    ):
        return "nxp_mono_ask"
    if rel == ".gitignore" and (
        "ASK/cmm/" in line
        or "ASK/dpa_app/" in line
        or "ASK/fci/" in line
        or "data/ask-userspace/" in line
        or "ci-build-ask-userspace.sh" in line
        or "ASK userspace build artifacts" in line
    ):
        return "nxp_mono_ask"
    if rel == "data/hooks/92-livescripts-defensive-mount-list.chroot" and "ASK-LS1046A" in line:
        return "nxp_mono_ask"
    if rel == "data/hooks/96-enable-services.chroot":
        return "nxp_mono_ask"
    if rel == "bin/ci-setup-vyos-build.sh" and "00-pin-ask-kernel.pref.chroot" in line:
        return "nxp_mono_ask"
    if _is_historical_comparison_file(rel) and (
        low in {"ask1", "ask2", "lane_ask1", "lane_ask2", "cmd_ask1_fastpath"}
        or "verify-ask1-vs-ask2" in line
        or "ask-vendor-ladder-sampler" in line
    ):
        # In Phase 5, verify-ask1-vs-ask2.sh / ask-vendor-ladder-sampler.sh should
        # clarify FDO labels; ASK1/ASK2 historical comparison tokens remain valid
        # once no active `--family ask` / `ask.ko` / `ASK2_DUT` FDO runtime hits remain.
        if "--family ask" not in line and "ask.ko" not in line:
            return "nxp_mono_ask"

    # 4. Single-release transition compatibility
    # Thin compat wrappers (only valid when delegating to fdo, not pre-rename primaries)
    if rel in {
        "board/scripts/vyos-offload-ask",
        "board/scripts/ask-check",
        "board/scripts/ask-ipfix-exporter",
    } and "exec /usr/local/bin/" in full_text and "/sys/module/ask" not in full_text:
        return "transition_compat"

    if rel == "bin/local-build.sh" and "ask-mod" in line and "fdo-mod" in full_text:
        return "transition_compat"

    if rel == "bin/ci-setup-vyos-build.sh" and (
        "vyos-offload-ask" in line
        or "ask-check" in line
        or "ask-ipfix-exporter" in line
        or "97-ask-modules.chroot" in line
        or "/usr/share/ynl/specs/ask.yaml" in line
    ) and "vyos-offload-fdo" in full_text:
        return "transition_compat"

    if rel == "data/hooks/97-fdo-modules.chroot" and (
        "ask-modules-" in line
        or "/etc/modules-load.d/ask.conf" in line
        or "extra/ask" in line
        or "/usr/share/ynl/specs/ask.yaml" in line
    ):
        return "transition_compat"

    if rel == "bin/ci-verify-iso-manifest.py" and (
        "ask-modules-" in line
        or "ask.conf" in line
        or "ask.yaml" in line
        or '"ask"' in line
        or '"ask_kunit"' in line
        or "ask_kunit" in line
    ) and "vyos-fdo-modules-" in full_text:
        return "transition_compat"

    if rel in {
        "kernel/fdo/oot-modules/fdo/ci-build.sh",
    } and ("Conflicts: ask-modules-" in line or "Replaces: ask-modules-" in line or "ask.ko" in line):
        return "transition_compat"

    if rel == "board/scripts/fdo-check" and ("ask\\." in line or "ask.*" in line):
        return "transition_compat"

    if rel == ".agents/skills/deploy-dut/scripts/deploy-dut.py" and (
        "ask-check" in line or "ask.ko" in line
    ) and "fdo-check" in full_text:
        return "transition_compat"

    if rel in {
        "tests/fdo_ipsec_ike_cbc.py",
        "tests/fdo_ipsec_gcm_fallback.py",
        "tests/fdo_ipsec_w1_6a_frag.py",
        "bin/test-g7-track0-guard.py",
        "tests/test_milestone1_gates.py",
    } and (
        "vyos-offload-ask" in line
        or "ask-check" in line
        or "ask-ipfix-exporter" in line
        or "ask-modules-" in line
        or "ask.conf" in line
        or "ask.yaml" in line
        or "ask_inspection_guard" in line
        or "ask." in line
        or "ask\\." in line
        or "ask.*" in line
        or "stale_ask" in line
        or "ASK_{" in line
        or "legacy_ask_artifacts" in line
        or '"name: ask' in line
    ) and ("fdo" in full_text or "FDO" in full_text):
        return "transition_compat"

    if rel == "tests/run_test.py" and low == "ask_" and "FDO_" in line:
        return "transition_compat"

    if rel == "bin/test-ehash-delete.py" and token == "ASK" and "FDO" in line:
        return "transition_compat"

    if rel == "bin/kernel-fixups/F_280.py" and "FMAN_PCD_FE_OWNER_ASK" in line and "FMAN_PCD_FE_OWNER_FDO" in full_text:
        return "transition_compat"

    if low in {"ask2_dut", "ask2_kind", "rig_ask2_jumbo_token", "ask_include_non_ask", "parity_ask2_cold_boot_id"}:
        # Allowed as transition fallback only when canonical FDO variable is also present
        counterpart = {
            "ask2_dut": "FDO_DUT",
            "ask2_kind": "FDO_KIND",
            "rig_ask2_jumbo_token": "RIG_FDO_JUMBO_TOKEN",
            "ask_include_non_ask": "FDO_INCLUDE_NON_FDO",
            "parity_ask2_cold_boot_id": "PARITY_FDO_COLD_BOOT_ID",
        }[low]
        if counterpart in full_text:
            return "transition_compat"

    if low == "ask2" and (
        "pytest.mark.ask2" in line or '"ask2"' in line or "'ask2'" in line
    ) and ('"fdo"' in full_text or "pytest.mark.fdo" in full_text):
        return "transition_compat"

    if rel.startswith(("bin/testrig-", "bin/wg-", "bin/trex/", "tests/testrig_")) and (
        low == "ask2" or low == "test_legacy_ask2_env_fallback_and_conflict_checks"
    ) and ("fdo" in full_text or "FDO" in full_text):
        return "transition_compat"

    if rel == "tests/pyproject.toml" and low == "ask2" and '"fdo:' in full_text:
        return "transition_compat"

    # 5. Phase-scoped deferral (only when running --phase < 5)
    if phase < 5:
        deferred = _deferred_phase_for_file(rel)
        if deferred is not None and deferred > phase:
            return f"deferred_phase_{deferred}"

    return "unclassified"


def run_audit(root: Path = REPO_ROOT, phase: int = 5) -> Tuple[List[AuditHit], Counter]:
    if phase not in {1, 2, 3, 4, 5}:
        raise ValueError(f"audit phase must be 1..5, got {phase!r}")

    hits: List[AuditHit] = []
    counts: Counter = Counter()

    for rel in _git_ls_files(root):
        if _is_exempt_path(rel):
            continue
        path = root / rel
        if not path.is_file() or _is_binary(path):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        is_ask_orch = rel in ASK_ORCH_FDO_WIRING_FILES
        table_lines: set[int] = set()
        if rel == "plans/OFFLOAD-TEST-CATALOGUE.md":
            in_table = False
            for idx, ln in enumerate(text.splitlines(), start=1):
                if "<!-- BEGIN TABLE:" in ln:
                    in_table = True
                if in_table:
                    table_lines.add(idx)
                if "<!-- END TABLE:" in ln:
                    in_table = False

        for line_no, line in enumerate(text.splitlines(), start=1):
            for match in TOKEN_RE.finditer(line):
                token = match.group(0)
                if not _is_real_ask_token(token, line):
                    continue
                if line_no in table_lines:
                    cat = "preserved_historical"
                elif is_ask_orch:
                    cat = _classify_ask_orch_line(rel, line, token, text)
                    if cat is None:
                        continue
                else:
                    cat = classify_hit(rel, line, token, text, phase)
                counts[cat] += 1
                hits.append(AuditHit(rel, line_no, token, cat, line.strip()))

    return hits, counts


def test_fdo_naming_audit():
    raw_phase = os.environ.get("FDO_AUDIT_PHASE", "5").strip()
    phase = int(raw_phase)
    hits, counts = run_audit(REPO_ROOT, phase=phase)
    unclassified = [h for h in hits if h.category == "unclassified"]
    sample = "\n".join(
        f"  {h.path}:{h.line_no}: {h.token}  | {h.line_text[:100]}"
        for h in unclassified[:40]
    )
    assert not unclassified, (
        f"FDO naming audit (phase={phase}) found {len(unclassified)} unclassified "
        f"ASK/ASK2 hit(s) across {len({h.path for h in unclassified})} file(s); "
        f"counts={dict(counts)}:\n{sample}"
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase",
        type=int,
        default=int(os.environ.get("FDO_AUDIT_PHASE", "5")),
        choices=(1, 2, 3, 4, 5),
        help="Target migration phase (default: 5 = strict full audit)",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="List all unclassified hits")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary")
    args = parser.parse_args(argv)

    hits, counts = run_audit(REPO_ROOT, phase=args.phase)
    unclassified = [h for h in hits if h.category == "unclassified"]
    by_file = Counter(h.path for h in unclassified)

    if args.json:
        payload = {
            "phase": args.phase,
            "counts": dict(counts),
            "unclassified_total": len(unclassified),
            "unclassified_files": dict(by_file.most_common()),
        }
        if args.verbose:
            payload["unclassified_hits"] = [
                {"path": h.path, "line": h.line_no, "token": h.token, "text": h.line_text}
                for h in unclassified
            ]
        print(json.dumps(payload, indent=2))
    else:
        print(f"FDO naming audit (phase={args.phase}): counts={dict(counts)}")
        if unclassified:
            print(
                f"FAIL: {len(unclassified)} unclassified hit(s) across "
                f"{len(by_file)} file(s):"
            )
            limit = None if args.verbose else 30
            for path, n in by_file.most_common(limit):
                print(f"  {path}: {n}")
            if not args.verbose and len(by_file) > 30:
                print(f"  ... +{len(by_file) - 30} more file(s) (pass --verbose to list)")
        else:
            print("PASS: zero unclassified ASK/ASK2 hits.")

    return 1 if unclassified else 0


if __name__ == "__main__":
    sys.exit(main())
