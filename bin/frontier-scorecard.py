#!/usr/bin/env python3
"""Frontier scorecard and bisect ladder (T-FR-C6).

Each line of plans/frontier-scorecard.jsonl is one gate result on one image, with every layer read
from that image's CI release manifest (*.release-manifest.json): kernel, this repo's commit, the
vyos-build and vyos-1x pins and each key package. `delta` compares a result with the last pass of
the same gate and names the layers that changed, so a failing step localizes to a layer.

  frontier-scorecard.py record MANIFEST --step S0 --gate NAME --result pass|fail --boot cold|warm [--note TEXT]
  frontier-scorecard.py last-good [--gate NAME]
  frontier-scorecard.py delta [--gate NAME]      # newest result of the gate vs its previous pass
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[1] / "plans/frontier-scorecard.jsonl"


def layers(manifest):
    rev = manifest.get("revisions", {})
    out = {
        "kernel": manifest.get("kernel_release"),
        "repo": rev.get("repo_commit"),
        "vyos-build": rev.get("vyos_build_commit"),
        "vyos-1x": (rev.get("vyos_1x") or {}).get("resolved_commit") or (rev.get("vyos_1x") or {}).get("pinned_commit"),
    }
    out.update({f"pkg:{k}": v for k, v in sorted(manifest.get("key_packages", {}).items())})
    return out


def load(ledger):
    return [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()] if ledger.exists() else []


def changed(a, b):
    return {k: (a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


def cmd_record(a, ledger):
    m = json.loads(Path(a.manifest).read_text())
    entry = {
        "utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "image": m["build_version"], "iso_sha256": m["iso"]["sha256"],
        "step": a.step, "gate": a.gate, "result": a.result, "boot": a.boot, "note": a.note,
        "layers": layers(m),
    }
    with ledger.open("a") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")
    print(f"recorded {a.gate} {a.result} on {entry['image']}")
    return 0


def cmd_last_good(a, ledger):
    good = {}
    for e in load(ledger):
        if e["result"] == "pass" and (not a.gate or e["gate"] == a.gate):
            good[e["gate"]] = e
    for g, e in sorted(good.items()):
        print(f"{g}: {e['image']} ({e['step']}, {e['boot']} boot, {e['utc']})")
        for k, v in e["layers"].items():
            print(f"    {k:28s} {v}")
    return 0 if good else 1


def cmd_delta(a, ledger):
    es = [e for e in load(ledger) if not a.gate or e["gate"] == a.gate]
    if not es:
        print("no results")
        return 1
    new = es[-1]
    prev = next((e for e in reversed(es[:-1]) if e["gate"] == new["gate"] and e["result"] == "pass"), None)
    print(f"{new['gate']}: {new['result']} on {new['image']}")
    if prev is None:
        print("  no earlier pass of this gate to compare with")
        return 1
    d = changed(prev["layers"], new["layers"])
    print(f"  last pass {prev['image']}; {len(d)} layer(s) changed")
    for k, (o, n) in d.items():
        print(f"    {k:28s} {o} -> {n}")
    if new["result"] == "fail" and len(d) == 1:
        print(f"  localized to layer {next(iter(d))}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ledger", type=Path, default=LEDGER)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("manifest")
    r.add_argument("--step", required=True)
    r.add_argument("--gate", required=True)
    r.add_argument("--result", required=True, choices=("pass", "fail"))
    r.add_argument("--boot", required=True, choices=("cold", "warm"))
    r.add_argument("--note", default="")
    for name in ("last-good", "delta"):
        s = sub.add_parser(name)
        s.add_argument("--gate")
    a = p.parse_args(argv)
    return {"record": cmd_record, "last-good": cmd_last_good, "delta": cmd_delta}[a.cmd](a, a.ledger)


if __name__ == "__main__":
    sys.exit(main())
