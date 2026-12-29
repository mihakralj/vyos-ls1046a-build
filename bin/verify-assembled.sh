#!/usr/bin/env bash
# verify-assembled.sh — Pre-compile verification gate over the assembled final
# source trees (linux + fdo.ko, vyos-1x, vyos-build + includes.chroot) and
# first-party scripts in this repository.
#
# Runs:
#   1. ShellCheck  — Bash/sh correctness on repo scripts + assembled chroot/hooks
#   2. Ruff        — Python syntax/undefined-name hard gate + bugbear/security checks
#                    on repo Python + assembled vyos-1x & chroot Python scripts
#   3. Semgrep CE  — AST & silicon/VyOS invariant scan (--baseline-commit verify-base)
#                    across assembled linux (+ fdo.ko), vyos-1x, and vyos-build
#   4. VyOS config — Validates board/vyos-config/config.boot.* brace/comment rules
#   5. CodeRabbit  — Optional (--coderabbit) semantic AI review of the no-PR branch
#                    delta (e.g. rolling vs origin/main, or main vs HEAD^1) across
#                    both this repo and the assembled C/Python/XML post-patch trees
#   6. SonarCloud  — Optional (--prepare-sonar / --sonar) stages deduplicated
#                    assembled files + Kbuild compile_commands.json + sonar.sarif
#                    for SonarQube Cloud CFamily/Python/Bash analysis (OIDC in CI)
#
# Outputs:
#   $REPORT_DIR/summary.md          Markdown report (also appended to $GITHUB_STEP_SUMMARY)
#   $REPORT_DIR/verify-results.json Structured summary & attributed findings
#   $REPORT_DIR/merged.sarif        Repo-anchored SARIF for GitHub Code Scanning
#   $REPORT_DIR/sonar.sarif         Staged-tree SARIF for SonarQube Cloud import
#   $REPORT_DIR/coderabbit.md       CodeRabbit CLI findings (when --coderabbit runs)
#
# Usage:
#   bin/verify-assembled.sh [options]
#
# Options:
#   --assembled-dir DIR     Assembled workspace (default: $REPO_ROOT/work/assembled)
#   --report-dir DIR        Report output dir (default: $ASSEMBLED_DIR/verify-report)
#   --skip-assemble         Reuse existing $ASSEMBLED_DIR without re-running assembler
#   --pinned                Assemble using resolved per-build inputs
#   --skip-kconfig          Pass --skip-kconfig to assemble-sources.sh
#   --source-ref REF        Assemble from committed git REF instead of working tree
#   --semgrep-registry      Also run Semgrep registry packs (p/c, p/python, r/bash)
#   --coderabbit            Enable CodeRabbit CLI delta review against baseline ref
#   --baseline-ref REF      Baseline git ref for delta review (default: auto origin/main or HEAD^1)
#   --require-coderabbit    Fail if CodeRabbit CLI or authentication is unavailable
#   --fail-on-cr LEVEL      Fail build on CodeRabbit severity: critical|major|none (default: none)
#   --prepare-sonar         Stage work/sonar-staged + compile_commands.json + sonar.sarif
#   --sonar                 Prepare Sonar workspace and run sonar-scanner CLI (uses SONAR_TOKEN)
#   -h, --help              Show this help
set -euo pipefail

export CCACHE_DISABLE=1

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ASSEMBLED_DIR="${REPO_ROOT}/work/assembled"
REPORT_DIR=""
SKIP_ASSEMBLE=0
PINNED=0
SKIP_KCONFIG=0
SOURCE_REF=""
SEMGREP_REGISTRY="${VERIFY_SEMGREP_REGISTRY:-0}"
RUN_CODERABBIT="${VERIFY_CODERABBIT:-0}"
REQUIRE_CODERABBIT=0
BASELINE_REF=""
FAIL_ON_CR="${VERIFY_FAIL_ON_CR:-none}"
PREPARE_SONAR="${VERIFY_PREPARE_SONAR:-0}"
RUN_SONAR="${VERIFY_SONAR:-0}"

while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --assembled-dir)
            ASSEMBLED_DIR="${2:?--assembled-dir requires DIR}"
            shift 2
            ;;
        --report-dir)
            REPORT_DIR="${2:?--report-dir requires DIR}"
            shift 2
            ;;
        --skip-assemble)
            SKIP_ASSEMBLE=1
            shift
            ;;
        --pinned)
            PINNED=1
            shift
            ;;
        --skip-kconfig)
            SKIP_KCONFIG=1
            shift
            ;;
        --source-ref)
            SOURCE_REF="${2:?--source-ref requires REF}"
            shift 2
            ;;
        --semgrep-registry)
            SEMGREP_REGISTRY=1
            shift
            ;;
        --coderabbit)
            RUN_CODERABBIT=1
            shift
            ;;
        --baseline-ref)
            BASELINE_REF="${2:?--baseline-ref requires REF}"
            shift 2
            ;;
        --require-coderabbit)
            RUN_CODERABBIT=1
            REQUIRE_CODERABBIT=1
            shift
            ;;
        --fail-on-cr)
            FAIL_ON_CR="${2:?--fail-on-cr requires critical|major|none}"
            shift 2
            ;;
        --prepare-sonar)
            PREPARE_SONAR=1
            shift
            ;;
        --sonar)
            PREPARE_SONAR=1
            RUN_SONAR=1
            shift
            ;;
        -h|--help)
            sed -n '2,39p' "$0" | sed 's/^# \?//'
            exit 0
            ;;
        *)
            echo "ERROR: unknown option '$1' (try --help)" >&2
            exit 2
            ;;
    esac
done

[[ -n "$REPORT_DIR" ]] || REPORT_DIR="${ASSEMBLED_DIR}/verify-report"

hdr() { printf '\n━━━ %s ━━━\n' "$*"; }

# ── 1. Bootstrap verification CLI tools ────────────────────────────────
hdr "Bootstrapping verification tools (ShellCheck, Ruff, Semgrep CE)"
VERIFY_BIN_DIR="$(bash "$REPO_ROOT/bin/ci-install-verify-tools.sh" --print-bin)"
export PATH="${VERIFY_BIN_DIR}:$PATH"

SHELLCHECK_BIN="$(command -v shellcheck)"
RUFF_BIN="${VERIFY_BIN_DIR}/ruff"
SEMGREP_BIN="${VERIFY_BIN_DIR}/semgrep"

echo "  shellcheck: $($SHELLCHECK_BIN --version | awk '/^version:/ {print $2}')"
echo "  ruff:       $($RUFF_BIN --version)"
echo "  semgrep:    $($SEMGREP_BIN --version)"

