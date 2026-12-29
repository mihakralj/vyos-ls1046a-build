import json
from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.host
SCRIPT = Path(__file__).resolve().parents[1] / "bin/ci-check-coderabbit.py"
VERIFY = Path(__file__).resolve().parents[1] / "bin/verify-assembled.sh"


@pytest.mark.parametrize(
    ("status", "targets", "expected"),
    [
        ("ran", [{"target": "repo", "status": "review_completed"}], 0),
        ("skipped", [], 1),
        ("ran", [], 1),
        ("ran", [{"target": "repo", "status": "incomplete"}], 1),
        ("ran", [{"target": "repo", "status": "review_completed"},
                 {"target": "vyos-1x", "status": "error"}], 1),
    ],
)
def test_required_review_requires_all_targets_completed(tmp_path, status, targets, expected):
    report = tmp_path / "verify-results.json"
    report.write_text(json.dumps({"coderabbit": {"status": status, "targets": targets}}))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), report.name],
        cwd=tmp_path, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == expected, result.stderr


def test_rejects_report_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report = tmp_path / "verify-results.json"
    report.write_text(json.dumps({
        "coderabbit": {
            "status": "ran",
            "targets": [{"target": "repo", "status": "review_completed"}],
        },
    }))

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(report)],
        cwd=workspace, capture_output=True, text=True, timeout=5,
    )

    assert result.returncode != 0


@pytest.mark.parametrize("error_first", [True, False])
@pytest.mark.parametrize("error_status", ["error", "review_completed"])
def test_review_error_is_not_hidden_by_completion(tmp_path, error_first, error_status):
    review_dir = tmp_path / "raw" / "coderabbit"
    review_dir.mkdir(parents=True)
    events = [
        {"type": "error", "status": error_status, "message": "review failed"},
        {"type": "complete", "status": "review_completed"},
    ]
    if not error_first:
        events.reverse()
    (review_dir / "repo.ndjson").write_text(
        "".join(json.dumps(event) + "\n" for event in events)
    )
    script = VERIFY.read_text()
    parser = script.split("# 5. Parse CodeRabbit NDJSON streams (if any)\n", 1)[1]
    parser = parser.split("# Strip internal _dedup key", 1)[0]
    scope = {
        "report": tmp_path, "repo_root": tmp_path, "assembled": tmp_path,
        "json": json, "cr_status": "ran", "cr_reason": "", "fail_on_cr": "none",
    }

    exec(compile(parser, str(VERIFY), "exec"), scope)

    assert scope["cr_status"] == "incomplete"
    assert scope["cr_reviews"][0]["status"] == "error"


GIT = ["git", "-c", "user.name=T", "-c", "user.email=t@example.com"]


