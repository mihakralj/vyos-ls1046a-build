import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
SCRIPT = Path(__file__).resolve().parents[1] / "bin/dev-build.sh"


@pytest.mark.parametrize(
    ("mode", "events", "error"),
    [
        ("valid", ["verify", "ssh", "rsync", "ssh"], ""),
        ("no-key", [], "A Minisign signing key is required"),
        ("no-signature", [], "Missing ISO signature"),
        ("invalid-signature", ["verify"], "ISO signature verification failed"),
        ("failed-upload", ["verify", "ssh", "rsync"], "Could not upload"),
        ("failed-alias", ["verify", "ssh", "rsync", "ssh"], "Could not refresh"),
    ],
)
def test_publish_dev_iso_requires_verified_pair_before_updating_aliases(tmp_path, mode, events, error):
    source = SCRIPT.read_text()
    section = re.search(r"^cmd_iso\(\) \{\n.*?^\}", source, re.MULTILINE | re.DOTALL)
    assert section is not None
    iso = tmp_path / "vyos-test-arm64.iso"
    (tmp_path / "bin").mkdir()
    (tmp_path / "data").mkdir()
    if mode != "no-key":
        (tmp_path / "data/vyos-ls1046a.minisign.key").touch()
    (tmp_path / "bin/local-build.sh").write_text(
        'touch vyos-test-arm64.iso\n'
        'if [[ $MODE != no-signature ]]; then touch vyos-test-arm64.iso.minisig; fi\n'
    )
    minisign = tmp_path / "bin/minisign"
    minisign.write_text(
        '#!/bin/bash\nprintf "verify %s\\n" "$*" >> calls\n[[ $MODE != invalid-signature ]]\n'
    )
    minisign.chmod(0o755)
    shell = """
id() { printf '0\\n'; }
hdr() { :; }
info() { :; }
warn() { printf '%s\\n' "$*" >&2; }
ok() { :; }
check_lxc_reachable() { :; }
die() { printf '%s\\n' "$*" >&2; exit 1; }
ssh_lxc() { printf 'ssh %s\\n' "$*" >> calls; [[ $MODE != failed-alias || $1 != *latest.iso* ]]; }
rsync_lxc() { printf 'rsync %s\\n' "$*" >> calls; [[ $MODE != failed-upload ]]; }
"""
    result = subprocess.run(
        ["bash", "-eu", "-c", shell + section.group() + "\ncmd_iso"],
        check=False,
        cwd=tmp_path,
        env={
            **os.environ,
            "MODE": mode,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "REPO_ROOT": str(tmp_path),
            "LXC200_HOST": "relay.invalid",
            "TFTP_DIR_REMOTE": "/srv/tftp",
            "ISO_RELAY_URL": "http://relay.invalid:8080/iso/",
        },
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert (result.returncode == 0) == (mode == "valid"), result.stderr
    if error:
        assert error in result.stderr
        assert "add system image" not in result.stdout
    log = tmp_path / "calls"
    calls = log.read_text().splitlines() if log.exists() else []
    assert [line.split()[0] for line in calls] == events
    if mode == "valid":
        assert str(iso.with_suffix(".iso.minisig")) in calls[2]
        aliases = calls[3].removeprefix("ssh ").split(" && ")
        assert [shlex.split(cmd)[-2:] for cmd in aliases] == [
            [iso.name + ".minisig", "/srv/tftp/iso/latest.iso.minisig"],
            [iso.name, "/srv/tftp/iso/latest.iso"],
        ]
        assert f"add system image http://relay.invalid:8080/iso/{iso.name}" in result.stdout
        assert "not HTTPS" in result.stderr


def test_publish_dev_iso_sudo_reexec_preserves_relay_url(tmp_path):
    source = SCRIPT.read_text()
    section = re.search(r"^cmd_iso\(\) \{\n.*?^\}", source, re.MULTILINE | re.DOTALL)
    assert section is not None
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$CALLS"\n')
    sudo.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["bash", "-eu", "-c", "id() { printf '1000\\n'; }\nhdr() { :; }\ninfo() { :; }\n"
         + section.group() + "\ncmd_iso"],
        check=False,
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CALLS": str(calls),
             "REPO_ROOT": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    preserve = next(a for a in calls.read_text().splitlines() if a.startswith("--preserve-env="))
    assert "ISO_RELAY_URL" in preserve.removeprefix("--preserve-env=").split(",")
