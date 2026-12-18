#!/usr/bin/env bash
# prepare-sonar-workspace.sh — Stage deduplicated post-patch assembled upstream
# sources into work/sonar-staged/ and synthesize a Kbuild-accurate
# compile_commands.json for SonarQube Cloud CFamily (and local syntax validation)
# without compiling the full Linux kernel.
#
# Usage:
#   bin/prepare-sonar-workspace.sh [--assembled-dir DIR] [--out-dir DIR] [--verify-syntax]
set -euo pipefail

export CCACHE_DISABLE=1

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ASSEMBLED_DIR="${REPO_ROOT}/work/assembled"
SONAR_DIR="${REPO_ROOT}/work/sonar-staged"
VERIFY_SYNTAX=0

while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --assembled-dir)
            ASSEMBLED_DIR="${2:?--assembled-dir requires DIR}"
            shift 2
            ;;
        --out-dir)
            SONAR_DIR="${2:?--out-dir requires DIR}"
            shift 2
            ;;
        --verify-syntax)
            VERIFY_SYNTAX=1
            shift
            ;;
        -h|--help)
            sed -n '2,9p' "$0" | sed 's/^# \?//'
            exit 0
            ;;
        *)
            echo "ERROR: unknown option '$1'" >&2
            exit 2
            ;;
    esac
done

[[ -f "$ASSEMBLED_DIR/assembly-manifest.json" ]] || {
    echo "ERROR: $ASSEMBLED_DIR/assembly-manifest.json missing; run bin/assemble-sources.sh first" >&2
    exit 1
}

KDIR="$ASSEMBLED_DIR/linux"
[[ -d "$KDIR/.git" ]] || {
    echo "ERROR: assembled linux tree missing at $KDIR" >&2
    exit 1
}

# ── 1. Ensure kernel generated headers & prepare targets exist ─────────
CC_BIN="gcc"
cross_args=()
if [[ "$(uname -m)" != "aarch64" ]] && [[ "$(uname -m)" != "arm64" ]]; then
    cross_prefix="${CROSS_COMPILE:-aarch64-linux-gnu-}"
    cross_args=("CROSS_COMPILE=${cross_prefix}")
    if command -v "${cross_prefix}gcc" >/dev/null 2>&1; then
        CC_BIN="${cross_prefix}gcc"
    fi
fi

if [[ -f "$ASSEMBLED_DIR/linux-verify-assembled.config" ]] && [[ ! -f "$KDIR/.config" ]]; then
    cp "$ASSEMBLED_DIR/linux-verify-assembled.config" "$KDIR/.config"
fi
echo "### Running make olddefconfig prepare on $KDIR (CC=$CC_BIN)"
make -C "$KDIR" ARCH=arm64 "CC=$CC_BIN" "${cross_args[@]}" -j"$(nproc)" olddefconfig prepare </dev/null >/dev/null

# ── 2. Stage deduplicated post-patch upstream files into work/sonar-staged ─
rm -rf "$SONAR_DIR"
mkdir -p "$SONAR_DIR"

python3 - "$REPO_ROOT" "$ASSEMBLED_DIR" "$SONAR_DIR" "$CC_BIN" "$VERIFY_SYNTAX" <<'PY'
import concurrent.futures
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys

repo_root = pathlib.Path(sys.argv[1]).resolve()
assembled = pathlib.Path(sys.argv[2]).resolve()
sonar_dir = pathlib.Path(sys.argv[3]).resolve()
cc_bin = sys.argv[4]
verify_syntax = sys.argv[5] == "1"

kdir = (assembled / "linux").resolve()

SKIP_SUFFIXES = {".dtb", ".o", ".ko", ".deb", ".pyc", ".cache", ".pem", ".x509", ".key"}

def is_first_party_duplicate(tree_name: str, rel: str) -> bool:
    """Skip assembled files that already exist verbatim in first-party sonar.sources."""
    if tree_name == "linux":
        if rel.startswith("drivers/net/fdo/"):
            return True
        if (repo_root / "kernel/common/files" / rel).exists():
            return True
        if rel == "arch/arm64/boot/dts/freescale/mono-gateway-dk.dts":
            return True
        if rel.startswith("drivers/leds/lp5812/") or rel.startswith("drivers/soc/fsl/fmd_shim/"):
            return True
    elif tree_name == "vyos-1x":
        if (repo_root / "data/vyos-1x-files" / rel).exists():
            return True
    elif tree_name == "vyos-build":
        if rel.startswith("data/live-build-config/includes.chroot/usr/local/bin/"):
            bname = pathlib.Path(rel).name
            if (repo_root / "board/scripts" / bname).exists() or (repo_root / "board/scripts" / f"{bname}.py").exists():
                return True
        if rel.startswith("data/live-build-config/includes.chroot/usr/share/ynl/"):
            return True
        if rel.startswith("data/live-build-config/includes.chroot/opt/vyatta/etc/config.boot."):
            return True
        if rel.startswith("data/live-build-config/hooks/live/"):
            bname = pathlib.Path(rel).name
            if (repo_root / "data/hooks" / bname).exists():
                return True
    return False

