"""F-363: rate-limit the QMan invalid-enqueue details in qman_isr().

A hardware drop rule enqueues each packet it discards to FQID 0, and every one
raises an error interrupt. The "ErrInt: <reason>" line is rate-limited but the
portal and FQID lines after it were not, so the kernel log grew by two lines per
dropped packet. Each line keeps its own limit; the ECC lines stay unlimited.

Applies to the common QMan driver. Idempotent; count-gated anchors.
"""

import sys
from pathlib import Path

MARK = "F-363"
FILE = Path("drivers/soc/fsl/qbman/qman_ccsr.c")
ANCHORS = (
    ('\t\t\tdev_warn(dev, "ErrInt: %s id %d\\n",\n', 2),
    ('\t\t\tdev_warn(dev, "ErrInt: ecir.fqid 0x%x\\n",\n', 2),
)
HEAD = "static void log_additional_error_info(struct device *dev, u32 isr_val,\n"
NOTE = "/* F-363: a hardware drop rule raises one of these per packet. */\n"


def apply(root: Path) -> None:
    path = root / FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        sys.exit(f"### {MARK}: FATAL: {path} not found")
    if MARK in text:
        print(f"### {MARK}: already applied")
        return
    for old, expected in (*ANCHORS, (HEAD, 1)):
        if text.count(old) != expected:
            sys.exit(f"### {MARK}: FATAL: {old.strip()!r} found {text.count(old)} times (expected {expected})")
    for old, _ in ANCHORS:
        text = text.replace(old, old.replace("dev_warn(", "dev_warn_ratelimited("))
    path.write_text(text.replace(HEAD, NOTE + HEAD), encoding="utf-8")
    print(f"### {MARK}: patched {path}")


if __name__ == "__main__":
    apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
