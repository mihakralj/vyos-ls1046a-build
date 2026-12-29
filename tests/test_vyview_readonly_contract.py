"""Host tests for T-FR-U1 VyView read-only contract and secret redaction."""

from __future__ import annotations

import ast
import importlib.util
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_TOOLS = REPO_ROOT / "data" / "vyos-1x-files" / "src" / "services" / "api" / "mcp" / "tools.py"
MCP_REDACT = REPO_ROOT / "data" / "vyos-1x-files" / "src" / "services" / "api" / "mcp" / "redaction.py"
VYVIEW_CONTRACT = REPO_ROOT / "specs" / "vyview-readonly-contract.md"

FORBIDDEN_WRITE_VERBS = {
    "set",
    "delete",
    "commit",
    "save",
    "reboot",
    "poweroff",
    "add",
    "reset",
    "configure",
    "install",
    "load",
    "merge",
    "rollback",
}


def _extract_readonly_verbs() -> set[str]:
    tree = ast.parse(MCP_TOOLS.read_text(encoding="utf-8"))
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "_READ_ONLY_OP_VERBS":
                    call = stmt.value
                    assert isinstance(call, ast.Call) and call.args
                    arg0 = call.args[0]
                    assert isinstance(arg0, (ast.Set, ast.List, ast.Tuple))
                    return {e.value for e in arg0.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    raise AssertionError("_READ_ONLY_OP_VERBS not found in mcp/tools.py")


def test_readonly_op_verbs_exclude_all_mutating_commands():
    verbs = _extract_readonly_verbs()
    # "monitor" streams until it is killed and can write captures.
    assert verbs == {"show", "ping", "traceroute"}
    assert verbs.isdisjoint(FORBIDDEN_WRITE_VERBS)


def test_redaction_fails_closed_when_strip_config_internals_missing():
    # Build a minimal stub vyos.utils.strip_config missing private internals
    called = {"full_strip": False}

    fake_sc = types.ModuleType("vyos.utils.strip_config")

    def _strip_config_tree(tree):
        called["full_strip"] = True
        tree["redacted_all"] = True

    fake_sc.strip_config_tree = _strip_config_tree  # type: ignore[attr-defined]

    saved = {k: sys.modules.get(k) for k in ("vyos", "vyos.utils", "vyos.utils.strip_config")}
    try:
        vyos_pkg = types.ModuleType("vyos")
        vyos_utils = types.ModuleType("vyos.utils")
        vyos_pkg.utils = vyos_utils  # type: ignore[attr-defined]
        vyos_utils.strip_config = fake_sc  # type: ignore[attr-defined]
        sys.modules["vyos"] = vyos_pkg
        sys.modules["vyos.utils"] = vyos_utils
        sys.modules["vyos.utils.strip_config"] = fake_sc

        spec = importlib.util.spec_from_file_location("mcp_redaction_under_test", MCP_REDACT)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        cfg = {"vpn": {"ipsec": {"psk": "top-secret"}}}
        mod.strip_mcp_secrets(cfg)
        assert called["full_strip"] is True
        assert cfg["redacted_all"] is True
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def test_vyview_contract_references_p2_and_forbids_mutations():
    text = VYVIEW_CONTRACT.read_text(encoding="utf-8")
    assert "frontier-backend-capability-schema.md" in text
    assert "_READ_ONLY_OP_VERBS" in text
    assert "strip_mcp_secrets" in text
    assert "T-FR-U3" in text