def commit(repo, files, *tags):
    """Write files (None deletes), commit them and move the tags there."""
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run([*GIT, "init", "-q", "."], cwd=repo, check=True)
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink()
        else:
            path.write_text(text)
    subprocess.run([*GIT, "add", "-A"], cwd=repo, check=True)
    subprocess.run([*GIT, "commit", "-q", "--allow-empty", "-m", "x"], cwd=repo, check=True)
    for tag in tags:
        subprocess.run([*GIT, "tag", "-f", tag], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def sources(tmp_path):
    """A release that changes the kernel, vyos-1x and the repository on a newer upstream."""
    for tree in ("linux", "vyos-1x"):
        repo = tmp_path / "assembled" / tree
        commit(repo, {"patched.c": "old\n", "dropped.c": "stock\n", "upstream.c": "1\n"}, "verify-baseline-base")
        commit(repo, {"patched.c": "ours 1\n", "dropped.c": "ours\n"}, "verify-baseline")
        subprocess.run([*GIT, "checkout", "-q", "verify-baseline-base"], cwd=repo, check=True)
        commit(repo, {"upstream.c": "2\n"}, "verify-base")
        commit(repo, {"patched.c": "ours 2\n", "new.c": "new\n"}, "verify-assembled")
    (tmp_path / "assembled/assembly-manifest.json").write_text('{"baseline_ref": "base"}')
    commit(tmp_path / "repo", {"bin/x.sh": "1\n"}, "base")
    commit(tmp_path / "repo", {
        "bin/x.sh": "2\n", "data/vyos-1x-001-a.patch": "p\n", "data/vyos-1x-files/a.py": "p\n",
        "data/vyos-build-001-a.patch": "p\n", "kernel/common/patches/board/1.patch": "p\n",
        "kernel/common/files/a.c": "p\n", "kernel/fdo/oot-modules/fdo/a.c": "p\n", "kernel/AGENTS.md": "p\n",
    })
    return tmp_path


def run_review(tmp_path, *, login=True, remaining=3, review_exit=0, required=1):
    """Run the CodeRabbit section of verify-assembled.sh against a fake CLI."""
    report = tmp_path / "report"
    report.mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    usage = json.dumps({"includedReviews": {"remaining": remaining, "limit": 3}}) if remaining is not None else "?"
    cli = tools / "coderabbit"
    cli.write_text(f"""#!/bin/sh
[ -z "${{CODERABBIT_KEY+x}}${{CODERABBIT_API_KEY+x}}" ] || echo key-leaked >> {tmp_path}/leaks
case "$1" in
    auth) echo '{{"authenticated": {str(login).lower()}}}'; exit ;;
    usage) echo '{usage}'; exit ;;
esac
for base do :; done
{{ echo "$@"; git remote get-url origin; git diff --name-status "$base" HEAD; git status --short; echo; }} >> {tmp_path}/calls
git show "$base:upstream.c" >> {tmp_path}/upstream 2>/dev/null
echo '{{"type":"complete","status":"review_completed"}}'
exit {review_exit}
""")
    cli.chmod(0o755)
    (tmp_path / "repo/bin").mkdir(exist_ok=True)
    section = VERIFY.read_text().split("# ── 8. Optional: Run CodeRabbit", 1)[1].split("\n", 1)[1]
    section = section.split("# ── 8c. Optional: Prepare SonarQube", 1)[0]
    section = section.replace("$REPO_ROOT/bin/", f"{VERIFY.parent}/")
    script = (
        f"set -euo pipefail\nhdr() {{ :; }}\nRUN_CODERABBIT=1\nREQUIRE_CODERABBIT={required}\n"
        f"REPO_ROOT='{tmp_path}/repo'\nREPORT_DIR='{report}'\nASSEMBLED_DIR='{tmp_path}/assembled'\n" + section
        + '\necho "STATUS=$CR_STATUS"\n'
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "GITHUB_ACTIONS": "true",
             "CODERABBIT_API_KEY": "k"},
    )
    calls = tmp_path / "calls"
    assert not (tmp_path / "leaks").exists()
    assert not list((tmp_path / "assembled").glob(".coderabbit-*"))
    return done, calls.read_text().split("\n\n")[:-1] if calls.exists() else []


def test_release_review_covers_patched_sources_and_the_repository(sources):
    done, calls = run_review(sources)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 3
    for call in calls:
        command, origin, *_ = call.splitlines()
        assert "--use-credits" not in command and "--api-key" not in command
        assert origin == "https://github.com/hw-offload/vyos-ls1046a-build.git"
    # A dropped patch is our change; the newer upstream file is not.
    ours = ["M\tdropped.c", "A\tnew.c", "M\tpatched.c"]
    assert [call.splitlines()[2:] for call in calls[:2]] == [ours, ours]
    assert (sources / "upstream").read_text() == "2\n2\n"
    # Files that reach the patched trees are not reviewed twice; vyos-build has no review of its own.
    assert calls[2].splitlines()[2:] == ["M\tbin/x.sh", "A\tdata/vyos-build-001-a.patch", "A\tkernel/AGENTS.md"]
    assert sorted(f.name for f in (sources / "report/raw/coderabbit").glob("*.ndjson")) == [
        "linux.ndjson", "repo.ndjson", "vyos-1x.ndjson"]


def test_review_leaves_the_sources_as_they_were(sources):
    repos = [sources / "repo", sources / "assembled/linux", sources / "assembled/vyos-1x"]

    def state():
        return [subprocess.run("git rev-parse HEAD; git status --short; git remote; git for-each-ref", shell=True,
                               cwd=repo, capture_output=True, text=True, check=True).stdout for repo in repos]

    before = state()
    assert run_review(sources)[0].returncode == 0
    assert state() == before


def test_unchanged_tree_needs_no_review(sources):
    commit(sources / "assembled/linux", {}, "verify-baseline", "verify-baseline-base", "verify-base")
    done, calls = run_review(sources, remaining=2)
    assert done.returncode == 0, done.stderr
    assert len(calls) == 2


