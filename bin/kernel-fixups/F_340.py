"""F-340: qman_enqueue() reports a full EQCR with -EBUSY.

Mainline returns 0 when the portal's enqueue ring has no free entry, so the
frame is dropped while the caller counts it as sent. dpaa_xmit()'s retry loop
never ran, the skb was never confirmed or freed, and TCP does not retransmit an
skb it still sees in a host queue: an SSH session on eth0 hung while WireGuard
filled the same CPU's ring (.185: "tx packets" minus "tx confirm" grew, with no
drop counted). All callers handle the error: dpaa_xmit() and the AF_XDP sender
retry, the FMan host command and the O/H port test return it. CAAM uses
qman_enqueue_fqid() since F-302.

Idempotent; count-gated anchors.
"""

import sys

QMAN_C = "drivers/soc/fsl/qbman/qman.c"
MARK = "F-340"
TAIL = "out:\n\tlocal_irq_restore(irqflags);\n\tput_affine_portal();\n\treturn %s;\n}\nEXPORT_SYMBOL(qman_enqueue);\n"
EDITS = (
    (TAIL % "0", TAIL % "eq ? 0 : -EBUSY"),
    (
        "/*\n * Keep the legacy enqueue path unchanged until its callers' full-ring\n"
        " * ownership is audited. This variant reports backpressure and permits a\n"
        " * separately registered software-ERN callback.\n */\n",
        "/* qman_enqueue() with a separately registered software-ERN callback. */\n",
    ),
)


def main():
    try:
        with open(QMAN_C) as f:
            src = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {QMAN_C} not found")
        return 1

    if all(src.count(new) == 1 and src.count(old) == 0 for old, new in EDITS):
        print(f"### {MARK}: already applied")
        return 0
    for old, new in EDITS:
        if src.count(old) != 1:
            print(f"### {MARK}: FATAL: anchor count {src.count(old)} != 1 in {QMAN_C}: {old[:40]!r}")
            return 1
        src = src.replace(old, new, 1)

    with open(QMAN_C, "w") as f:
        f.write(src)
    print(f"### {MARK}: qman_enqueue() returns -EBUSY on a full ring")
    return 0


if __name__ == "__main__":
    sys.exit(main())
