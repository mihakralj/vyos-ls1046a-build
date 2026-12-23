#!/usr/bin/env python3
"""Append testrig result CSVs to the perf ledger (perf/runs.csv, perf/campaigns.csv).

Reads the per-cell CSV that bin/testrig-offload-quick.sh writes
(ts,cell,gbps,dut_busy,dut_softirq,gen_cpu,retrans,hw_pkts,data_pkts_est,hw_ratio,verdict)
and maps each cell name to a catalogue test_id through the driver column of
perf/catalogue.csv ("... testrig-offload-quick.sh <cell>").

Usage:
  bin/perf-ingest.py --csv RESULT.csv --dut-os fdo|owrt|opns --dut-host vyos@192.168.1.185 \\
      --image 2026.10.25-2342-rolling --campaign fdo-t0-20261026 --tier T0 \\
      [--slot A|B] [--kernel K] [--boot cold|warm] [--raw-dir DIR] [--ref-os ... --ref-host ... --ref-image ...]
  bin/perf-ingest.py --check          # validate runs.csv / campaigns.csv shape only

  bin/perf-ingest.py --long CELLS.csv --dut-os fdo --dut-host ... --image ... --campaign ... \\
      --channel rolling|trixie --mode S0|S1|S2 [--build-version V --pair-id P]
                                      # pre-normalized long-format rows (one metric per row,
                                      # columns named as in runs.csv; manifest_row is required)

A result file is appended only once per campaign; re-ingesting it is refused.
"""
import argparse
import csv
import datetime
import hashlib
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAT = os.path.join(ROOT, "perf", "catalogue.csv")
RUNS = os.path.join(ROOT, "perf", "runs.csv")
CAMP = os.path.join(ROOT, "perf", "campaigns.csv")
MANIFEST = os.path.join(ROOT, "perf", "full-retest-manifest.csv")

VERDICTS = {"PASS", "FAIL", "INVALID", "UNVERIFIED", "NOT_RUN", "BLOCKED", "UNSUPPORTED"}
CHANNELS = {"", "rolling", "trixie"}
MODES = {"", "S0", "S1", "S2"}
PROOFS = {"", "ehash", "wgfp", "xfrm-offload", "ceetm", "ladder", "tc-hw", "none"}


def header(path):
    with open(path, newline="") as f:
        return next(csv.reader(f))


def cell_map():
    m = {}
    with open(CAT, newline="") as f:
        for r in csv.DictReader(f):
            parts = r["driver"].split()
            if len(parts) >= 2 and parts[0].startswith("bin/testrig-") and parts[0].endswith(".sh"):
                m.setdefault((parts[0], parts[1]), []).append(r["test_id"])
    return m


def manifest_rows():
    if not os.path.exists(MANIFEST):
        return set()
    with open(MANIFEST, newline="") as f:
        return {r["row_id"] for r in csv.DictReader(f)}


def check():
    ok = True
    for path in (RUNS, CAMP):
        h = header(path)
        with open(path, newline="") as f:
            for i, row in enumerate(csv.reader(f), 1):
                if len(row) != len(h):
                    print(f"{path}:{i}: {len(row)} fields, expected {len(h)}", file=sys.stderr)
                    ok = False
    mrows = manifest_rows()
    with open(RUNS, newline="") as f:
        for i, r in enumerate(csv.DictReader(f), 2):
            bad = []
            if r.get("verdict", "") not in VERDICTS:
                bad.append(f"verdict={r.get('verdict')!r}")
            if r.get("channel", "") not in CHANNELS:
                bad.append(f"channel={r.get('channel')!r}")
            if r.get("mode", "") not in MODES:
                bad.append(f"mode={r.get('mode')!r}")
            if r.get("proof_kind", "") not in PROOFS:
                bad.append(f"proof_kind={r.get('proof_kind')!r}")
            if r.get("manifest_row") and r["manifest_row"] not in mrows:
                bad.append(f"manifest_row={r['manifest_row']!r} not in manifest")
            if r.get("mode") == "S1" and r.get("verdict") == "PASS" and r.get("proof_kind") in ("", "none") \
                    and r.get("manifest_row"):
                bad.append("S1 PASS without HW proof_kind")
            if bad:
                print(f"{RUNS}:{i}: " + ", ".join(bad), file=sys.stderr)
                ok = False
    return ok


def long_rows(a, cols, digest):
    mrows = manifest_rows()
    out, reps = [], {}
    with open(a.long, newline="") as f:
        for i, r in enumerate(csv.DictReader(f), 2):
            mr = r.get("manifest_row", "")
            if mr not in mrows:
                sys.exit(f"{a.long}:{i}: manifest_row {mr!r} not in {os.path.relpath(MANIFEST, ROOT)}")
            if r.get("verdict") not in VERDICTS:
                sys.exit(f"{a.long}:{i}: verdict {r.get('verdict')!r} not in {sorted(VERDICTS)}")
            if r.get("proof_kind", "") not in PROOFS:
                sys.exit(f"{a.long}:{i}: proof_kind {r.get('proof_kind')!r} not in {sorted(PROOFS)}")
            key = (mr, r.get("metric", ""))
            reps[key] = reps.get(key, 0) + 1
            row = dict.fromkeys(cols, "")
            row.update({k: v for k, v in r.items() if k in row and v is not None})
            rep = r.get("rep") or reps[key]
            row.update(
                run_id=f"{a.campaign}-{mr}-{r.get('metric', '')}-{rep}",
                campaign_id=a.campaign, test_id=r.get("test_id") or mr, rep=rep,
                dut_os=a.dut_os, dut_host=a.dut_host, slot=r.get("slot") or a.slot, image=a.image,
                channel=a.channel, mode=r.get("mode") or a.mode, pair_id=r.get("pair_id") or a.pair_id,
                raw_ref=(r.get("raw_ref") or os.path.basename(a.long)) + "#" + digest,
            )
            if row["mode"] == "S1" and row["verdict"] == "PASS" and row["proof_kind"] in ("", "none"):
                sys.exit(f"{a.long}:{i}: S1 PASS for {mr} has no HW proof_kind")
            out.append(row)
    return out


