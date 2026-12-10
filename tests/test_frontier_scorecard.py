"""Host tests for T-FR-C6: the scorecard localizes a failing step to one layer."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("scorecard", ROOT / "bin/frontier-scorecard.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)


def _manifest(tmp_path, name, kernel="6.18.65-1-vyos", frr="10.7.1-0"):
    m = {
        "build_version": name, "kernel_release": kernel, "iso": {"sha256": name * 2},
        "revisions": {"repo_commit": "abc", "vyos_build_commit": "vb", "vyos_1x": {"resolved_commit": "v1"}},
        "key_packages": {"frr": frr, "strongswan": "6.1.0-2+vyos0"},
    }
    p = tmp_path / f"{name}.json"
    p.write_text(json.dumps(m))
    return str(p)


def _rec(tmp_path, ledger, name, result, **kw):
    return sc.main(["--ledger", str(ledger), "record", _manifest(tmp_path, name, **kw),
                    "--step", "S1", "--gate", "ladder", "--result", result, "--boot", "cold"])


def test_failing_step_is_localized_to_the_one_changed_layer(tmp_path, capsys):
    ledger = tmp_path / "score.jsonl"
    assert _rec(tmp_path, ledger, "img1", "pass") == 0
    assert _rec(tmp_path, ledger, "img2", "fail", kernel="7.3.8-1-vyos") == 0
    capsys.readouterr()
    assert sc.main(["--ledger", str(ledger), "delta", "--gate", "ladder"]) == 0
    out = capsys.readouterr().out
    assert "kernel" in out and "6.18.65-1-vyos -> 7.3.8-1-vyos" in out
    assert "localized to layer kernel" in out


def test_two_changed_layers_are_listed_but_not_localized(tmp_path, capsys):
    ledger = tmp_path / "score.jsonl"
    _rec(tmp_path, ledger, "img1", "pass")
    _rec(tmp_path, ledger, "img2", "fail", kernel="7.3.8-1-vyos", frr="10.8.0-0")
    capsys.readouterr()
    sc.main(["--ledger", str(ledger), "delta"])
    out = capsys.readouterr().out
    assert "2 layer(s) changed" in out and "pkg:frr" in out and "localized" not in out


def test_last_good_reports_the_newest_pass_per_gate(tmp_path, capsys):
    ledger = tmp_path / "score.jsonl"
    _rec(tmp_path, ledger, "img1", "pass")
    _rec(tmp_path, ledger, "img2", "pass", frr="10.8.0-0")
    _rec(tmp_path, ledger, "img3", "fail", kernel="7.3.8-1-vyos")
    capsys.readouterr()
    assert sc.main(["--ledger", str(ledger), "last-good"]) == 0
    out = capsys.readouterr().out
    assert "ladder: img2" in out and "10.8.0-0" in out
