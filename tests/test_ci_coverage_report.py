from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.host
SCRIPT = Path(__file__).resolve().parents[1] / "bin/ci-check-coverage.py"


@pytest.mark.parametrize(
    ("source_exists", "python_hits", "c_hits", "expected"),
    [(True, 1, 1, 0), (False, 1, 1, 1), (True, 0, 1, 1), (True, 1, 0, 1)],
)
def test_coverage_reports_require_mapped_executed_sources(
    tmp_path, source_exists, python_hits, c_hits, expected,
):
    source = tmp_path / "source.py"
    if source_exists:
        source.write_text("pass\n")
    (tmp_path / "source.c").write_text("int f(void) { return 1; }\n")
    python_report = tmp_path / "python.xml"
    python_report.write_text(
        f'<coverage lines-covered="{python_hits}"><packages><package><classes>'
        f'<class filename="source.py"><lines><line number="1" hits="{python_hits}"/>'
        '</lines></class></classes></package></packages></coverage>'
    )
    c_report = tmp_path / "c.xml"
    c_report.write_text(
        f'<coverage version="1"><file path="source.c">'
        f'<lineToCover lineNumber="1" covered="{str(bool(c_hits)).lower()}"/>'
        '</file></coverage>'
    )

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path), str(python_report), str(c_report)],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == expected, result.stderr
