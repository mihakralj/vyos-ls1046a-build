# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: 2026 Miha Kralj
"""A scanner that failed or read nothing must not be reported as a clean scan."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import pytest
import yaml

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
VERIFY = ROOT / "bin/verify-assembled.sh"
INSTALLER = ROOT / "bin/ci-install-verify-tools.sh"
WORKFLOW = ROOT / ".github/workflows/verify-assembled.yml"
TREES = ("linux", "vyos-1x", "vyos-build", "repo")


def document(results=(), errors=(), scanned=("a.c",)):
    return {"results": list(results), "errors": list(errors), "paths": {"scanned": list(scanned)}}


def timeout_error(path, rule):
    return {"type": "Timeout", "level": "warn", "path": path, "rule_id": rule, "message": "Timeout"}


def result(path, rule, severity="ERROR"):
    return {"path": path, "check_id": rule, "start": {"line": 1},
            "extra": {"severity": severity, "message": "m"}}


def parse(tmp_path, registry="0", overrides=None, codes=None):
    raw = tmp_path / "raw"
    raw.mkdir()
    passes = [f"semgrep-{tree}" for tree in TREES]
    if registry == "1":
        passes += [f"semgrep-{tree}-registry" for tree in TREES]
    for name in passes:
        data = (overrides or {}).get(name, document())
        if data is not None:
            (raw / f"{name}.json").write_text(data if isinstance(data, str) else json.dumps(data))
        (raw / f"{name}.rc").write_text(f"{(codes or {}).get(name, 0)}\n")
    source = VERIFY.read_text()
    parser = source.split("# 3. Parse Semgrep", 1)[1].split("\n", 1)[1]
    parser = parser.split("# 4. Parse VyOS sanity checks", 1)[0]
    findings = []
    scope = {
        "json": json, "re": re, "report": tmp_path, "repo_root": tmp_path, "assembled": tmp_path,
        "semgrep_registry": registry == "1",
        "add_finding": lambda *args: findings.append(args),
    }
    exec(compile(parser, str(VERIFY), "exec"), scope)
    return findings, scope["scan_notes"]


def errors(findings):
    return [finding for finding in findings if finding[1] == "error"]


@pytest.mark.parametrize("registry", ["0", "1"])
def test_clean_scan_passes(tmp_path, registry):
    assert parse(tmp_path, registry) == ([], [])


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (document(errors=[{"level": "error", "type": "SemgrepError", "message": "HTTP 404"}], scanned=()), 7),
        (document(scanned=()), 0),
        (document(), 2),
        ("", 2),
        (None, 127),
    ],
)
def test_failed_or_empty_scan_blocks(tmp_path, data, code):
    name = "semgrep-repo-registry"
    findings, _ = parse(tmp_path, "1", {name: data}, {name: code})
    assert len(errors(findings)) == 1
    assert "repo" in errors(findings)[0][4]


def test_registry_timeouts_are_reported(tmp_path):
    name = "semgrep-linux-registry"
    data = document(errors=[timeout_error("a.c", "r1"), timeout_error("a.c", "r2")])
    findings, notes = parse(tmp_path, "1", {name: data})
    assert not errors(findings)
    assert len(notes) == 1 and "2 rule timeouts" in notes[0] and "1 file" in notes[0]


def test_own_rule_timeout_blocks(tmp_path):
    findings, _ = parse(tmp_path, "0", {"semgrep-linux": document(errors=[timeout_error("a.c", "r1")])})
    assert len(errors(findings)) == 1


def test_tainted_env_rule_is_ignored_only_in_test_harnesses(tmp_path):
    rule = "python.lang.security.audit.dangerous-subprocess-use-tainted-env-args"
    data = document([result("bin/test-x.py", rule), result("bin/testrig-x.py", rule),
                     result("bin/test-x.py", "python.other-rule"), result("bin/qualify-iso.py", rule)])
    findings, _ = parse(tmp_path, "1", {"semgrep-repo-registry": data}, {"semgrep-repo-registry": 1})
    assert [Path(f[2]).name for f in errors(findings)] == ["test-x.py", "qualify-iso.py"]


def test_dead_registry_pack_is_not_used():
    assert "p/bash" not in VERIFY.read_text()


def fake_venv(tmp_path):
    """Fake uv: 'venv' creates python, 'pip install' creates the tools and logs the call."""
    tools = tmp_path / "tools"
    tools.mkdir()
    log = tmp_path / "installs"
    uv = tools / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = venv ]; then for d; do :; done; mkdir -p "$d/bin"; : > "$d/bin/python"; chmod +x "$d/bin/python"; exit; fi\n'
        'while [ "$1" != --python ]; do shift; done; bin=$(dirname "$2"); echo "$bin" >> ' + str(log) + "\n"
        '[ -z "$FAIL_INSTALL" ] || { : > "$bin/ruff"; chmod +x "$bin/ruff"; exit 1; }\n'
        'for t in ruff semgrep; do : > "$bin/$t"; chmod +x "$bin/$t"; done\n'
    )
    for name in ("shellcheck", "mergiraf"):
        (tools / name).write_text("#!/bin/sh\n")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    return tools, log


def install(tmp_path, tools, lock_text, **env):
    root = tmp_path / "repo"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    (root / ".github/requirements").mkdir(parents=True, exist_ok=True)
    (root / "bin/ci-install-verify-tools.sh").write_text(INSTALLER.read_text())
    (root / ".github/requirements/verify-tools.txt").write_text(lock_text)
    return subprocess.run(
        ["bash", str(root / "bin/ci-install-verify-tools.sh"), "--print-bin"],
        env={"PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(tmp_path / "home"),
             "VERIFY_CACHE_DIR": str(tmp_path / "cache"), **env},
        capture_output=True, text=True, timeout=30,
    )


def test_lock_change_installs_new_tools(tmp_path):
    (tmp_path / "home").mkdir()
    tools, log = fake_venv(tmp_path)
    first = install(tmp_path, tools, "ruff==1\n")
    again = install(tmp_path, tools, "ruff==1\n")
    changed = install(tmp_path, tools, "ruff==2\n")
    assert (first.returncode, again.returncode, changed.returncode) == (0, 0, 0), changed.stderr
    assert first.stdout == again.stdout != changed.stdout
    assert hashlib.sha256(b"ruff==2\n").hexdigest()[:12] in changed.stdout
    assert len(log.read_text().splitlines()) == 2


def test_interrupted_install_is_retried(tmp_path):
    (tmp_path / "home").mkdir()
    tools, log = fake_venv(tmp_path)
    assert install(tmp_path, tools, "ruff==1\n", FAIL_INSTALL="1").returncode != 0
    assert install(tmp_path, tools, "ruff==1\n").returncode == 0
    assert len(log.read_text().splitlines()) == 2


@pytest.mark.parametrize(
    ("step_name", "command"),
    [("Upload Python and C line coverage to Codacy", "codacy-coverage-reporter"),
     ("Upload ShellCheck and Ruff findings to Codacy", "codacy-cli/node_modules/.bin/codacy-analysis")],
)
@pytest.mark.parametrize("used", ["CODACY_PROJECT_TOKEN", "CODACY_API_TOKEN"])
def test_codacy_gets_only_the_configured_token(tmp_path, step_name, command, used):
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["codacy"]["steps"]
    run = next(step["run"] for step in steps if step.get("name") == step_name)
    tool = tmp_path / command
    tool.parent.mkdir(parents=True, exist_ok=True)
    tool.write_text("#!/bin/sh\nenv > \"$RUNNER_TEMP/seen\"\n")
    tool.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path), "GITHUB_SHA": "0" * 40,
           "GITHUB_REPOSITORY": "o/r", "GITHUB_REPOSITORY_OWNER": "o",
           "CODACY_PROJECT_TOKEN": "", "CODACY_API_TOKEN": "", used: "secret"}
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", run], env=env, capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    seen = [line for line in (tmp_path / "seen").read_text().splitlines()
            if line.startswith(("CODACY_PROJECT_TOKEN", "CODACY_API_TOKEN"))]
    assert seen == [f"{used}=secret"]


def test_kernel_baseline_is_a_commit_not_a_release_tag():
    """Semgrep runs `git diff --merge-base verify-base`, which rejects an annotated tag."""
    script = (ROOT / "bin/assemble-sources.sh").read_text(encoding="utf-8")
    targets = re.findall(r'tag -f (?:verify-base|"\$upstream_tag") "(refs/tags/[^"]+)"', script)
    assert len(targets) == 2
    assert all(target.endswith("^{commit}") for target in targets), targets


def test_patch_rot_sandbox_resolves_alternatives():
    """Ubuntu's /usr/bin/cc is a link through /etc/alternatives; a fixup compiles with it."""
    sandbox = (ROOT / ".github/scripts/patch-rot-sandbox.sh").read_text(encoding="utf-8")
    assert "--ro-bind /etc/alternatives /etc/alternatives" in sandbox


