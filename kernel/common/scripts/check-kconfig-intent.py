#!/usr/bin/env python3
"""T-FR-C3: fail when a Kconfig value we ask for does not survive olddefconfig.

Intent is kernel/common/kernel-config/*.config in load order, then the
unconditional `scripts/config` calls of the LS1046A post-defconfig block in
bin/ci-setup-kernel.sh (later wins). olddefconfig silently drops a symbol that
does not exist or whose dependencies are unmet; this names each one.

usage: check-kconfig-intent.py KERNEL_DOT_CONFIG [REPO_ROOT]
"""
import re
import shlex
import sys
from pathlib import Path

BLOCK_START = "<< 'LS1046A_POSTDEFCONFIG_EOF'"
BLOCK_END = "LS1046A_POSTDEFCONFIG_EOF"
OPS = {"--enable": "y", "-e": "y", "--disable": "n", "-d": "n", "--module": "m", "-m": "m"}


def sym(name):
    return name if name.startswith("CONFIG_") else "CONFIG_" + name


def parse_config(text):
    vals = {}
    for line in text.splitlines():
        m = re.match(r"^(CONFIG_\w+)=(.*)$", line)
        if m:
            vals[m.group(1)] = m.group(2)
            continue
        m = re.match(r"^# (CONFIG_\w+) is not set$", line)
        if m:
            vals[m.group(1)] = "n"
    return vals


def block_intent(setup_text):
    lines = setup_text.splitlines()
    start = next(i for i, l in enumerate(lines) if l.rstrip().endswith(BLOCK_START))
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == BLOCK_END)
    want, depth = {}, 0
    for line in lines[start + 1:end]:
        s = line.strip()
        if s.startswith("if "):
            depth += 1
        elif s == "fi":
            depth -= 1
        elif depth == 0 and s.startswith("scripts/config "):
            args = shlex.split(s, comments=True)[1:]
            i = 0
            while i < len(args):
                a = args[i]
                if a in OPS:
                    want[sym(args[i + 1])] = (OPS[a], line.strip())
                    i += 2
                elif a in ("--set-val", "--set-str"):
                    v = args[i + 2]
                    if "$" not in v:
                        want[sym(args[i + 1])] = (v if a == "--set-val" else f'"{v}"', line.strip())
                    i += 3
                else:
                    raise SystemExit(f"check-kconfig-intent: unhandled scripts/config argument {a!r} in: {s}")
    return want


def intent(root):
    want = {}
    for frag in sorted((root / "kernel/common/kernel-config").glob("*.config")):
        for k, v in parse_config(frag.read_text()).items():
            want[k] = (v, frag.name)
    want.update(block_intent((root / "bin/ci-setup-kernel.sh").read_text()))
    return want


def check(config_text, want):
    have = parse_config(config_text)
    bad = []
    for k, (v, src) in sorted(want.items()):
        got = have.get(k)
        if got == v or (v == "n" and got is None):
            continue
        bad.append(f"{k}: want {v}, .config has {got if got is not None else 'nothing'} (from {src})")
    return bad


def main():
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    root = Path(sys.argv[2]) if len(sys.argv) == 3 else Path(__file__).resolve().parents[3]
    want = intent(root)
    bad = check(Path(sys.argv[1]).read_text(), want)
    for b in bad:
        print(f"::error::Kconfig dropped: {b}", file=sys.stderr)
    if bad:
        print(f"check-kconfig-intent: {len(bad)} of {len(want)} requested symbols did not survive", file=sys.stderr)
        return 1
    print(f"check-kconfig-intent: all {len(want)} requested symbols survived")
    return 0


if __name__ == "__main__":
    sys.exit(main())