# ── 2. Assemble post-patch sources (unless --skip-assemble) ────────────
if [[ "$SKIP_ASSEMBLE" -eq 0 ]] || [[ ! -f "$ASSEMBLED_DIR/assembly-manifest.json" ]]; then
    hdr "Assembling post-patch pre-compile source trees"
    asm_args=(--out "$ASSEMBLED_DIR")
    [[ "$PINNED" -eq 1 ]] && asm_args+=(--pinned)
    [[ "$SKIP_KCONFIG" -eq 1 ]] && asm_args+=(--skip-kconfig)
    [[ -n "$SOURCE_REF" ]] && asm_args+=(--source-ref "$SOURCE_REF")
    if [[ "$RUN_CODERABBIT" -eq 1 ]]; then
        if [[ -n "$BASELINE_REF" ]]; then
            asm_args+=(--with-baseline "$BASELINE_REF")
        else
            asm_args+=(--with-baseline)
        fi
    fi
    bash "$REPO_ROOT/bin/assemble-sources.sh" "${asm_args[@]}"
else
    hdr "Reusing existing assembled source trees at $ASSEMBLED_DIR"
fi

rm -rf "$REPORT_DIR"
mkdir -p "$REPORT_DIR/raw"

# ── 3. Collect exact target file lists (repo + assembled touched files) ─
python3 - "$REPO_ROOT" "$ASSEMBLED_DIR" "$REPORT_DIR" <<'PY'
import pathlib, subprocess, sys

repo_root = pathlib.Path(sys.argv[1])
assembled = pathlib.Path(sys.argv[2])
report = pathlib.Path(sys.argv[3])

def shebang_interp(path: pathlib.Path) -> str:
    try:
        with path.open("rb") as f:
            first = f.readline(160).decode("utf-8", "ignore").strip()
    except OSError:
        return ""
    if not first.startswith("#!"):
        return ""
    parts = first[2:].strip().split()
    if not parts:
        return ""
    exe = pathlib.Path(parts[0]).name
    if exe == "env":
        for tok in parts[1:]:
            if not tok.startswith("-") and "=" not in tok:
                return pathlib.Path(tok).name
        return ""
    return exe

def classify_script(path: pathlib.Path) -> str:
    if not path.is_file() or path.is_symlink():
        return ""
    if path.suffix in (".c", ".h", ".xml", ".toml", ".json", ".yaml", ".yml", ".md", ".patch", ".conf", ".service", ".rules", ".tmpfiles", ".dts"):
        return ""
    interp = shebang_interp(path)
    if interp.startswith("python"):
        return "python"
    if interp in ("sh", "bash", "dash", "ksh"):
        return "shell"
    if interp:
        return ""
    if path.suffix == ".py":
        return "python"
    if path.suffix == ".sh":
        return "shell"
    return ""

shell_targets = []
py_targets = []

# First-party repo files (excluding imported upstream tests/ fixture corpus to keep signal focused on build/board/fixups).
r = subprocess.run(
    ["git", "-C", str(repo_root), "ls-files", "bin", "board", "data/hooks", "data/vyos-1x-files", "kernel/common/scripts", "kernel/fdo", ".github/scripts"],
    capture_output=True, text=True, check=True,
)
for rel in r.stdout.splitlines():
    # Skip vendored upstream Linux kernel YNL tree and ad-hoc lab bench harnesses
    # (matches board/ynl/VENDORED.md and sonar-project.properties).
    if rel.startswith(("board/ynl/", "bin/testrig", "bin/trex/", "bin/m2-stepwise-verify.sh", "bin/ask-vendor-ladder-sampler.sh", "bin/verify-106-offload.sh")):
        continue
    p = repo_root / rel
    kind = classify_script(p)
    if kind == "shell":
        shell_targets.append(str(p))
    elif kind == "python":
        py_targets.append(str(p))

# Assembled touched files in vyos-1x and vyos-build.
for tree_name in ("vyos-1x", "vyos-build"):
    manifest = assembled / "manifests" / f"{tree_name}-touched.txt"
    tree_dir = assembled / tree_name
    if not manifest.exists():
        continue
    for rel in manifest.read_text().splitlines():
        if rel.startswith("data/live-build-config/includes.chroot/usr/share/ynl/"):
            continue
        p = tree_dir / rel
        kind = classify_script(p)
        if kind == "shell":
            shell_targets.append(str(p))
        elif kind == "python":
            py_targets.append(str(p))

(report / "raw" / "shell-targets.txt").write_text("\n".join(sorted(set(shell_targets))) + ("\n" if shell_targets else ""))
(report / "raw" / "python-targets.txt").write_text("\n".join(sorted(set(py_targets))) + ("\n" if py_targets else ""))
print(f"  collected {len(set(shell_targets))} shell targets and {len(set(py_targets))} python targets")
PY

# ── 4. Run ShellCheck ──────────────────────────────────────────────────
hdr "[1/5] Running ShellCheck"
SC_JSON="$REPORT_DIR/raw/shellcheck.json"
if [[ -s "$REPORT_DIR/raw/shell-targets.txt" ]]; then
    # Capture warnings + errors in JSON; Python post-processor gates hard fail on severity == "error".
    xargs -d '\n' -a "$REPORT_DIR/raw/shell-targets.txt" \
        "$SHELLCHECK_BIN" --format=json1 --severity=warning --external-sources \
        > "$SC_JSON" || true
else
    printf '{"comments":[]}\n' > "$SC_JSON"
fi

# ── 5. Run Ruff ────────────────────────────────────────────────────────
hdr "[2/5] Running Ruff (fatal/undefined-name gate + bugbear/security audit)"
RUFF_FATAL_JSON="$REPORT_DIR/raw/ruff-fatal.json"
RUFF_AUDIT_JSON="$REPORT_DIR/raw/ruff-audit.json"
if [[ -s "$REPORT_DIR/raw/python-targets.txt" ]]; then
    xargs -d '\n' -a "$REPORT_DIR/raw/python-targets.txt" \
        "$RUFF_BIN" check --no-cache --output-format=json \
        --select E9,F63,F7,F82 \
        > "$RUFF_FATAL_JSON" || true
    xargs -d '\n' -a "$REPORT_DIR/raw/python-targets.txt" \
        "$RUFF_BIN" check --no-cache --output-format=json \
        --select B,S102,S103,S307,S506,S602 \
        --ignore B905 \
        --extend-per-file-ignores "bin/test-*.py:S102,/**/bin/test-*.py:S102" \
        --extend-per-file-ignores "bin/kernel-fixups/F_*.py:B007,/**/bin/kernel-fixups/F_*.py:B007" \
        --extend-per-file-ignores "**/src/conf_mode/*.py:B007,/**/src/conf_mode/*.py:B007" \
        > "$RUFF_AUDIT_JSON" || true
