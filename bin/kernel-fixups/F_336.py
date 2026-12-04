"""F-336: QMan portal DQRR interrupt period 100 -> 40 us.

Mainline programs every software portal's ITPR with QMAN_PIRQ_IPERIOD = 100,
so a lightly loaded portal holds a dequeued frame up to 100 us before the
DQRR interrupt fires. Every kernel-path packet pays it, once per DUT hop.
On .185 (testrig-cps.py, 12k conn/s) 100 -> 40 us cut connect p50 from
0.39 to 0.31 ms and p99 from 0.91 to 0.81 ms; 10 us gave only 0.29 / 0.79.
Not vendor parity: the NXP SDK and the vendor OpenWrt build both keep
CONFIG_FSL_QMAN_PIRQ_IPERIOD=100. `ethtool -C ethN rx-usecs` still overrides
it at runtime (dpaa_set_coalesce rewrites every portal). DQRR ITHRESH stays 12.

Idempotent; count-gated anchor.
"""

import sys

QMAN_C = "drivers/soc/fsl/qbman/qman.c"
MARK = "F-336"
OLD = "#define QMAN_PIRQ_IPERIOD 100\n"
NEW = "/* F-336: 40 us DQRR holdoff (measured CPS latency win); was 100. */\n#define QMAN_PIRQ_IPERIOD 40\n"


def main():
    try:
        with open(QMAN_C) as f:
            src = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {QMAN_C} not found")
        return 1

    if src.count(NEW) == 1 and src.count(OLD) == 0:
        print(f"### {MARK}: already applied")
        return 0
    if src.count(OLD) != 1:
        print(f"### {MARK}: FATAL: anchor count {src.count(OLD)} != 1 in {QMAN_C}")
        return 1

    with open(QMAN_C, "w") as f:
        f.write(src.replace(OLD, NEW, 1))
    print(f"### {MARK}: QMan portal ITPR default 100 -> 40 us")
    return 0


if __name__ == "__main__":
    sys.exit(main())