def repo_input(raw_path):
    root = Path(ROOT).resolve()
    path = (Path.cwd() / raw_path).resolve(strict=True)
    path.relative_to(root)
    if path.suffix != ".csv" or not path.is_file():
        raise ValueError(f"{raw_path} must be a regular .csv file inside {root}")
    return str(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--csv")
    ap.add_argument("--long", help="pre-normalized long-format rows keyed by manifest_row")
    ap.add_argument("--driver", default="bin/testrig-offload-quick.sh",
                    help="catalogue driver script the result file came from")
    ap.add_argument("--dut-os")
    ap.add_argument("--dut-host")
    ap.add_argument("--image")
    ap.add_argument("--campaign")
    ap.add_argument("--tier", default="T0")
    ap.add_argument("--slot", default="")
    ap.add_argument("--kernel", default="")
    ap.add_argument("--boot", default="warm")
    ap.add_argument("--raw-dir", default="")
    ap.add_argument("--ref-os", default="")
    ap.add_argument("--ref-host", default="")
    ap.add_argument("--ref-image", default="")
    ap.add_argument("--status", default="complete")
    ap.add_argument("--note", default="")
    ap.add_argument("--channel", default="", choices=sorted(CHANNELS))
    ap.add_argument("--mode", default="", choices=sorted(MODES),
                    help="S0 CPU path, S1 FDO hardware offload, S2 VPP")
    ap.add_argument("--manifest-row", default="", help="stamp every --csv row with this manifest row id")
    ap.add_argument("--build-version", default="")
    ap.add_argument("--pair-id", default="")
    a = ap.parse_args()

    if a.check:
        return 0 if check() else 1
    if bool(a.csv) == bool(a.long):
        ap.error("exactly one of --csv or --long is required")
    try:
        if a.csv:
            a.csv = repo_input(a.csv)
        else:
            a.long = repo_input(a.long)
    except (OSError, ValueError) as e:
        ap.error(f"result file: {e}")
    for need in ("dut_os", "dut_host", "image", "campaign"):
        if not getattr(a, need):
            ap.error(f"--{need.replace('_', '-')} is required")
    if a.long and not (a.channel and a.mode):
        ap.error("--long requires --channel and --mode")
    if a.manifest_row and a.manifest_row not in manifest_rows():
        ap.error(f"--manifest-row {a.manifest_row} is not in the manifest")

    src = a.csv or a.long
    digest = hashlib.sha256(open(src, "rb").read()).hexdigest()[:12]
    with open(RUNS, newline="") as f:
        existing = list(csv.DictReader(f))
    if any(r["campaign_id"] == a.campaign and r["raw_ref"].endswith("#" + digest) for r in existing):
        sys.exit(f"already ingested: {src} ({digest}) in campaign {a.campaign}")

    cmap = cell_map()
    cols = header(RUNS)
    reps = {}
    out = long_rows(a, cols, digest) if a.long else []
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(a.csv or os.devnull, newline="") as f:
        for r in csv.DictReader(f):
            cell = r["cell"]
            ids = cmap.get((a.driver, cell))
            if not ids:
                print(f"skip: no catalogue row for cell '{cell}'", file=sys.stderr)
                continue
            if r["verdict"] == "SKIP":
                continue
            tid = ids[0]
            reps[tid] = reps.get(tid, 0) + 1
            row = dict.fromkeys(cols, "")
            row.update(
                run_id=f"{a.campaign}-{tid}-{reps[tid]}",
                campaign_id=a.campaign,
                test_id=tid,
                rep=reps[tid],
                dut_os=a.dut_os,
                dut_host=a.dut_host,
                slot=a.slot,
                image=a.image,
                started_utc=r["ts"],
                metric="gbps",
                value=r["gbps"],
                unit="Gbit/s",
                hw_ratio=r["hw_ratio"],
                verdict=r["verdict"],
                dut_busy=r["dut_busy"],
                dut_softirq=r["dut_softirq"],
                gen_cpu=r["gen_cpu"],
                retrans=r["retrans"],
                raw_ref=f"{os.path.basename(a.csv)}#{digest}",
                note=a.note,
                variant_id=cell,
                protocol="tcp",
                channel=a.channel,
                mode=a.mode,
                manifest_row=a.manifest_row,
                pair_id=a.pair_id,
            )
            out.append(row)
    if not out:
        sys.exit("nothing to ingest")

    with open(RUNS, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
        for row in out:
            w.writerow(row)

    with open(CAMP, newline="") as f:
        camps = {r["campaign_id"] for r in csv.DictReader(f)}
    if a.campaign not in camps:
        ccols = header(CAMP)
        crow = dict.fromkeys(ccols, "")
        crow.update(
            campaign_id=a.campaign, tier=a.tier, started_utc=out[0]["started_utc"] or now,
            finished_utc=now, dut_os=a.dut_os, dut_host=a.dut_host, image=a.image,
            kernel=a.kernel, boot=a.boot, ref_os=a.ref_os, ref_host=a.ref_host,
            ref_image=a.ref_image, status=a.status, raw_dir=a.raw_dir,
            channel=a.channel, build_version=a.build_version, pair_id=a.pair_id,
        )
        with open(CAMP, "a", newline="") as f:
            csv.DictWriter(f, fieldnames=ccols, lineterminator="\n").writerow(crow)
    print(f"appended {len(out)} runs to {os.path.relpath(RUNS, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