else
    printf '[]\n' > "$RUFF_FATAL_JSON"
    printf '[]\n' > "$RUFF_AUDIT_JSON"
fi

# ── 6. Run Semgrep CE across assembled trees + repo scripts ────────────
hdr "[3/5] Running Semgrep CE (--baseline-commit verify-base)"
# Run one Semgrep pass and record its exit code; the report blocks on a pass
# that failed or read no files.
run_semgrep_pass() {
    local name="$1" dir="$2" rc=0
    shift 2
    # Ensure Semgrep CE runs locally even if SEMGREP_APP_TOKEN is exported;
    # token-authenticated cloud runs require `semgrep ci`.
    (cd "$dir" && env -u SEMGREP_APP_TOKEN "$SEMGREP_BIN" scan --json --quiet "$@") \
        > "$REPORT_DIR/raw/semgrep-${name}.json" || rc=$?
    printf '%s\n' "$rc" > "$REPORT_DIR/raw/semgrep-${name}.rc"
}

# The repository rules and the registry packs run separately: a dead pack or a
# slow registry rule must not stop the repository rules. Threshold 0 keeps
# Semgrep from dropping a file after repeated rule timeouts.
run_semgrep_tree() {
    local name="$1" dir="$2" packs="$3" pack
    shift 3
    # ShellCheck covers shell style, so skip the packs' style notes.
    local -a registry_args=(--severity WARNING --severity ERROR
        --exclude-rule bash.lang.best-practice.useless-cat.useless-cat)
    echo "  scanning $name ($dir)..."
    run_semgrep_pass "$name" "$dir" --metrics=off --timeout 30 --timeout-threshold 0 \
        --config "$REPO_ROOT/.semgrep/ls1046a.yaml" "$@"
    if [[ "$SEMGREP_REGISTRY" == "1" ]]; then
        for pack in $packs; do
            registry_args+=(--config "$pack")
        done
        run_semgrep_pass "${name}-registry" "$dir" --timeout-threshold 0 "${registry_args[@]}" "$@"
    fi
}

run_semgrep_tree "linux"      "$ASSEMBLED_DIR/linux"      "p/c"      --baseline-commit verify-base .
run_semgrep_tree "vyos-1x"    "$ASSEMBLED_DIR/vyos-1x"    "p/python" --baseline-commit verify-base .
run_semgrep_tree "vyos-build" "$ASSEMBLED_DIR/vyos-build" "r/bash"   --baseline-commit verify-base .

# Also scan first-party bin/ and board/ directly in REPO_ROOT.
run_semgrep_tree "repo" "$REPO_ROOT" "r/bash p/python" \
    bin board/scripts data/hooks data/vyos-1x-files

# ── 7. Run VyOS config.boot & assembled XML schema sanity check ────────
hdr "[4/5] Running VyOS config.boot & XML interface-definition sanity check"
python3 - "$REPO_ROOT" "$ASSEMBLED_DIR" "$REPORT_DIR/raw/vyos-sanity.json" <<'PY'
import json, pathlib, re, sys, xml.etree.ElementTree as ET

repo_root = pathlib.Path(sys.argv[1])
assembled = pathlib.Path(sys.argv[2])
out_path = pathlib.Path(sys.argv[3])
issues = []

# 1. data/AGENTS.md invariant: default configs must have balanced braces and no
#    comments inside {} blocks.
for cfg in sorted((repo_root / "board" / "vyos-config").glob("config.boot.*")):
    depth = 0
    for lineno, raw in enumerate(cfg.read_text(errors="replace").splitlines(), 1):
        stripped = raw.strip()
        if depth > 0 and (stripped.startswith("#") or stripped.startswith("/*") or stripped.startswith("//")):
            if not stripped.startswith("/* Warning: Do not remove"):
                issues.append({
                    "severity": "error",
                    "file": str(cfg.relative_to(repo_root)),
                    "line": lineno,
                    "rule": "vyos-config-comment-inside-block",
                    "message": f"Comment inside '{{}}' config block violates VyOS config parser rules: {stripped[:80]}",
                })
        # Count braces outside quoted strings
        unquoted = re.sub(r'"([^"\\]|\\.)*"|\'([^\'\\]|\\.)*\'', "", raw)
        depth += unquoted.count("{") - unquoted.count("}")
        if depth < 0:
            issues.append({
                "severity": "error",
                "file": str(cfg.relative_to(repo_root)),
                "line": lineno,
                "rule": "vyos-config-unbalanced-braces",
                "message": "Unmatched closing '}' in VyOS config file",
            })
            depth = 0
    if depth != 0:
        issues.append({
            "severity": "error",
            "file": str(cfg.relative_to(repo_root)),
            "line": 1,
            "rule": "vyos-config-unbalanced-braces",
            "message": f"Unclosed '{{' braces at EOF (net depth={depth})",
        })

# 2. Assembled vyos-1x touched XML definitions: ensure stacked patches produced
#    well-formed XML with no duplicate sibling node names.
v1x_touched = assembled / "manifests" / "vyos-1x-touched.txt"
v1x_dir = assembled / "vyos-1x"
if v1x_touched.exists():
    for rel in v1x_touched.read_text().splitlines():
        if not (rel.endswith(".xml") or rel.endswith(".xml.in")):
            continue
        xml_file = v1x_dir / rel
        if not xml_file.is_file():
            continue
        txt = xml_file.read_text(errors="replace")
        # Strip valid preprocessor #include lines used in *.xml.in before XML parse.
        cleaned = re.sub(r"(?m)^\s*#include\s+.*$", "", txt)
        try:
            root = ET.fromstring(cleaned)
        except ET.ParseError as exc:
            line = getattr(exc, "position", (1, 0))[0]
            issues.append({
                "severity": "error",
                "file": f"vyos-1x/{rel}",
                "line": line,
                "rule": "vyos-xml-malformed",
                "message": f"Stacked vyos-1x patches produced malformed XML: {exc}",
            })
            continue

        def walk_nodes(elem, path=""):
            seen = {}
            children = elem.find("children")
            container = children if children is not None else elem
            for child in container:
                if child.tag in ("node", "leafNode", "tagNode"):
                    n = child.attrib.get("name", "")
                    if not n:
                        continue
                    if n in seen:
                        issues.append({
                            "severity": "error",
                            "file": f"vyos-1x/{rel}",
                            "line": 1,
                            "rule": "vyos-xml-duplicate-node",
                            "message": f"Duplicate <{child.tag} name='{n}'> under '{path or '/'}' after patch stacking",
                        })
                    seen[n] = True
                    walk_nodes(child, f"{path}/{n}")
        walk_nodes(root)

