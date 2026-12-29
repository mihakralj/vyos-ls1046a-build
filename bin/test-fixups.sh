#!/usr/bin/env python3
"""
Pre-push validation for ci-setup-kernel.sh fixups.
Run before every CI dispatch: python3 bin/test-fixups.sh

Checks:
1. REPLACEMENT bash is valid after Python escape processing
2. All bin/kernel-fixups/*.py are valid Python (py_compile)
3. All fixup files referenced in ci-setup-kernel.sh exist on disk
"""
import re, codecs, subprocess, sys, pathlib

ok = True

# ── 1. REPLACEMENT bash syntax ─────────────────────────────────────────────
with open('bin/ci-setup-kernel.sh') as f:
    content = f.read()

# A commented-out invocation does not run: it must not count as a reference.
active = '\n'.join(line for line in content.splitlines() if not line.lstrip().startswith('#'))

m = re.search(r'REPLACEMENT = SENTINEL \+ """(.*?)^"""', content, re.DOTALL|re.MULTILINE)
if not m:
    print("ERROR: REPLACEMENT block not found"); sys.exit(1)

raw = m.group(1)
try:
    processed = codecs.decode(raw.encode(), 'unicode_escape').encode('latin-1').decode('utf-8')
except Exception as e:
    print(f"ERROR: Python escape processing failed: {e}"); sys.exit(1)

r = subprocess.run(['bash', '-n'], input=processed, capture_output=True, text=True)
if r.returncode != 0:
    print(f"FAIL [1]: REPLACEMENT bash syntax:\n{r.stderr}")
    ok = False
else:
    print(f"OK [1]: REPLACEMENT bash valid ({len(raw.splitlines())} lines)")

# ── 2. py_compile all fixup files ──────────────────────────────────────────
fixup_dir = pathlib.Path('bin/kernel-fixups')
fixup_files = sorted(fixup_dir.glob('*.py'))
errors = []
for fpath in fixup_files:
    r2 = subprocess.run(['python3', '-m', 'py_compile', str(fpath)], capture_output=True, text=True)
    if r2.returncode != 0:
        errors.append(f"  {fpath.name}: {r2.stderr.strip()}")
if errors:
    print(f"FAIL [2]: {len(errors)} fixup files have syntax errors:")
    for e in errors: print(e)
    ok = False
else:
    print(f"OK [2]: {len(fixup_files)} fixup files pass py_compile")

# ── 3. Referenced files exist ──────────────────────────────────────────────
refs = re.findall(r'bin/kernel-fixups/(\S+\.py)', active)
missing = []
for ref in set(refs):
    if not (pathlib.Path('bin/kernel-fixups') / ref).exists():
        missing.append(ref)
if missing:
    print(f"FAIL [3]: {len(missing)} referenced fixup files missing: {missing}")
    ok = False
else:
    print(f"OK [3]: all {len(set(refs))} referenced fixup files exist on disk")
# ── 4. No-zombie gate: all fixup files match manifest ──────────────────────
import json
with open('bin/kernel-fixups/manifest.json') as f:
    manifest = json.load(f)
on_disk = set(f.name for f in pathlib.Path('bin/kernel-fixups').glob('*.py'))
manifested = set(manifest['active'].keys())
referenced = set(m.group(1) for m in re.finditer(
    r'bin/kernel-fixups/(\S+\.py)', active))

zombie_disk = on_disk - manifested
zombie_manifest = manifested - on_disk
zombie_refs = referenced - manifested
dormant = set(manifest.get('dormant', {}).keys())
unreferenced = on_disk - referenced
bad_dormant = dormant - manifested
undeclared_dormant = unreferenced - dormant
stale_dormant = dormant - unreferenced
declared_count = manifest.get('count')

all_ok = True
if zombie_disk:
    print(f"FAIL [4]: {len(zombie_disk)} unmanifested fixup files on disk: {zombie_disk}")
    all_ok = False
if zombie_manifest:
    print(f"FAIL [4]: {len(zombie_manifest)} manifest entries missing from disk: {zombie_manifest}")
    all_ok = False
if zombie_refs:
    print(f"FAIL [4]: {len(zombie_refs)} fixups referenced but not manifest: {zombie_refs}")
    all_ok = False
if declared_count != len(on_disk):
    print(f"FAIL [4]: manifest count={declared_count}, but {len(on_disk)} *.py files exist on disk")
    all_ok = False
if bad_dormant:
    print(f"FAIL [4]: dormant entries are not manifested: {bad_dormant}")
    all_ok = False
if undeclared_dormant:
    print(f"FAIL [4]: unreferenced fixups not declared dormant: {undeclared_dormant}")
    all_ok = False
if stale_dormant:
    print(f"FAIL [4]: dormant fixups are now referenced; remove their dormant entries: {stale_dormant}")
    all_ok = False
if all_ok:
    print(f"OK [4]: {len(manifested)} manifested files, {len(referenced)} referenced, {len(dormant)} explicitly dormant")
ok = ok and all_ok

sys.exit(0 if ok else 1)