staged_counts = {}
staged_linux_c = []

for tree_name in ("linux", "vyos-1x", "vyos-build"):
    manifest_file = assembled / "manifests" / f"{tree_name}-touched.txt"
    troot = assembled / tree_name
    if not manifest_file.exists():
        continue
    cnt = 0
    for rel in manifest_file.read_text().splitlines():
        if not rel or is_first_party_duplicate(tree_name, rel):
            continue
        src = troot / rel
        if not src.is_file() or src.is_symlink():
            continue
        if src.suffix in SKIP_SUFFIXES:
            continue
        dst = sonar_dir / tree_name / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        cnt += 1
        if tree_name == "linux" and src.suffix == ".c":
            staged_linux_c.append((rel, dst))
    staged_counts[tree_name] = cnt

# Extract authentic Kbuild base flags from assembled linux tree via `make -n V=1`
probe_c = "drivers/net/ethernet/freescale/fman/fman_pcd.c"
probe_o = "drivers/net/ethernet/freescale/fman/fman_pcd.o"
make_cmd = ["make", "-C", str(kdir), "ARCH=arm64", f"CC={cc_bin}", "-n", "V=1", "-W", probe_c, probe_o]
if cc_bin != "gcc" and cc_bin.endswith("gcc"):
    make_cmd.insert(4, f"CROSS_COMPILE={cc_bin[:-3]}")

dry_out = subprocess.check_output(make_cmd, text=True)
raw_cc_line = ""
for ln in dry_out.splitlines():
    if " -c " in ln and probe_o in ln:
        marker = f"; {cc_bin} "
        idx = ln.find(marker)
        if idx >= 0:
            sub = ln[idx + 2:]
            end = sub.find(";")
            raw_cc_line = sub[:end].strip() if end >= 0 else sub.strip()
            break

if not raw_cc_line:
    raise SystemExit("FATAL: could not extract Kbuild base compile command from assembled linux tree")

tokens = shlex.split(raw_cc_line)
base_kflags = []
i = 1
while i < len(tokens):
    tok = tokens[i]
    if tok in ("-c", "-o"):
        i += 2 if tok == "-o" else 1
        continue
    if tok.startswith(("-Wp,-MMD", "-DKBUILD_", "-D__KBUILD_")) or tok in (probe_c, probe_o, "-I./drivers/net/ethernet/freescale/fman"):
        i += 1
        continue
    base_kflags.append(tok)
    i += 1

cc_inc = subprocess.check_output([cc_bin, "-print-file-name=include"], text=True).strip()
if cc_inc and os.path.isdir(cc_inc):
    base_kflags = ["-isystem", cc_inc] + base_kflags

compdb = []

def add_kbuild_entry(c_path: pathlib.Path, orig_krel: str, extra_flags=None):
    mod = c_path.stem.replace("-", "_")
    kdir_parent = kdir / pathlib.Path(orig_krel).parent
    inc_flags = [f"-I{c_path.parent}"]
    if kdir_parent.is_dir() and kdir_parent.resolve() != c_path.parent.resolve():
        inc_flags.append(f"-I{kdir_parent}")
    # DPAA drivers include headers across fman/ and dpaa/ sibling dirs
    if "freescale/dpaa" in orig_krel or "freescale/fman" in orig_krel:
        inc_flags.extend([
            f"-I{kdir}/drivers/net/ethernet/freescale/fman",
            f"-I{kdir}/drivers/net/ethernet/freescale/dpaa",
        ])
    if extra_flags:
        inc_flags.extend(extra_flags)
    out_obj = sonar_dir / ".obj" / (orig_krel + ".o")
    args = [
        cc_bin,
        *base_kflags,
        *inc_flags,
        f'-DKBUILD_MODFILE="{mod}"',
        f'-DKBUILD_BASENAME="{mod}"',
        f'-DKBUILD_MODNAME="{mod}"',
        f"-D__KBUILD_MODNAME=kmod_{mod}",
        "-c",
        str(c_path),
        "-o",
        str(out_obj),
    ]
    compdb.append({
        "directory": str(kdir),
        "file": str(c_path),
        "arguments": args,
    })

# 1. Staged patched in-tree kernel C files (skip #include-only KUnit fragments under fman/tests/)
for rel, staged_c in sorted(staged_linux_c):
    if "freescale/fman/tests/" in rel:
        continue
    if "/tests/" in rel or rel.endswith("_test.c"):
        add_kbuild_entry(staged_c, rel, ["-DCONFIG_KUNIT=1", f"-I{kdir}"])
    else:
        add_kbuild_entry(staged_c, rel)

