#!/usr/bin/env python3
"""Export tracked-file coverage and local findings for the advisory Codacy upload."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from defusedxml import ElementTree as ET


def tracked_files():
    entries = subprocess.check_output(["git", "ls-tree", "-rz", "--full-tree", "HEAD"])
    paths = set()
    for entry in entries.rstrip(b"\0").split(b"\0") if entries else ():
        metadata, name = entry.split(b"\t", 1)
        if metadata.startswith((b"100644 ", b"100755 ")) and b"\r" not in name and b"\n" not in name:
            paths.add(os.fsdecode(name))
    return paths


def add_line(files, path, number, hits):
    if number < 1 or hits < 0:
        raise ValueError("invalid line number or hit count in coverage report")
    lines = files.setdefault(path, {})
    lines[number] = max(lines.get(number, 0), hits)


def lcov(files):
    if not files:
        raise ValueError("no coverage for tracked source files")
    return "".join(
        f"SF:{path}\n"
        + "".join(f"DA:{line},{hits}\n" for line, hits in sorted(lines.items()))
        + "end_of_record\n"
        for path, lines in sorted(files.items())
    )


def coverage_reports(report, tracked):
    python_report = report / "python-coverage.xml"
    python_files, c_files = {}, {}
    for entry in ET.parse(python_report).findall(".//class"):
        path = entry.attrib["filename"]
        if path in tracked:
            for line in entry.findall("lines/line"):
                add_line(python_files, path, int(line.attrib["number"]), int(line.attrib["hits"]))
    for c_report in sorted(report.glob("*-coverage.xml")):
        if c_report == python_report:
            continue
        for entry in ET.parse(c_report).findall("file"):
            path = entry.attrib["path"]
            if path in tracked:
                for line in entry.findall("lineToCover"):
                    covered = line.attrib["covered"]
                    if covered not in {"true", "false"}:
                        raise ValueError(f"invalid covered value in {c_report.name}")
                    add_line(c_files, path, int(line.attrib["lineNumber"]), int(covered == "true"))
    return {"python.lcov": lcov(python_files), "c.lcov": lcov(c_files)}


def analysis_report(report, tracked):
    # These driver spellings select Codacy's third-party rule mapper, not its native IDs.
    drivers = {"ShellCheck": ("ShellCheck", r"SC[0-9]+"), "Ruff": ("ruff", r"[A-Z]+[0-9]+")}
    runs = {driver: [] for driver, _ in drivers.values()}
    for finding in json.loads(report.read_text())["findings"]:
        tool, path = finding["tool"], finding["file"]
        if tool not in drivers or finding["tree"] != "repo" or path not in tracked:
            continue
        driver, rule_format = drivers[tool]
        rule = finding["rule"]
        if not re.fullmatch(rule_format, rule):
            raise ValueError(f"invalid {tool} rule ID in assembled report")
        # Do not export diagnostic text, which can include snippets or runner paths.
        runs[driver].append({
            "ruleId": rule,
            "level": {"error": "error", "warning": "warning", "info": "note"}[finding["severity"]],
            "message": {"text": f"{tool} {rule}"},
            "locations": [{"physicalLocation": {
                "artifactLocation": {"uri": quote(path)},
                "region": {"startLine": finding["line"]},
            }}],
        })
    return json.dumps({
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": driver}}, "results": results}
                 for driver, results in runs.items()],
    }) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        tracked = tracked_files()
        exports = coverage_reports(args.report, tracked)
        exports["analysis.sarif"] = analysis_report(args.report / "verify-results.json", tracked)
        args.output.mkdir(parents=True, exist_ok=True)
        for name, content in exports.items():
            (args.output / name).write_text(content, encoding="utf-8")
    except (OSError, ValueError, ET.ParseError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print(f"ERROR: could not prepare Codacy reports: {error}", file=sys.stderr)
        return 1
    print("Prepared repository-only coverage and ShellCheck/Ruff findings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
