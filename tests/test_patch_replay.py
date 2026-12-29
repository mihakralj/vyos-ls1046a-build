"""Host tests for T-FR-C4: the weekly patch-rot check replays the real kernel and VPP patch stacks."""

import ast
import difflib
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows/patch-rot-check.yml"
pytestmark = pytest.mark.host


def _steps():
    wf = yaml.safe_load(WF.read_text())
    return {s.get("name", ""): s for s in next(iter(wf["jobs"].values()))["steps"]}


def test_every_channel_branch_is_checked():
    # The schedule runs only the default branch's copy of the workflow.
    job = yaml.safe_load(WF.read_text())["jobs"]["check"]
    assert job["strategy"]["matrix"]["branch"] == ["main", "rolling", "trixie"]


def test_patches_and_kernel_are_gated_on_what_builds_use():
    steps = _steps()
    vyos1x = steps["Check vyos-1x patches against rolling (hard gate, mirrors ci-setup-vyos1x.sh)"]
    vyos_build = steps["Check vyos-build patches against rolling (hard gate, mirrors auto-build.yml)"]
    replay = steps["Replay kernel patches and fixups on the kernel this branch builds (hard gate)"]
    assert "vyos-1x.git rolling" in vyos1x["run"]
    assert "vyos-build.git rolling" in vyos_build["run"]
    assert 'VYOS_BUILD="$PWD/vyos-build-probe" target/bin/kernel-replay.sh' in replay["run"]
    for step in (vyos1x, vyos_build, replay, steps["Resolve the kernel this branch builds"]):
        assert "continue-on-error" not in step and "if" not in step


@pytest.mark.parametrize(("lock", "upstream", "expected"), [
    ("6.18", "6.18.70", "6.18.70"),
    ("6.18", "6.19.1", None),
    ("6.18", "", None),
    (None, "6.18.70", "7.4.1"),
])
def test_kernel_resolution_follows_the_branch(tmp_path, lock, upstream, expected):
    (tmp_path / "target/bin").mkdir(parents=True)
    (tmp_path / "target/bin/ci-resolve-trixie-inputs.py").write_text(
        "import sys\nassert sys.argv[1:] == ['--kernel-version']\nprint('7.4.1')\n")
    if lock:
        (tmp_path / "target/versions.lock").write_text(f'KERNEL_SERIES="{lock}"\n')
    probe = tmp_path / "vyos-build-probe"
    (probe / "data").mkdir(parents=True)
    (probe / "data/defaults.toml").write_text(f'kernel_version = "{upstream}"\n')
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=probe, check=True)
    result = subprocess.run(
        ["bash", "-c", _steps()["Resolve the kernel this branch builds"]["run"]], cwd=tmp_path,
        env={**os.environ, "CHECK_BRANCH": "x", "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")},
        capture_output=True, text=True, timeout=30, check=False)
    if expected is None:
        assert result.returncode == 1 and "outside series" in result.stdout
        assert not (tmp_path / "kernel-version").exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "kernel-version").read_text().strip() == expected


def test_target_checkout_and_replays_use_isolated_shell():
    wf = yaml.safe_load(WF.read_text())
    job = wf["jobs"]["check"]
    assert job["defaults"]["run"]["shell"] == "bash .github/scripts/patch-rot-sandbox.sh {0}"
    steps = _steps()
    assert "shell" not in steps["Check out branch under test"]
    prep = steps["Prepare isolated replay workspace"]
    assert prep["shell"] == "bash"
    assert "/etc/apparmor.d/bwrap" in prep["run"]
    assert "apparmor_parser -r /etc/apparmor.d/bwrap" in prep["run"]
    assert "bwrap --unshare-all --unshare-user --disable-userns" in prep["run"]
    assert all("ref" not in step.get("with", {}) for step in job["steps"]
               if "actions/checkout@" in step.get("uses", ""))


def test_sandbox_exposes_mergiraf_config_with_fresh_home(tmp_path):
    bwrap = tmp_path / "bwrap"
    bwrap.write_text(f"""#!{sys.executable}
import os
import subprocess
import sys

args = sys.argv[1:]
env = {{args[i + 1]: args[i + 2] for i, arg in enumerate(args) if arg == "--setenv"}}
env.update(HOME={str(tmp_path)!r}, GIT_CONFIG_NOSYSTEM="1")
subprocess.run(["git", "config", "--get", "merge.mergiraf.driver"],
               cwd=env["HOME"], env=env, check=True)
""")
    bwrap.chmod(0o755)
    result = subprocess.run(
        ["bash", ".github/scripts/patch-rot-sandbox.sh", "/dev/null"],
        cwd=ROOT, capture_output=True, text=True, timeout=5, check=False,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}",
             "RUNNER_TEMP": str(tmp_path), "PATCH_ROT_SCRATCH": str(tmp_path),
             "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
             "GITHUB_REPOSITORY": "owner/repo", "CHECK_BRANCH": "rolling"},
    )
    assert result.returncode == 0, result.stderr
    assert "mergiraf merge --git %O %A %B -l %L" in result.stdout.splitlines()