out_path.write_text(json.dumps(issues, indent=2) + "\n")
print(f"  vyos sanity check: {len(issues)} issue(s)")
PY

# ── 8. Optional: Run CodeRabbit CLI delta review (no-PR workflow) ──────
CR_STATUS="skipped"
CR_REASON="not requested (pass --coderabbit to run)"
mkdir -p "$REPORT_DIR/raw/coderabbit"

if [[ "$RUN_CODERABBIT" -eq 1 ]]; then
    hdr "[5/5] Running CodeRabbit CLI delta review"
    CR_BIN="$(command -v coderabbit 2>/dev/null || true)"
    if [[ -z "$CR_BIN" ]] && [[ -x "${HOME:-/nonexistent}/.local/bin/coderabbit" ]]; then
        CR_BIN="${HOME}/.local/bin/coderabbit"
    fi

    if [[ -z "$CR_BIN" ]] || [[ ! -x "$CR_BIN" ]]; then
        CR_STATUS="unavailable"
        CR_REASON="CodeRabbit CLI binary not installed on host"
        echo "  WARN: $CR_REASON"
        [[ "$REQUIRE_CODERABBIT" -eq 1 ]] && { echo "ERROR: --require-coderabbit set" >&2; exit 1; }
    else
        # Prefer an active host OAuth session (`coderabbit auth login` on persistent
        # self-hosted runner); otherwise use inline CODERABBIT_KEY / CODERABBIT_API_KEY
        # via `coderabbit review --api-key` without requiring a desktop keychain.
        auth_json="$("$CR_BIN" auth status --agent 2>/dev/null || true)"
        HOST_CR_AUTH=0
        if printf '%s' "$auth_json" | grep -q '"authenticated":[[:space:]]*true'; then
            HOST_CR_AUTH=1
        fi
        CR_INLINE_KEY=""
        if [[ "$HOST_CR_AUTH" -eq 0 ]] && [[ "${GITHUB_ACTIONS:-false}" == "true" ]]; then
            CR_INLINE_KEY="${CODERABBIT_KEY:-${CODERABBIT_API_KEY:-}}"
        fi

        if [[ "$HOST_CR_AUTH" -eq 0 ]] && [[ -z "$CR_INLINE_KEY" ]]; then
            CR_STATUS="unauthenticated"
            CR_REASON="CodeRabbit CLI is not authenticated (set secrets.CODERABBIT_KEY in CI or run 'coderabbit auth login' on runner)"
            echo "  WARN: $CR_REASON"
            [[ "$REQUIRE_CODERABBIT" -eq 1 ]] && { echo "ERROR: --require-coderabbit set" >&2; exit 1; }
        else
            CR_STATUS="ran"
            CR_REASON=""
            cr_auth_args=()
            # A login uses the plan's included reviews, up to 300 files each. An
            # API key can be billed: 3 credits per 50 files, one block per release.
            cr_max_files=300
            if [[ -n "$CR_INLINE_KEY" ]]; then
                cr_auth_args+=(--api-key "$CR_INLINE_KEY")
                cr_max_files=50
            fi
            RESOLVED_BASE_REF="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("baseline_ref",""))' "$ASSEMBLED_DIR/assembly-manifest.json")"
            if [[ "$REQUIRE_CODERABBIT" -eq 1 ]] && ! git -C "$REPO_ROOT" rev-parse --verify -q "${RESOLVED_BASE_REF}^{commit}" >/dev/null 2>&1; then
                echo "ERROR: required CodeRabbit baseline is unavailable" >&2
                exit 1
            fi

            # One review of the repo delta (rolling vs origin/main, or HEAD^1 when
            # already merged). The repo holds every patch and overlay, so the
            # assembled trees are not reviewed again. Never pass --use-credits.
            if [[ -n "$RESOLVED_BASE_REF" ]] && git -C "$REPO_ROOT" rev-parse --verify -q "${RESOLVED_BASE_REF}^{commit}" >/dev/null 2>&1; then
                mbase="$(git -C "$REPO_ROOT" merge-base "$RESOLVED_BASE_REF" HEAD)"
                if [[ "$mbase" == "$(git -C "$REPO_ROOT" rev-parse HEAD)" ]] && git -C "$REPO_ROOT" rev-parse --verify -q 'HEAD^1^{commit}' >/dev/null 2>&1; then
                    mbase="$(git -C "$REPO_ROOT" rev-parse 'HEAD^1^{commit}')"
                fi
                if [[ "$mbase" != "$(git -C "$REPO_ROOT" rev-parse HEAD)" ]]; then
                    cr_files="$(git -C "$REPO_ROOT" diff --name-only "$mbase" HEAD | wc -l)"
                    if (( cr_files > cr_max_files )); then
                        echo "ERROR: CodeRabbit review not started: ${cr_files} files changed, limit is ${cr_max_files}" >&2
                        exit 1
                    fi
                    echo "  reviewing repo delta (${cr_files} files) against ${mbase:0:12} ($RESOLVED_BASE_REF)..."
                    if ! (
                        cd "$REPO_ROOT"
                        "$CR_BIN" review --agent --committed "${cr_auth_args[@]}" --base-commit "$mbase" \
                            > "$REPORT_DIR/raw/coderabbit/repo.ndjson" 2>"$REPORT_DIR/raw/coderabbit/repo.err"
                    ); then
                        printf '%s\n' '{"type":"error","status":"error","message":"CodeRabbit CLI exited non-zero"}' >> "$REPORT_DIR/raw/coderabbit/repo.ndjson"
                    fi
                fi
            fi
        fi
    fi
else
    hdr "[5/5] CodeRabbit CLI skipped ($CR_REASON)"
fi

# ── 8c. Optional: Prepare SonarQube Cloud workspace & compile_commands.json ─
SONAR_DIR="${REPO_ROOT}/work/sonar-staged"
if [[ "$PREPARE_SONAR" -eq 1 ]]; then
    hdr "Preparing SonarQube Cloud workspace & Kbuild compile_commands.json"
    bash "$REPO_ROOT/bin/prepare-sonar-workspace.sh" \
        --assembled-dir "$ASSEMBLED_DIR" \
        --out-dir "$SONAR_DIR" \
        --verify-syntax
fi

# ── 9. Aggregate findings, attribute back to patches/fixups, emit SARIF + Markdown ──
hdr "Generating attributed verification report & SARIF"
EXIT_RC=0
python3 - "$REPO_ROOT" "$ASSEMBLED_DIR" "$REPORT_DIR" "$CR_STATUS" "$CR_REASON" "$FAIL_ON_CR" "$SEMGREP_REGISTRY" <<'PY' || EXIT_RC=$?
import json, os, pathlib, re, subprocess, sys

