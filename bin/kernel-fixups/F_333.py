"""F-333: Pin QMan and BMan software-portal IRQs with IRQF_NOBALANCING.

Each QMan/BMan software portal is strictly per-CPU: operations outside the
ISR exclude portal_isr() with local_irq_save() (same-CPU masking only).
Requesting the portal IRQ without IRQF_NOBALANCING allowed irqbalance or a
write to /proc/irq/<n>/smp_affinity to move a portal IRQ onto another CPU,
racing management commands and irq_sources RMW (we-are-mono/ASK A434,
commit 8b761ceb88).

Changes:
  1. drivers/soc/fsl/qbman/qman.c: pass IRQF_NOBALANCING to request_irq(), and
     promote qman_portal_wq to WQ_HIGHPRI | WQ_MEM_RECLAIM (keeping max_active=1
     per-CPU serialization).
  2. drivers/soc/fsl/qbman/bman.c: pass IRQF_NOBALANCING to request_irq().
  3. drivers/soc/fsl/qbman/dpaa_sys.h: remove the irq_can_set_affinity()
     guard in dpaa_set_portal_irq_affinity() because irq_can_set_affinity()
     returns false once IRQF_NOBALANCING is set; irq_set_affinity() steers
     the portal IRQ to its CPU directly (matching the hotplug callbacks).

Idempotent; count-gated anchors.
"""

import sys

QMAN_C = "drivers/soc/fsl/qbman/qman.c"
BMAN_C = "drivers/soc/fsl/qbman/bman.c"
DPAA_SYS_H = "drivers/soc/fsl/qbman/dpaa_sys.h"
MARK = "F-333"

EDITS = [
    (
        QMAN_C,
        "qman portal request_irq IRQF_NOBALANCING",
        "\tif (request_irq(c->irq, portal_isr, 0, portal->irqname,\tportal)) {\n",
        "\t/* F-333: portal ISR and local_irq_save() must stay on the portal's CPU. */\n"
        "\tif (request_irq(c->irq, portal_isr, IRQF_NOBALANCING, portal->irqname, portal)) {\n",
    ),
    (
        QMAN_C,
        "qman_portal_wq WQ_HIGHPRI | WQ_MEM_RECLAIM",
        "\tqm_portal_wq = alloc_workqueue(\"qman_portal_wq\", 0, 1);\n",
        "\t/* F-333: keep MR/ERN/CSCI drain ahead of nice-0 ksoftirqd / threaded NAPI. */\n"
        "\tqm_portal_wq = alloc_workqueue(\"qman_portal_wq\",\n"
        "\t\t\t\t       WQ_HIGHPRI | WQ_MEM_RECLAIM, 1);\n",
    ),
    (
        BMAN_C,
        "bman portal request_irq IRQF_NOBALANCING",
        "\tif (request_irq(c->irq, portal_isr, 0, portal->irqname,\tportal)) {\n",
        "\t/* F-333: portal ISR and local_irq_save() must stay on the portal's CPU. */\n"
        "\tif (request_irq(c->irq, portal_isr, IRQF_NOBALANCING, portal->irqname, portal)) {\n",
    ),
    (
        DPAA_SYS_H,
        "dpaa_set_portal_irq_affinity drop irq_can_set_affinity guard",
        "static inline int dpaa_set_portal_irq_affinity(struct device *dev,\n"
        "\t\t\t\t\t       int irq, int cpu)\n"
        "{\n"
        "\tint ret = 0;\n"
        "\n"
        "\tif (!irq_can_set_affinity(irq)) {\n"
        "\t\tdev_err(dev, \"unable to set IRQ affinity\\n\");\n"
        "\t\treturn -EINVAL;\n"
        "\t}\n",
        "static inline int dpaa_set_portal_irq_affinity(struct device *dev,\n"
        "\t\t\t\t\t       int irq, int cpu)\n"
        "{\n"
        "\tint ret = 0;\n"
        "\n"
        "\t/* F-333: IRQF_NOBALANCING clears irq_can_set_affinity(); steer directly. */\n",
    ),
]


# Linux 7.x made per-CPU workqueues explicit (WQ_PERCPU); keep it so max_active=1
# remains per-CPU serialization.
WQ_7X_OLD = "\tqm_portal_wq = alloc_workqueue(\"qman_portal_wq\", WQ_PERCPU, 1);\n"
WQ_7X_NEW = (
    "\t/* F-333: keep MR/ERN/CSCI drain ahead of nice-0 ksoftirqd / threaded NAPI. */\n"
    "\tqm_portal_wq = alloc_workqueue(\"qman_portal_wq\",\n"
    "\t\t\t\t       WQ_PERCPU | WQ_HIGHPRI | WQ_MEM_RECLAIM, 1);\n"
)


def adapt_7x(src, edit):
    path, label, old, new = edit
    if path == QMAN_C and "WQ_HIGHPRI" in new and (WQ_7X_OLD in src or WQ_7X_NEW in src):
        return (path, label, WQ_7X_OLD, WQ_7X_NEW)
    return edit


def main():
    paths = list(dict.fromkeys(p for p, _lbl, _old, _new in EDITS))
    srcs = {}
    for path in paths:
        try:
            with open(path) as f:
                srcs[path] = f.read()
        except FileNotFoundError:
            print(f"### {MARK}: FATAL: {path} not found")
            return 1

    edits = [adapt_7x(srcs[path], (path, label, old, new)) for path, label, old, new in EDITS]

    applied = []
    pending = []
    missing = []
    for path, label, old, new in edits:
        has_new = new in srcs[path]
        old_cnt = srcs[path].count(old)
        if has_new and old_cnt == 0:
            applied.append(label)
        elif not has_new and old_cnt == 1:
            pending.append((path, label, old, new))
        else:
            missing.append(f"{label} in {path} (old_cnt={old_cnt}, has_new={has_new})")

    if missing:
        print(f"### {MARK}: FATAL: anchor mismatch: {'; '.join(missing)}")
        return 1
    if len(applied) == len(edits):
        print(f"### {MARK}: already applied")
        return 0
    if applied:
        print(f"### {MARK}: FATAL: partially applied ({', '.join(applied)})")
        return 1

    for path, _label, old, new in pending:
        srcs[path] = srcs[path].replace(old, new, 1)

    for path, src in srcs.items():
        with open(path, "w") as f:
            f.write(src)

    print(f"### {MARK}: pinned QMan/BMan portal IRQs with IRQF_NOBALANCING and promoted qman_portal_wq")
    return 0


if __name__ == "__main__":
    sys.exit(main())