@pytest.mark.parametrize(("setup", "options", "message"), [
    ("", {"login": False}, "not logged in"),
    ("", {"remaining": 2}, "3 reviews needed, 2 of 3 included reviews left"),
    ("many", {}, "repo: 303 files changed, the limit is 300"),
    ("no baseline", {}, "vyos-1x: 'verify-baseline' is missing"),
])
def test_review_that_cannot_complete_never_starts(sources, setup, options, message):
    if setup == "many":
        commit(sources / "repo", {f"tests/f{number}": "x\n" for number in range(300)})
    elif setup:
        subprocess.run([*GIT, "tag", "-d", "verify-baseline"], cwd=sources / "assembled/vyos-1x", check=True)
    done, calls = run_review(sources, **options)
    assert done.returncode != 0
    assert calls == []
    assert message in done.stderr


def test_optional_review_that_cannot_start_is_incomplete(sources):
    done, calls = run_review(sources, remaining=0, required=0)
    assert done.returncode == 0 and calls == []
    assert "STATUS=incomplete" in done.stdout


def test_unknown_allowance_does_not_stop_the_review(sources):
    done, calls = run_review(sources, remaining=None)
    assert done.returncode == 0 and len(calls) == 3
    assert "reviews left: unknown" in done.stdout


def test_failed_review_is_recorded_as_an_error(sources):
    done, _ = run_review(sources, review_exit=3)
    assert done.returncode == 0
    events = (sources / "report/raw/coderabbit/linux.ndjson").read_text().splitlines()
    assert json.loads(events[-1])["type"] == "error"


def test_findings_in_one_patch_are_all_kept(tmp_path):
    script = VERIFY.read_text()
    function = "def add_finding(" + script.split("def add_finding(", 1)[1].split("\n# 1. Parse ShellCheck", 1)[0]
    scope = {"findings": [], "changed_lines_map": {}, "normalize_path": lambda path: ("linux", path),
             "attribute_assembled_path": lambda *_: ("kernel/common/patches/board/1.patch", 1, "applied: 1.patch")}
    exec(compile(function, str(VERIFY), "exec"), scope)
    for line, message in ((3, "a"), (9, "b"), (9, "b")):
        scope["add_finding"]("CodeRabbit", "warning", "net/a.c", line, "CR-MAJOR", message)
    assert [(f["line"], f["message"]) for f in scope["findings"]] == [(3, "a"), (9, "b")]


def test_no_workflow_uses_a_coderabbit_key():
    for workflow in (VERIFY.parents[1] / ".github/workflows").glob("*.yml"):
        assert "secrets.CODERABBIT" not in workflow.read_text(), workflow.name


BASELINE = """
set -euo pipefail
REPO_ROOT=. OUT_DIR=. VB_DIR=vb V1X_DIR=v1x LINUX_DIR=linux BASELINE_REF=base BASE_WT=wt
RESOLVED_VB_COMMIT=newvb RESOLVED_VYOS1X_COMMIT=newv1x RESOLVED_KVER=6.18.70 RESOLVED_KREV=1
base_vb=oldvb base_v1x=oldv1x base_kver=6.18.68 base_krev=1
git() { :; }
assemble_from_source_root() { echo "try $4 $5 $6"; [ "$4 $6" = "$GOOD" ]; echo assembled; }
"""


@pytest.mark.parametrize(("good", "tries"), [
    ("newvb 6.18.70", 1), ("oldvb 6.18.70", 2), ("oldvb 6.18.68", 3), ("none", 3),
])
def test_baseline_prefers_the_target_upstream_and_notices_failures(good, tries):
    script = (VERIFY.parent / "assemble-sources.sh").read_text()
    block = script.split("    # Assemble the baseline on the target's upstream versions", 1)[1].split("    cleanup_wt\n", 1)[0]
    done = subprocess.run(["bash", "-c", BASELINE + "#" + block], capture_output=True, text=True, timeout=10,
                          env={"PATH": "/usr/bin:/bin", "GOOD": good}, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.count("try ") == tries
    assert done.stdout.count("assembled") == (good != "none")
    assert ("no delta is available" in done.stderr) == (good == "none")


def test_builds_review_only_on_request():
    root = VERIFY.parents[1]
    build = (root / ".github/workflows/auto-build.yml").read_text()
    assert 'if [ "$RUN_CR_INPUT" = "true" ]; then' in build
    assert "IS_PUBLISH_REF" not in build
