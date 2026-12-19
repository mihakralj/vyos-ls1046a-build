import os
from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.host
SCRIPT = Path(__file__).resolve().parents[1] / "bin/ci-install-coderabbit.sh"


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
