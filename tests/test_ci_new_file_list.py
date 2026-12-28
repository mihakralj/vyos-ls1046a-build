"""The new-file list handed to `git add` in ci-setup-kernel.sh has no leading ./"""

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host

ROOT = Path(__file__).resolve().parents[1]


def test_new_file_list_strips_the_leading_dot_slash():
    script = (ROOT / "bin/ci-setup-kernel.sh").read_text(encoding="utf-8")
    match = re.search(r"find \. -type f -print0 \| sed -z '([^']+)'", script)
    assert match, "new-file list not found"
    out = subprocess.run(["sed", "-z", match.group(1)], input=b"./a/b.c\0./.x\0",
                         capture_output=True, check=True).stdout
    assert out == b"a/b.c\0.x\0"
