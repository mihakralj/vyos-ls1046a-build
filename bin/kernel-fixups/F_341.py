"""F-341: bound FMan QMan channel lookups to their port ID tables."""

from pathlib import Path
import sys

FMAN_C = "drivers/net/ethernet/freescale/fman/fman.c"
MARK = "F-341"
OLD = (
    "u32 fman_get_qman_channel_id(struct fman *fman, u32 port_id)\n"
    "{\n"
    "\tint i;\n"
    "\n"
    "\tif (fman->state->rev_info.major >= 6) {\n"
    "\t\tstatic const u32 port_ids[] = {\n"
    "\t\t\t0x30, 0x31, 0x28, 0x29, 0x2a, 0x2b,\n"
    "\t\t\t0x2c, 0x2d, 0x2, 0x3, 0x4, 0x5, 0x7, 0x7\n"
    "\t\t};\n"
    "\n"
    "\t\tfor (i = 0; i < fman->state->num_of_qman_channels; i++) {\n"
    "\t\t\tif (port_ids[i] == port_id)\n"
    "\t\t\t\tbreak;\n"
    "\t\t}\n"
    "\t} else {\n"
    "\t\tstatic const u32 port_ids[] = {\n"
    "\t\t\t0x30, 0x28, 0x29, 0x2a, 0x2b, 0x2c, 0x1,\n"
    "\t\t\t0x2, 0x3, 0x4, 0x5, 0x7, 0x7\n"
    "\t\t};\n"
    "\n"
    "\t\tfor (i = 0; i < fman->state->num_of_qman_channels; i++) {\n"
    "\t\t\tif (port_ids[i] == port_id)\n"
    "\t\t\t\tbreak;\n"
    "\t\t}\n"
    "\t}\n"
    "\n"
    "\tif (i == fman->state->num_of_qman_channels)\n"
    "\t\treturn 0;\n"
    "\n"
    "\treturn fman->state->qman_channel_base + i;\n"
    "}\n"
)
NEW = (
    "u32 fman_get_qman_channel_id(struct fman *fman, u32 port_id)\n"
    "{\n"
    "\tu32 i, n;\n"
    "\n"
    "\tif (fman->state->rev_info.major >= 6) {\n"
    "\t\tstatic const u32 port_ids[] = {\n"
    "\t\t\t0x30, 0x31, 0x28, 0x29, 0x2a, 0x2b,\n"
    "\t\t\t0x2c, 0x2d, 0x2, 0x3, 0x4, 0x5, 0x7, 0x7\n"
    "\t\t};\n"
    "\n"
    "\t\tn = min_t(u32, fman->state->num_of_qman_channels, ARRAY_SIZE(port_ids));\n"
    "\t\tfor (i = 0; i < n; i++) {\n"
    "\t\t\tif (port_ids[i] == port_id)\n"
    "\t\t\t\tbreak;\n"
    "\t\t}\n"
    "\t} else {\n"
    "\t\tstatic const u32 port_ids[] = {\n"
    "\t\t\t0x30, 0x28, 0x29, 0x2a, 0x2b, 0x2c, 0x1,\n"
    "\t\t\t0x2, 0x3, 0x4, 0x5, 0x7, 0x7\n"
    "\t\t};\n"
    "\n"
    "\t\tn = min_t(u32, fman->state->num_of_qman_channels, ARRAY_SIZE(port_ids));\n"
    "\t\tfor (i = 0; i < n; i++) {\n"
    "\t\t\tif (port_ids[i] == port_id)\n"
    "\t\t\t\tbreak;\n"
    "\t\t}\n"
    "\t}\n"
    "\n"
    "\tif (i == n)\n"
    "\t\treturn 0;\n"
    "\n"
    "\treturn fman->state->qman_channel_base + i;\n"
    "}\n"
)
PREVIOUS = NEW.replace("u32 i, n;", "int i, n;").replace("min_t(u32,", "min_t(int,")


def main():
    path = Path(FMAN_C)
    try:
        src = path.read_text()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {FMAN_C} not found")
        return 1

    if src.count(NEW) == 1 and src.count(OLD) == 0 and src.count(PREVIOUS) == 0:
        print(f"### {MARK}: already applied")
        return 0

    if src.count(OLD) == 1 and src.count(NEW) == 0 and src.count(PREVIOUS) == 0:
        anchor = OLD
    elif src.count(PREVIOUS) == 1 and src.count(OLD) == 0 and src.count(NEW) == 0:
        anchor = PREVIOUS
    else:
        print(f"### {MARK}: FATAL: expected one unique function anchor in {FMAN_C}")
        return 1

    path.write_text(src.replace(anchor, NEW, 1))
    print(f"### {MARK}: bounded QMan channel lookup to port ID table")
    return 0


if __name__ == "__main__":
    sys.exit(main())