repo_root = pathlib.Path(sys.argv[1]).resolve()
assembled = pathlib.Path(sys.argv[2]).resolve()
report = pathlib.Path(sys.argv[3]).resolve()
cr_status = sys.argv[4]
cr_reason = sys.argv[5]
fail_on_cr = sys.argv[6]
semgrep_registry = sys.argv[7] == "1"

manifest = json.loads((assembled / "assembly-manifest.json").read_text())
findings = []  # unified dicts: tool, severity(error|warning|info), tree, file, line, rule, message, origin_repo_path, origin_line, attribution

# Compute added/modified line sets in verify-base..verify-assembled for vyos-1x
# and vyos-build so ShellCheck and Ruff apply the same baseline scoping as
# Semgrep (--baseline-commit verify-base) and skip untouched upstream lines.
changed_lines_map = {}
for tname in ("vyos-1x", "vyos-build"):
    trepo = assembled / tname
    if not (trepo / ".git").exists():
        continue
    file_lines = {}
    diff_out = subprocess.run(
        ["git", "-C", str(trepo), "diff", "-U0", "verify-base..verify-assembled"],
        capture_output=True, text=True,
    ).stdout
    cur_file = None
    for dln in diff_out.splitlines():
        if dln.startswith("+++ b/"):
            cur_file = dln[6:]
            file_lines.setdefault(cur_file, set())
        elif cur_file and dln.startswith("@@ "):
            m = re.search(r"\+(\d+)(?:,(\d+))?", dln)
            if m:
                start = int(m.group(1))
                cnt = int(m.group(2)) if m.group(2) is not None else 1
                for lno in range(start, start + max(cnt, 1)):
                    file_lines[cur_file].add(lno)
    changed_lines_map[tname] = file_lines

blame_cache = {}

def attribute_assembled_path(tree_name: str, rel_path: str, line: int):
    """Map a file inside work/assembled/<tree> back to its owning file/patch in repo_root."""
    if tree_name == "linux":
        if rel_path.startswith("drivers/net/fdo/"):
            sub = rel_path[len("drivers/net/fdo/"):]
            cand = repo_root / "kernel/fdo/oot-modules/fdo" / sub
            if cand.exists():
                return f"kernel/fdo/oot-modules/fdo/{sub}", line, "oot: fdo.ko"
        cand_common = repo_root / "kernel/common/files" / rel_path
        if cand_common.exists():
            return f"kernel/common/files/{rel_path}", line, "overlay: kernel/common/files"
        if rel_path == "arch/arm64/boot/dts/freescale/mono-gateway-dk.dts":
            return "board/dtb/mono-gateway-dk.dts", line, "dts: mono-gateway-dk.dts"
        if rel_path.startswith("drivers/leds/lp5812/"):
            sub = pathlib.Path(rel_path).name
            if (repo_root / "kernel/common/files/lp5812" / sub).exists():
                return f"kernel/common/files/lp5812/{sub}", line, "overlay: lp5812"
        if rel_path == "drivers/soc/fsl/fmd_shim/fsl_fmd_shim.c":
            return "kernel/common/files/fsl_fmd_shim.c", line, "overlay: fsl_fmd_shim.c"

    elif tree_name == "vyos-1x":
        cand_v1x = repo_root / "data/vyos-1x-files" / rel_path
        if cand_v1x.exists():
            return f"data/vyos-1x-files/{rel_path}", line, "overlay: data/vyos-1x-files"

    elif tree_name == "vyos-build":
        if rel_path.startswith("data/live-build-config/includes.chroot/usr/local/bin/"):
            bname = pathlib.Path(rel_path).name
            for cand_name in (bname, f"{bname}.py"):
                if (repo_root / "board/scripts" / cand_name).exists():
                    return f"board/scripts/{cand_name}", line, f"chroot: board/scripts/{cand_name}"
        if rel_path.startswith("data/live-build-config/hooks/live/"):
            bname = pathlib.Path(rel_path).name
            if (repo_root / "data/hooks" / bname).exists():
                return f"data/hooks/{bname}", line, f"hook: data/hooks/{bname}"

    # Query git commit history in the assembled tree for patch/fixup attribution.
    key = (tree_name, rel_path, line)
    if key in blame_cache:
        return blame_cache[key]

    tree_repo = assembled / tree_name
    subj = ""
    if (tree_repo / ".git").exists() and line >= 1:
        r = subprocess.run(
            ["git", "-C", str(tree_repo), "log", "-n", "1", "--format=%s", "verify-base..verify-assembled", f"-L{line},{line}:{rel_path}"],
            capture_output=True, text=True,
        )
        if r.returncode == 0 and r.stdout.strip():
            subj = r.stdout.splitlines()[0].strip()
        else:
            r2 = subprocess.run(
                ["git", "-C", str(tree_repo), "log", "-n", "1", "--format=%s", "verify-base..verify-assembled", "--", rel_path],
                capture_output=True, text=True,
            )
            subj = r2.stdout.splitlines()[0].strip() if r2.returncode == 0 and r2.stdout.strip() else ""

    repo_anchor = {
        "linux": "bin/ci-setup-kernel.sh",
        "vyos-1x": "bin/ci-setup-vyos1x.sh",
        "vyos-build": "bin/ci-setup-vyos-build.sh",
    }.get(tree_name, "bin/ci-resolve-trixie-inputs.py")

    if subj.startswith("applied: "):
        pname = subj[len("applied: "):].strip()
        for pdir in ("kernel/common/patches/board", "kernel/common/patches/fixes"):
            if (repo_root / pdir / pname).exists():
                repo_anchor = f"{pdir}/{pname}"
                break

    res = (repo_anchor, 1, subj or f"assembled:{tree_name}")
    blame_cache[key] = res
    return res

def normalize_path(raw_path: str):
    p = pathlib.Path(raw_path)
    if not p.is_absolute():
        p = (repo_root / p).resolve()
    else:
        p = p.resolve()

    for tname in ("linux", "vyos-1x", "vyos-build"):
        troot = (assembled / tname).resolve()
        try:
            rel = p.relative_to(troot).as_posix()
            return tname, rel
        except ValueError:
            pass
    try:
        rel = p.relative_to(repo_root).as_posix()
        return "repo", rel
    except ValueError:
        return "external", str(p)

