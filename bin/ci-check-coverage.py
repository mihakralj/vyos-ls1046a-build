#!/usr/bin/env python3
"""Check that coverage reports contain executed, locally mapped source files."""

import argparse
from pathlib import Path
import sys

from defusedxml import ElementTree as ET


def check_source(root, name):
    source = (root / name).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        raise ValueError(f"coverage source does not resolve inside checkout: {name}")


def check_reports(root, python_report, c_reports):
    root = root.resolve()
    python = ET.parse(python_report, forbid_dtd=True).getroot()
    classes = python.findall(".//class")
    if not classes or not any(int(line.get("hits", "0")) > 0 for line in python.findall(".//line")):
        raise ValueError(f"no executed Python coverage in {python_report}")
    for entry in classes:
        check_source(root, entry.attrib["filename"])

    for report in c_reports:
        coverage = ET.parse(report, forbid_dtd=True).getroot()
        files = coverage.findall("file")
        if not files or not any(line.get("covered") == "true" for line in coverage.findall(".//lineToCover")):
            raise ValueError(f"no executed C coverage in {report}")
        for entry in files:
            check_source(root, entry.attrib["path"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("python_report", type=Path)
    parser.add_argument("c_reports", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        check_reports(args.root, args.python_report, args.c_reports)
    except (OSError, ET.ParseError, KeyError, ValueError) as error:
        print(f"ERROR: invalid coverage report: {error}", file=sys.stderr)
        return 1
    print("Coverage reports contain executed lines mapped to checkout sources.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