def test_coverage_step_names_real_tests_and_uploads_every_checked_report():
    workflow = (ROOT / ".github/workflows/verify-assembled.yml").read_text(encoding="utf-8")
    start = workflow.index("name: Measure host test coverage for SonarQube")
    step = workflow[start:workflow.index("name: Authenticate with SonarQube", start)]
    tests = re.findall(r"(?<![\w/])tests/\w+\.py", step)
    assert len(tests) == len(set(tests)) and all((ROOT / name).is_file() for name in tests)
    checked = re.findall(r"work/verify-report/\w+-coverage\.xml", step.split("ci-check-coverage.py")[1])
    uploaded = re.search(r"-Dsonar\.coverageReportPaths=(\S+)", workflow).group(1).split(",")
    assert checked[0].endswith("/python-coverage.xml") and checked[1:] == uploaded


def test_coverage_exclusions_are_exact_and_never_hide_a_measured_file():
    settings = dict(line.split("=", 1) for line in
                    (ROOT / "sonar-project.properties").read_text(encoding="utf-8").splitlines()
                    if "=" in line and not line.startswith("#"))
    excluded = settings["sonar.coverage.exclusions"].split(",")
    for entry in excluded:
        path = ROOT / entry.removesuffix("/**")
        assert path.is_dir() if entry.endswith("/**") else path.is_file(), entry
    workflow = (ROOT / ".github/workflows/verify-assembled.yml").read_text(encoding="utf-8")
    measured = re.search(r"-Dsonar\.coverageReportPaths=(\S+)", workflow).group(1).split(",")
    names = {Path(report).name.removesuffix("-coverage.xml") for report in measured}
    assert not names & {Path(entry).stem for entry in excluded}


def test_publishing_never_deletes_older_releases():
    # Each release keeps the source and notices that belong to its image.
    workflow = (ROOT / ".github/workflows/auto-build.yml").read_text(encoding="utf-8")
    assert "delete-older-releases" not in workflow
    assert "gh release delete" not in workflow