def add_finding(tool, severity, raw_path, line, rule, message):
    tree, rel = normalize_path(raw_path)
    line = max(int(line or 1), 1)
    if tree in changed_lines_map and tool in ("ShellCheck", "Ruff"):
        allowed = changed_lines_map[tree].get(rel)
        if allowed is not None and line not in allowed:
            return
    if tree == "repo":
        origin_path, origin_line, attr = rel, line, "repo"
    elif tree in ("linux", "vyos-1x", "vyos-build"):
        origin_path, origin_line, attr = attribute_assembled_path(tree, rel, line)
    else:
        origin_path, origin_line, attr = "bin/ci-resolve-trixie-inputs.py", 1, tree

    # Deduplicate overlapping scan passes (e.g. board/scripts scanned in repo and includes.chroot)
    dedup_key = (tool, rule, origin_path, origin_line, rel if origin_path.startswith("bin/ci-setup-") else "")
    for existing in findings:
        if existing["_dedup"] == dedup_key:
            return
    findings.append({
        "_dedup": dedup_key,
        "tool": tool,
        "severity": severity,
        "tree": tree,
        "file": rel,
        "line": line,
        "rule": rule,
        "message": message.strip(),
        "origin_repo_path": origin_path,
        "origin_line": origin_line,
        "attribution": attr,
    })

# 1. Parse ShellCheck (gate blocking errors on SC1xxx syntax/parse errors; report SC2xxx/3xxx as warnings)
sc_data = json.loads((report / "raw" / "shellcheck.json").read_text())
for c in sc_data.get("comments", []):
    code = int(c.get("code") or 0)
    lvl = c.get("level", "warning")
    is_syntax_err = (lvl == "error") and (1000 <= code < 2000) and code not in (1090, 1091)
    sev = "error" if is_syntax_err else ("warning" if lvl in ("error", "warning") else "info")
    add_finding("ShellCheck", sev, c.get("file", ""), c.get("line", 1), f"SC{code}", c.get("message", ""))

# 2. Parse Ruff
for fname, sev in (("ruff-fatal.json", "error"), ("ruff-audit.json", "warning")):
    rdata = json.loads((report / "raw" / fname).read_text())
    for item in rdata:
        loc = item.get("location") or {}
        add_finding("Ruff", sev, item.get("filename", ""), loc.get("row", 1), item.get("code", "RUFF"), item.get("message", ""))

# 3. Parse Semgrep: repository rules, plus registry packs when requested.
scan_notes = []
# Host tests and bench tools run the compiler or board named in the environment.
harness = re.compile(r"bin/(test-|testrig)[^/]*$")
for tree_tag in ("linux", "vyos-1x", "vyos-build", "repo"):
    base_dir = repo_root if tree_tag == "repo" else (assembled / tree_tag)
    for suffix in ("", "-registry") if semgrep_registry else ("",):
        name = tree_tag + suffix
        problem = ""
        sg_data = {}
        try:
            code = int((report / "raw" / f"semgrep-{name}.rc").read_text())
            sg_data = json.loads((report / "raw" / f"semgrep-{name}.json").read_text())
        except (OSError, ValueError) as error:
            problem = f"no usable output ({error})"
        sg_errors = sg_data.get("errors", [])
        timeouts = [e for e in sg_errors if e.get("type") == "Timeout"]
        fatal = [e for e in sg_errors if e.get("level") == "error"]
        if problem:
            pass
        elif code not in (0, 1) or fatal:
            detail = (fatal[0].get("message") or "") if fatal else ""
            problem = f"exit code {code} {detail}".strip()
        elif not (sg_data.get("paths") or {}).get("scanned"):
            problem = "no files were scanned"
        elif timeouts and not suffix:
            problem = f"{len(timeouts)} repository rule timeouts, first in {timeouts[0].get('path')}"
        if problem:
            add_finding("Semgrep", "error", str(repo_root / "bin/verify-assembled.sh"), 1,
                        f"scan-incomplete-{name}", f"Semgrep did not complete the {name} scan: {problem}")
        elif timeouts:
            files = len({e.get("path") for e in timeouts})
            scan_notes.append(f"Semgrep `{name}`: {len(timeouts)} rule timeouts in {files} file(s); "
                              "those rules did not check those files.")
        for res in sg_data.get("results", []):
            extra = res.get("extra") or {}
            raw_sev = (extra.get("severity") or "WARNING").upper()
            sev = "error" if raw_sev == "ERROR" else ("warning" if raw_sev == "WARNING" else "info")
            path = res.get("path", "")
            line = (res.get("start") or {}).get("line", 1)
            check_id = res.get("check_id", "semgrep").split(".")[-1]
            if (tree_tag == "repo" and check_id == "dangerous-subprocess-use-tainted-env-args"
                    and harness.match(path)):
                continue
            add_finding("Semgrep", sev, str(base_dir / path), line, check_id, extra.get("message", ""))

# 4. Parse VyOS sanity checks
for item in json.loads((report / "raw" / "vyos-sanity.json").read_text()):
    f = item["file"]
    raw_p = str(assembled / f) if f.startswith("vyos-1x/") else str(repo_root / f)
    add_finding("VyOS-Sanity", item["severity"], raw_p, item["line"], item["rule"], item["message"])

# 5. Parse CodeRabbit NDJSON streams (if any)
cr_reviews = []
cr_dir = report / "raw" / "coderabbit"
for ndjson_file in sorted(cr_dir.glob("*.ndjson")):
    target = ndjson_file.stem
    base_dir = repo_root if target == "repo" else (assembled / target)
    events = []
    for raw_ln in ndjson_file.read_text(errors="replace").splitlines():
        raw_ln = raw_ln.strip()
        if not raw_ln.startswith("{"):
            continue
        try:
            events.append(json.loads(raw_ln))
        except json.JSONDecodeError:
            continue
    status = "incomplete"
    err_note = ""
    target_findings = 0
    saw_error = False
    for ev in events:
        etype = ev.get("type", "")
        if etype == "complete" and not saw_error:
            status = ev.get("status", "completed")
        elif etype in ("error", "action_required"):
            saw_error = True
            status = etype
            err_note = str(ev.get("message") or ev.get("error") or ev.get("reason") or "")[:200]
        elif etype in ("finding", "comment", "issue", "review_comment") or ("severity" in ev and ("fileName" in ev or "file" in ev)):
            raw_sev = str(ev.get("severity", "info")).lower()
            if raw_sev == "none":
                continue
            f_rel = ev.get("fileName") or ev.get("file") or ""
            ln = ev.get("startLine") or ev.get("line") or 1
            msg = ev.get("comment") or ev.get("message") or ev.get("codegenInstructions") or ""
            mapped_sev = "error" if (
                (fail_on_cr == "critical" and raw_sev == "critical")
                or (fail_on_cr == "major" and raw_sev in ("critical", "major"))
            ) else ("warning" if raw_sev in ("critical", "major", "minor") else "info")
            add_finding("CodeRabbit", mapped_sev, str(base_dir / f_rel), ln, f"CR-{raw_sev.upper()}", msg)
            target_findings += 1
    err_file = ndjson_file.with_suffix(".err")
    if not err_note and status == "incomplete" and err_file.exists():
        err_note = err_file.read_text(errors="replace").strip().splitlines()[-1][:200] if err_file.read_text(errors="replace").strip() else ""
    cr_reviews.append({"target": target, "status": status, "findings": target_findings, "events": len(events), "note": err_note})

