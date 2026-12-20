import os
from pathlib import Path
import subprocess

import pytest
import yaml

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/ci-install-coderabbit.sh"


@pytest.mark.parametrize(("download", "install", "expected"), [(23, 0, 23), (0, 42, 42), (0, 0, 0)])
def test_installer_preserves_status_and_cleans_up(tmp_path, download, install, expected):
    tools = tmp_path / "bin"
    tools.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    curl = tools / "curl"
    curl.write_text("""#!/bin/sh
[ "$DOWNLOAD_STATUS" = 0 ] || exit "$DOWNLOAD_STATUS"
for arg do output=$arg; done
cat > "$output" <<'EOF'
[ "$INSTALL_STATUS" = 0 ] || exit "$INSTALL_STATUS"
mkdir -p "$HOME/.local/bin"
touch "$HOME/.local/bin/coderabbit"
chmod +x "$HOME/.local/bin/coderabbit"
EOF
""")
    curl.chmod(0o755)
    result = subprocess.run(
        ["sh", str(SCRIPT)], capture_output=True, text=True, timeout=5,
        env={**os.environ, "HOME": str(tmp_path), "TMPDIR": str(scratch),
             "PATH": f"{tools}:/usr/bin:/bin", "DOWNLOAD_STATUS": str(download),
             "INSTALL_STATUS": str(install)},
    )
    assert result.returncode == expected, result.stderr
    assert not list(scratch.iterdir())
    assert (tmp_path / ".local/bin/coderabbit").exists() == (expected == 0)


@pytest.mark.parametrize(
    ("want", "install", "expected", "events"),
    [
        ("true", "0", 0, ["install", "scan", "--require-coderabbit"]),
        ("false", "0", 0, ["scan"]),
        ("true", "42", 42, ["install"]),
    ],
)
def test_standalone_scan_provisions_requested_coderabbit(tmp_path, want, install, expected, events):
    workflow = yaml.safe_load((ROOT / ".github/workflows/verify-assembled.yml").read_text())
    steps = workflow["jobs"]["verify"]["steps"]
    run = next(step["run"] for step in steps if step.get("id") == "assembled_verify")
    scripts = tmp_path / "bin"
    scripts.mkdir()
    (scripts / "ci-install-coderabbit.sh").write_text(
        'test -z "${CODERABBIT_KEY+x}" || exit 99\n'
        'echo install\n'
        'exit "$INSTALL_STATUS"\n'
    )
    (scripts / "verify-assembled.sh").write_text(
        'test "$CODERABBIT_KEY" = test-key || exit 99\n'
        'printf "%s\\n" scan "$@"\n'
    )
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", run], cwd=tmp_path,
        capture_output=True, text=True, timeout=5,
        env={**os.environ, "GITHUB_WORKSPACE": str(tmp_path), "WANT_CR": want,
             "WANT_SONAR": "false", "INPUT_PINNED": "false", "INPUT_BASELINE": "",
             "CODERABBIT_KEY": "test-key", "INSTALL_STATUS": install},
    )
    assert result.returncode == expected, result.stderr
    assert [line for line in result.stdout.splitlines()
            if line in {"install", "scan", "--require-coderabbit"}] == events
