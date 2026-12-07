"""Host tests for T-FR-C3: fail-closed kernel patching and Kconfig intent checks."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "kernel/common/scripts/check-kconfig-intent.py"
SETUP = ROOT / "bin/ci-setup-kernel.sh"


def _fake_root(tmp_path, fragment, block):
    (tmp_path / "kernel/common/kernel-config").mkdir(parents=True)
    (tmp_path / "kernel/common/kernel-config/00-a.config").write_text(fragment)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/ci-setup-kernel.sh").write_text(
        "cat > /tmp/x.sh << 'LS1046A_POSTDEFCONFIG_EOF'\n" + block + "LS1046A_POSTDEFCONFIG_EOF\n"
    )
    return tmp_path


def _run(root, config_text, tmp_path):
    cfg = tmp_path / "dot-config"
    cfg.write_text(config_text)
    return subprocess.run(["python3", str(CHECK), str(cfg), str(root)], capture_output=True, text=True, timeout=10)


def test_dropped_symbol_fails_and_is_named(tmp_path):
    root = _fake_root(tmp_path, "CONFIG_FOO=y\n# CONFIG_BAR is not set\n", "scripts/config --enable CONFIG_GOV\n")
    res = _run(root, "CONFIG_FOO=y\n", tmp_path)
    assert res.returncode == 1
    assert "CONFIG_GOV: want y, .config has nothing" in res.stderr
    assert "CONFIG_BAR" not in res.stderr  # n is satisfied by absence


def test_module_instead_of_builtin_fails(tmp_path):
    root = _fake_root(tmp_path, "CONFIG_FOO=y\n", "")
    res = _run(root, "CONFIG_FOO=m\n", tmp_path)
    assert res.returncode == 1
    assert "CONFIG_FOO: want y, .config has m (from 00-a.config)" in res.stderr


def test_block_overrides_fragment_and_conditional_blocks_are_ignored(tmp_path):
    block = (
        "scripts/config --set-val CONFIG_VFIO m\n"
        "scripts/config --set-str CONFIG_KEY \"$PEM\"\n"
        'if [ "${KUNIT:-false}" = "true" ]; then\n'
        "    scripts/config --enable CONFIG_KUNIT\n"
        "fi\n"
    )
    root = _fake_root(tmp_path, "CONFIG_VFIO=y\n", block)
    res = _run(root, "CONFIG_VFIO=m\n", tmp_path)
    assert res.returncode == 0, res.stderr
    assert "all 1 requested symbols survived" in res.stdout


def test_repo_intent_parses():
    # The real fragments and post-defconfig block must parse (no unhandled scripts/config form).
    res = subprocess.run(["python3", str(CHECK), "/dev/null", str(ROOT)], capture_output=True, text=True, timeout=10)
    assert "unhandled scripts/config argument" not in res.stderr
    assert "requested symbols did not survive" in res.stderr


def test_patch_reject_is_fatal_and_kconfig_check_is_wired():
    text = SETUP.read_text()
    assert "Continuing build with partially-patched kernel" not in text
    fail_block = text[text.index('if [ "$PATCH_FAIL" -ne 0 ]; then'):]
    fail_block = fail_block[:fail_block.index("\nfi")]
    assert "exit 1" in fail_block
    assert 'check-kconfig-intent.py" .config' in text