if cr_status == "ran" and (not cr_reviews or any(r["status"] != "review_completed" for r in cr_reviews)):
    cr_status = "incomplete"
    cr_reason = "one or more CodeRabbit reviews did not complete"

# Strip internal _dedup key
for f in findings:
    f.pop("_dedup", None)

# Compute per-tool counts
tools = ["ShellCheck", "Ruff", "Semgrep", "VyOS-Sanity", "CodeRabbit"]
counts = {t: {"error": 0, "warning": 0, "info": 0} for t in tools}
for f in findings:
    counts[f["tool"]][f["severity"]] += 1

total_errors = sum(v["error"] for v in counts.values())
total_warnings = sum(v["warning"] for v in counts.values())

# Emit GitHub Actions workflow annotations for errors and top warnings
if os.environ.get("GITHUB_ACTIONS") == "true":
    for f in findings:
        if f["severity"] == "error":
            msg = f"[{f['tool']} {f['rule']}] ({f['tree']}:{f['file']}:{f['line']}) {f['message']}"
            print(f"::error file={f['origin_repo_path']},line={f['origin_line']}::{msg}")
    shown_w = 0
    for f in findings:
        if f["severity"] == "warning" and shown_w < 20:
            msg = f"[{f['tool']} {f['rule']}] ({f['tree']}:{f['file']}:{f['line']}) {f['message']}"
            print(f"::warning file={f['origin_repo_path']},line={f['origin_line']}::{msg}")
            shown_w += 1

# Emit SARIF 2.1.0 anchored to repository paths for GitHub Code Scanning, plus
# sonar.sarif anchored directly to work/sonar-staged/<tree>/<file> when staged.
rules_map = {}
sarif_results = []
sonar_sarif_results = []
sonar_staged_root = repo_root / "work/sonar-staged"

for f in findings:
    rid = f"{f['tool']}:{f['rule']}"
    sarif_level = "error" if f["severity"] == "error" else ("warning" if f["severity"] == "warning" else "note")
    if rid not in rules_map:
        rules_map[rid] = {
            "id": rid,
            "name": rid,
            "shortDescription": {"text": f"{f['tool']} check {f['rule']}"},
            "defaultConfiguration": {"level": sarif_level},
        }
    loc_note = f" [assembled {f['tree']}/{f['file']}:{f['line']} via {f['attribution']}]" if f["tree"] != "repo" else ""
    sarif_results.append({
        "ruleId": rid,
        "level": sarif_level,
        "message": {"text": f["message"] + loc_note},
        "locations": [{
            "physicalLocation": {
                "artifactLocation": {"uri": f["origin_repo_path"], "uriBaseId": "%SRCROOT%"},
                "region": {"startLine": max(int(f["origin_line"]), 1)},
            }
        }],
    })

    # For SonarQube Cloud SARIF import, prefer exact staged line when available.
    sonar_uri = f["origin_repo_path"]
    sonar_line = max(int(f["origin_line"]), 1)
    if f["tree"] in ("linux", "vyos-1x", "vyos-build"):
        staged_cand = sonar_staged_root / f["tree"] / f["file"]
        if staged_cand.is_file():
            sonar_uri = f"work/sonar-staged/{f['tree']}/{f['file']}"
            sonar_line = max(int(f["line"]), 1)
    # Only include URIs inside sonar.sources so SonarScanner imports cleanly without warnings.
    if sonar_uri.startswith(("bin/", "board/", "data/hooks/", "data/vyos-1x-files/", "kernel/common/files/", "kernel/common/scripts/", "kernel/fdo/oot-modules/fdo/", "work/sonar-staged/")):
        sonar_sarif_results.append({
            "ruleId": rid,
            "level": sarif_level,
            "message": {"text": f["message"] + (f" ({f['attribution']})" if f["tree"] != "repo" else "")},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": sonar_uri},
                    "region": {"startLine": sonar_line},
                }
            }],
        })

sarif_doc = {
    "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
    "version": "2.1.0",
    "runs": [{
        "tool": {
            "driver": {
                "name": "vyos-ls1046a-precompile-verify",
                "version": "1.0.0",
                "rules": list(rules_map.values()),
            }
        },
        "results": sarif_results,
    }],
}
(report / "merged.sarif").write_text(json.dumps(sarif_doc, indent=2) + "\n")

sonar_sarif_doc = {
    "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
    "version": "2.1.0",
    "runs": [{
        "tool": {
            "driver": {
                "name": "vyos-ls1046a-precompile-verify",
                "version": "1.0.0",
                "rules": list(rules_map.values()),
            }
        },
        "results": sonar_sarif_results,
    }],
}
(report / "sonar.sarif").write_text(json.dumps(sonar_sarif_doc, indent=2) + "\n")

# Emit structured JSON summary
summary_json = {
    "passed": total_errors == 0 and cr_status != "incomplete",
    "total_errors": total_errors,
    "total_warnings": total_warnings,
    "assembly": manifest,
    "coderabbit": {"status": cr_status, "reason": cr_reason, "targets": cr_reviews},
    "counts": counts,
    "scan_notes": scan_notes,
    "findings": findings,
}
(report / "verify-results.json").write_text(json.dumps(summary_json, indent=2) + "\n")

# Emit Markdown report (summary.md + optional coderabbit.md + $GITHUB_STEP_SUMMARY)
verdict = "FAILED" if total_errors else ("INCOMPLETE" if cr_status == "incomplete" else "PASSED")
md = [
    f"## Pre-Compile Assembled Source Verification: **{verdict}**",
    "",
    f"- **Channel**: `{manifest['release_channel']}` | **Kernel**: `{manifest['kernel_version']}-{manifest['kernel_revision']}-vyos`",
    f"- **vyos-build**: `{manifest['vyos_build_commit'][:12]}` | **vyos-1x**: `{manifest['vyos_1x_commit'][:12]}`",
]
if manifest.get("with_baseline") and manifest.get("baseline_ref"):
    md.append(f"- **Delta Baseline**: `{manifest['baseline_ref']}` (`{manifest['baseline_commit'][:12]}`)")

