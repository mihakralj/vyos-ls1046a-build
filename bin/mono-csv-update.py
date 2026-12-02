#!/usr/bin/env python3
"""Update specific cells in a Mono Gateway performance CSV while preserving
exact UTF-8 BOM + CRLF + upstream row schema.

Usage:
  python3 bin/mono-csv-update.py [--openwrt] "Group|Category|Flow|col=val" ...
  where col is v1/v2 (VyOS) or w1/w2 (OpenWRT).
"""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COL_IDX = {"o1": 3, "o2": 4, "v1": 5, "v2": 6, "w1": 7, "w2": 8}


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "--openwrt":
        args = args[1:]
        upstream = ROOT / "benchmarks/mono-gateway-performance-openwrt-upstream.csv"
        target = ROOT / "benchmarks/mono-gateway-performance-openwrt.csv"
    else:
        upstream = ROOT / "benchmarks/mono-gateway-performance-upstream.csv"
        target = ROOT / "benchmarks/mono-gateway-performance-vyos.csv"

    if not args:
        print("Usage: mono-csv-update.py [--openwrt] 'Group|Category|Flow|col=val' ...", file=sys.stderr)
        return 2

    updates: dict[tuple[str, str, str, str], str] = {}
    for arg in args:
        parts = arg.split("|")
        if len(parts) != 4 or "=" not in parts[3]:
            raise SystemExit(f"Bad spec: {arg!r}")
        g, c, fl, kv = parts
        col, val = kv.split("=", 1)
        if col not in COL_IDX:
            raise SystemExit(f"Bad col {col!r} in {arg!r} (want one of {sorted(COL_IDX)})")
        updates[(g, c, fl, col)] = val

    with upstream.open("r", encoding="utf-8-sig", newline="") as f:
        u_rows = list(csv.reader(f))
    with target.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))

    assert len(rows) == len(u_rows) and rows[0] == u_rows[0]

    hit = set()
    for r in rows[1:]:
        for col, idx in COL_IDX.items():
            k = (r[0], r[1], r[2], col)
            if k in updates:
                old = r[idx]
                r[idx] = updates[k]
                hit.add(k)
                print(f"  {r[1]} | {r[2]} | {col}: '{old}' -> '{r[idx]}'")

    missing = set(updates.keys()) - hit
    if missing:
        raise SystemExit(f"Unmatched keys: {missing}")

    with target.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, lineterminator="\r\n").writerows(rows)

    total = len(rows) - 1
    v1 = sum(1 for r in rows[1:] if r[5].strip())
    v2 = sum(1 for r in rows[1:] if r[6].strip())
    w1 = sum(1 for r in rows[1:] if r[7].strip())
    w2 = sum(1 for r in rows[1:] if r[8].strip())
    print(f"CSV updated ({target.name}, {total} rows): v1={v1} v2={v2} w1={w1} w2={w2}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