def test_vpp_replay_is_advisory_and_covers_all_branches():
    steps = _steps()
    vpp = steps["Replay VyOS VPP patches on stable/2510, stable/2610 and master (advisory)"]
    assert vpp["continue-on-error"] is True
    assert "for ref in stable/2510 stable/2610 master" in vpp["run"]
    # the old per-patch probe against a pristine tree failed falsely on the stacked series
    assert "Check kernel patches against pinned tag (advisory)" not in steps


def test_replacement_block_extracts_to_valid_shell(tmp_path):
    # Same extraction as bin/kernel-replay.sh: the REPLACEMENT literal is the shell the build runs.
    s = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    head = 'REPLACEMENT = SENTINEL + """'
    i = s.index(head) + len(head)
    body = ast.literal_eval('"""' + s[i:s.index('"""', i)] + '"""')
    out = tmp_path / "replay.sh"
    out.write_text(body)
    assert subprocess.run(["bash", "-n", str(out)], capture_output=True, check=False).returncode == 0
    assert 'git apply --3way --whitespace=nowarn "$patch"' in body
    assert head in (ROOT / "bin/kernel-replay.sh").read_text()


def _fallback_block():
    """The per-patch loop CI runs, from the shell string it is stored in."""
    text = (ROOT / "bin/ci-setup-kernel.sh").read_text()
    body = text.split('REPLACEMENT = SENTINEL + """', 1)[1]
    body = ast.literal_eval('"""' + body[:body.index('"""')] + '"""')
    start = body.index("PATCH_FAIL=0\n")
    return body[start:body.index("\ndone\n", start) + 6]


@pytest.mark.parametrize(("case", "failed"), [
    ("good", False), ("missing-target", True), ("already-applied", True), ("conflict", True)])
def test_patch_fallback_fails_closed(tmp_path, case, failed):
    tree, patches = tmp_path / "tree", tmp_path / "patches"
    tree.mkdir()
    patches.mkdir()
    lines = [f"line {i}\n" for i in range(12)]
    (tree / "a.c").write_text("".join(lines))

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              cwd=tree, check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    old = lines[:]
    if case == "conflict":
        old = [f"other {i}\n" for i in range(12)]
    new = old[:6] + ["changed\n"] + old[7:]
    path = "gone.c" if case == "missing-target" else "a.c"
    diff = "".join(difflib.unified_diff(old, new, f"a/{path}", f"b/{path}"))
    if case == "already-applied":
        (tree / "a.c").write_text("".join(new))
        git("commit", "-qam", "applied")
    if case == "good":
        # Drift git apply refuses and patch(1) tolerates.
        diff = diff.replace(" line 3\n", " line 3 moved\n")
    (patches / "0001-x.patch").write_text(diff)
    before = (tree / "a.c").read_text()
    result = subprocess.run(
        ["bash", "-c", _fallback_block() + '\necho "fail=$PATCH_FAIL fallback=$PATCH_FALLBACK_COUNT"'],
        cwd=tree, env={**os.environ, "PATCH_DIR": str(patches), "TMPDIR": str(tmp_path)},
        capture_output=True, text=True, timeout=30, check=False)
    assert result.stdout.splitlines()[-1] == f"fail={int(failed)} fallback={int(not failed)}", result
    if failed:
        assert (tree / "a.c").read_text() == before
    else:
        assert "changed" in (tree / "a.c").read_text()


@pytest.mark.parametrize(("kver", "dropped"), [
    ("6.18.68", "181"), ("7.4", "180"), ("7.3.2", "180"), ("6.19.1", None), ("7.40", None)])
def test_replay_selects_one_vlan_priority_patch(tmp_path, kver, dropped):
    text = (ROOT / "bin/kernel-replay.sh").read_text()
    block = text[text.index('case "$KVER" in'):]
    block = block[:block.index("esac") + 4]
    stage = tmp_path / "patches/kernel"
    stage.mkdir(parents=True)
    names = {n: next((ROOT / "kernel/common/patches/fixes").glob(f"{n}-*.patch")).name
             for n in ("180", "181")}
    for name in names.values():
        (stage / name).touch()
    result = subprocess.run(["bash", "-e", "-c", block], capture_output=True, text=True,
                            env={**os.environ, "KVER": kver, "OUT": str(tmp_path)}, check=False)
    left = {p.name[:3] for p in stage.iterdir()}
    if dropped is None:
        assert result.returncode == 1 and "no validated" in result.stderr
    else:
        assert result.returncode == 0 and left == {"180", "181"} - {dropped}


@pytest.mark.parametrize(("version", "url"), [
    ("7.4", "https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-7.4.tar.xz"),
    ("6.18.70", "https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.18.70.tar.xz"),
    ("7.4-rc7", "https://git.kernel.org/torvalds/t/linux-7.4-rc7.tar.gz"),
])
def test_replay_downloads_release_candidates_from_the_mainline_tree(tmp_path, version, url):
    # cdn.kernel.org has no -rc tarballs, and trixie builds them.
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "curl").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/args"\nexit 22\n')
    (fake / "curl").chmod(0o755)
    (tmp_path / "vb/scripts/package-build/linux-kernel/patches/kernel").mkdir(parents=True)
    result = subprocess.run(
        ["bash", str(ROOT / "bin/kernel-replay.sh"), version, str(tmp_path / "out")],
        env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "VYOS_BUILD": str(tmp_path / "vb")},
        capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 22, result.stderr
    assert url in (tmp_path / "args").read_text().splitlines()