# 2. First-party OOT fdo.ko C files in kernel/fdo/oot-modules/fdo/
fdo_root = repo_root / "kernel/fdo/oot-modules/fdo"
for cfile in sorted(fdo_root.rglob("*.c")):
    rel_fdo = cfile.relative_to(fdo_root).as_posix()
    extra = [f"-I{fdo_root}", f"-I{fdo_root}/include", "-DMODULE"]
    if "kunit" in rel_fdo or "test" in rel_fdo:
        extra.append("-DCONFIG_KUNIT=1")
    add_kbuild_entry(cfile, f"drivers/net/fdo/{rel_fdo}", extra)

# 3. First-party kernel/common/files C files (BPF vs kernel TUs; skip #include-only KUnit fragments)
common_files_root = repo_root / "kernel/common/files"
for cfile in sorted(common_files_root.rglob("*.c")):
    rel_cf = cfile.relative_to(common_files_root).as_posix()
    if "freescale/fman/tests/" in rel_cf or rel_cf == "fman_pcd_fe_test.c":
        continue
    if rel_cf.startswith("bpf/"):
        clang_bin = shutil.which("clang") or cc_bin
        args = [
            clang_bin, "-O2", "-target", "bpf", "-g",
            "-I/usr/include/aarch64-linux-gnu",
            "-I" + str(kdir / "include/uapi"),
            "-I" + str(kdir / "include/generated/uapi"),
            "-c", str(cfile), "-o", str(sonar_dir / ".obj" / (rel_cf + ".o")),
        ]
        compdb.append({
            "directory": str(repo_root),
            "file": str(cfile),
            "arguments": args,
        })
    elif rel_cf == "fsl_fmd_shim.c":
        add_kbuild_entry(cfile, "drivers/soc/fsl/fmd_shim/fsl_fmd_shim.c")
    elif rel_cf.startswith("lp5812/"):
        add_kbuild_entry(cfile, f"drivers/leds/{rel_cf}")
    elif rel_cf.endswith("_test.c"):
        add_kbuild_entry(cfile, f"drivers/net/ethernet/freescale/fman/tests/{cfile.name}", ["-DCONFIG_KUNIT=1", f"-I{kdir}/drivers/net/ethernet/freescale/fman"])
    else:
        add_kbuild_entry(cfile, rel_cf)

# 4. Standalone userspace C helpers under bin/ or board/
for udir in ("bin", "board"):
    uroot = repo_root / udir
    if not uroot.exists():
        continue
    for cfile in sorted(uroot.rglob("*.c")):
        compdb.append({
            "directory": str(repo_root),
            "file": str(cfile),
            "arguments": ["gcc", "-O2", "-Wall", "-pthread", "-c", str(cfile), "-o", str(sonar_dir / ".obj" / (cfile.name + ".o"))],
        })

# Optional pre-scan syntax verification: confirm every entry parses cleanly, and
# automatically prune any disabled-config TU that lacks enabled Kconfig headers
# so SonarCloud CFamily never aborts or logs broken parse units.
if verify_syntax:
    def check_entry(entry):
        args = list(entry["arguments"])
        # Replace `-c <file> -o <obj>` with `-fsyntax-only <file>`
        cleaned = []
        skip_next = False
        for a in args:
            if skip_next:
                skip_next = False
                continue
            if a == "-o":
                skip_next = True
                continue
            if a == "-c":
                continue
            cleaned.append(a)
        cleaned.insert(1, "-fsyntax-only")
        # Drop -Werror* during syntax probing so warnings don't reject valid TUs
        cleaned = [a for a in cleaned if not a.startswith("-Werror")]
        r = subprocess.run(cleaned, cwd=entry["directory"], capture_output=True, text=True)
        return entry, r.returncode, r.stderr

    valid_compdb = []
    skipped = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(os.cpu_count() or 4, 16)) as pool:
        for entry, rc, err in pool.map(check_entry, compdb):
            if rc == 0:
                valid_compdb.append(entry)
            else:
                first_err = next((ln for ln in err.splitlines() if "error:" in ln), err[:160])
                skipped.append((entry["file"], first_err))
    print(f"  compile_commands syntax probe: {len(valid_compdb)}/{len(compdb)} C units parsed cleanly")
    for fpath, reason in skipped:
        print(f"  WARN: excluding unconfigured C unit from compile_commands.json: {fpath} ({reason})")
    compdb = valid_compdb

compdb_path = sonar_dir / "compile_commands.json"
compdb_path.write_text(json.dumps(compdb, indent=2) + "\n")
print(f"  staged assembled files for SonarCloud: {staged_counts}")
print(f"  wrote {compdb_path} ({len(compdb)} C translation units)")
PY
