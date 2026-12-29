"""A NAT-T slot whose delete failed is not shared with the next SA."""

from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "kernel/fdo/oot-modules/fdo/fdo_xfrm.c"


def test_failed_delete_keeps_its_slot(tmp_path):
    source = SOURCE.read_text()

    def cut(start, end="\n}\n"):
        at = source.index(start)
        return source[at:source.index(end, at) + len(end)]

    (tmp_path / "root_type.h").write_text(cut("struct fdo_xfrm_in_natt_root {", "\n};\n"))
    functions = [cut("static struct fdo_xfrm_in_natt_root *\nfdo_xfrm_in_natt_find_locked(")]
    if "static int fdo_xfrm_in_natt_settle_locked(" in source:
        functions.append("static int fdo_xfrm_in_natt_del_locked(struct fdo_xfrm_sa *sa);\n")
        functions.append(cut("static int fdo_xfrm_in_natt_settle_locked("))
    functions += [cut(f"static int fdo_xfrm_in_natt_{op}_locked(struct fdo_xfrm_sa *sa)\n{{")
                  for op in ("add", "del")]
    (tmp_path / "natt.h").write_text("\n".join(functions))
    binary = tmp_path / "natt"
    subprocess.run(
        ["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address",
         f"-I{tmp_path}", str(ROOT / "tests/dut/fdo_natt_failed_delete.c"), "-o", str(binary)],
        check=True)
    subprocess.run([str(binary)], check=True, timeout=30)
