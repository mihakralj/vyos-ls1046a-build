"""Export coverage for production C compiled into host test harnesses."""

import json
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def source_fragment(path, text, start, end):
    line = text.count("\n", 0, start) + 1
    return f'#line {line} "{path.relative_to(ROOT).as_posix()}"\n{text[start:end]}\n'


def run_harness(source, exe, production_path, extra_flags=()):
    report_dir = os.environ.get("HOST_C_COVERAGE_DIR")
    flags = ["--coverage"] if report_dir else []
    subprocess.run(
        ["gcc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
         "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
         *flags, *extra_flags, str(source), "-o", str(exe)],
        cwd=ROOT, check=True,
    )
    subprocess.run([str(exe)], check=True, timeout=30)
    if report_dir:
        notes, = exe.parent.glob("*.gcno")
        data = subprocess.run(
            ["gcov", "--json-format", "--stdout", str(notes)],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        relative = production_path.relative_to(ROOT).as_posix()
        entry, = [f for f in json.loads(data.stdout)["files"] if f["file"] == relative]
        coverage = ET.Element("coverage", version="1")
        file_node = ET.SubElement(coverage, "file", path=relative)
        hits = {}
        for line in entry["lines"]:
            number = line["line_number"]
            hits[number] = hits.get(number, False) or line["count"] > 0
        assert any(hits.values()), f"no executed source lines for {relative}"
        for number, covered in sorted(hits.items()):
            ET.SubElement(file_node, "lineToCover", lineNumber=str(number),
                          covered=str(covered).lower())
        out = Path(report_dir) / f"{production_path.stem}-coverage.xml"
        ET.ElementTree(coverage).write(out, encoding="utf-8", xml_declaration=True)