tinfo = manifest.get("trees", {})
tparts = [f"`{k}` ({v['touched_files']} touched" + (f", {v['delta_files']} delta" if v.get("delta_files") is not None else "") + ")" for k, v in tinfo.items()]
if tparts:
    md.append("- **Assembled Trees**: " + ", ".join(tparts))

md.extend([
    "",
    "| Tool | Status | Blocking Errors | Warnings | Info |",
    "|---|---|---:|---:|---:|",
])
for t in tools:
    c = counts[t]
    if c["error"] > 0:
        st = "FAIL"
    elif t == "CodeRabbit" and cr_status == "incomplete":
        st = f"INCOMPLETE ({cr_reason})"
    elif c["warning"] > 0:
        st = "WARN"
    elif t == "CodeRabbit" and cr_status != "ran":
        st = f"SKIPPED ({cr_reason})"
    else:
        st = "PASS"
    md.append(f"| **{t}** | {st} | {c['error']} | {c['warning']} | {c['info']} |")

if scan_notes:
    md.extend(["", "### Incomplete scanner coverage", ""] + [f"- {note}" for note in scan_notes])

if cr_reviews:
    md.extend(["", "### CodeRabbit Delta Review Targets", ""])
    for r in cr_reviews:
        note_sfx = f" ({r['note']})" if r.get("note") else ""
        md.append(f"- `{r['target']}`: status=`{r['status']}`, findings=`{r['findings']}`{note_sfx}")

errs = [f for f in findings if f["severity"] == "error"]
warns = [f for f in findings if f["severity"] == "warning"]

if errs:
    md.extend(["", f"### Blocking Errors ({len(errs)})", ""])
    for f in errs[:50]:
        md.append(f"- **[{f['tool']} `{f['rule']}`]** `{f['tree']}/{f['file']}:{f['line']}` *(source: `{f['origin_repo_path']}:{f['origin_line']}`, `{f['attribution']}`)* — {f['message']}")

if warns:
    md.extend([
        "",
        "<details>",
        f"<summary>Warnings & Audit Findings ({len(warns)})</summary>",
        "",
    ])
    for f in warns[:100]:
        md.append(f"- **[{f['tool']} `{f['rule']}`]** `{f['tree']}/{f['file']}:{f['line']}` *(source: `{f['origin_repo_path']}:{f['origin_line']}`, `{f['attribution']}`)* — {f['message']}")
    if len(warns) > 100:
        md.append(f"- ... and {len(warns) - 100} additional warnings (see `verify-results.json` / `merged.sarif`).")
    md.extend(["", "</details>"])

md_text = "\n".join(md) + "\n"
(report / "summary.md").write_text(md_text)

cr_findings = [f for f in findings if f["tool"] == "CodeRabbit"]
if cr_status == "ran" or cr_findings:
    cr_md = ["# CodeRabbit Pre-Compile Delta Review", "", f"Status: `{cr_status}`", ""]
    for f in cr_findings:
        cr_md.append(f"- **{f['rule']}** `{f['tree']}/{f['file']}:{f['line']}` — {f['message']}")
    (report / "coderabbit.md").write_text("\n".join(cr_md) + "\n")

step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
if step_summary:
    with open(step_summary, "a") as sf:
        sf.write(md_text)

print(md_text)
sys.exit(1 if total_errors > 0 else 0)
PY

if [[ "$EXIT_RC" -ne 0 ]]; then
    echo "ERROR: Pre-compile verification gate FAILED (see $REPORT_DIR/summary.md)" >&2
    exit "$EXIT_RC"
fi
if [[ "$REQUIRE_CODERABBIT" -eq 1 ]]; then
    python3 "$REPO_ROOT/bin/ci-check-coderabbit.py" "$REPORT_DIR/verify-results.json"
fi

# ── 10. Optional local/CLI SonarQube Cloud execution (--sonar) ─────────
if [[ "$RUN_SONAR" -eq 1 ]]; then
    hdr "Running SonarQube Cloud Scanner (--sonar)"
    if [[ -z "${SONAR_TOKEN:-}" ]]; then
        echo "  WARN: SONAR_TOKEN is not set (OIDC secretless tokens are issued inside GitHub Actions via sonarqube-auth-action); skipping upload."
    else
        SONAR_BIN="$(command -v sonar-scanner 2>/dev/null || true)"
        CACHE_BASE="${VERIFY_CACHE_DIR:-${XDG_CACHE_HOME:-${HOME:-/tmp}/.cache}}"
        SONAR_VER="8.5.0.16571"
        case "$(uname -m)" in
            aarch64|arm64) s_arch="linux-aarch64" ;;
            x86_64|amd64)  s_arch="linux-x64" ;;
            *) s_arch="" ;;
        esac
        if [[ -z "$SONAR_BIN" ]] && [[ -n "$s_arch" ]]; then
            SONAR_HOME="${CACHE_BASE}/sonar-scanner-${SONAR_VER}-${s_arch}"
            if [[ ! -x "$SONAR_HOME/bin/sonar-scanner" ]]; then
                echo "  downloading sonar-scanner-cli ${SONAR_VER} (${s_arch})..."
                tmp_s="$(mktemp -d)"
                curl --proto '=https' --tlsv1.2 -fsSL \
                    "https://binaries.sonarsource.com/Distribution/sonar-scanner-cli/sonar-scanner-cli-${SONAR_VER}-${s_arch}.zip" \
                    -o "$tmp_s/scanner.zip"
                python3 -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$tmp_s/scanner.zip" "$CACHE_BASE"
                chmod +x "$SONAR_HOME/bin/sonar-scanner" "$SONAR_HOME/jre/bin/java" 2>/dev/null || true
                rm -rf "$tmp_s"
            fi
            SONAR_BIN="$SONAR_HOME/bin/sonar-scanner"
        fi
        if [[ -z "$SONAR_BIN" ]] || [[ ! -x "$SONAR_BIN" ]]; then
            echo "ERROR: sonar-scanner CLI unavailable for $(uname -m)" >&2
            exit 1
        fi
        (
            cd "$REPO_ROOT"
            s_region="${SONAR_REGION:-us}"
            SONAR_REGION="$s_region" "$SONAR_BIN" \
                -Dsonar.region="$s_region" \
                -Dsonar.sources="bin,board,data/hooks,data/vyos-1x-files,kernel/common/files,kernel/common/scripts,kernel/fdo/oot-modules/fdo,work/sonar-staged" \
                -Dsonar.cfamily.compile-commands="work/sonar-staged/compile_commands.json" \
                -Dsonar.sarifReportPaths="$REPORT_DIR/sonar.sarif"
        )
    fi
fi

echo "Pre-compile verification gate PASSED (report: $REPORT_DIR/summary.md)"
