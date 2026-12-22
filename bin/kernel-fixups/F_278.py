"""F-278: prevent supported sysfs unbind of the FMan parent.

fman_pcd_release() runs from a void devm action, so it cannot veto driver-core
teardown after an ehash drain fails. PCD init and action registration are the
last step of fman_probe(); a registration failure invokes the action immediately
before any PCD consumers exist. FMan is built in (=y), OF_OVERLAY is disabled,
and FMan suppresses sysfs bind attrs, so supported runtime removal is
unavailable.
"""

import sys

PATH = "drivers/net/ethernet/freescale/fman/fman.c"
MARKER = "F-278: no sysfs unbind"

OLD = (
    "static struct platform_driver fman_driver = {\n"
    "\t.driver = {\n"
    "\t\t.name = \"fsl-fman\",\n"
    "\t\t.of_match_table = fman_match,\n"
    "\t},\n"
)

NEW = (
    "static struct platform_driver fman_driver = {\n"
    "\t.driver = {\n"
    "\t\t.name = \"fsl-fman\",\n"
    "\t\t.of_match_table = fman_match,\n"
    "\t\t/* F-278: no sysfs unbind; board config disables OF_OVERLAY\n"
    "\t\t * because fman_pcd_release() cannot veto live devres teardown. */\n"
    "\t\t.suppress_bind_attrs = true,\n"
    "\t},\n"
)


def validate_release_lifecycle(source):
    if source.count("fman_pcd_release_action, pcd)") != 1:
        return "devm PCD release registration must occur exactly once"

    driver_start = source.find("static struct platform_driver fman_driver = {")
    if driver_start < 0:
        return "FMan platform driver not found"
    driver = source[driver_start:].split("\n};", 1)[0]
    if ".suppress_bind_attrs = true," not in driver:
        return "FMan driver must suppress sysfs bind attributes"

    probe_start = source.find("static int fman_probe(")
    probe_end = source.find("\nstatic const struct of_device_id fman_match[]", probe_start)
    if probe_start < 0 or probe_end < 0:
        return "fman_probe boundary not found"
    probe = source[probe_start:probe_end]
    action = probe.find("devm_add_action_or_reset(dev,")
    init = probe.find("fman_pcd_init(fman)")
    if action < 0 or init < 0 or init >= action:
        return "PCD devres action must follow PCD initialization"
    after_action = probe[action:]
    if after_action.count("return ") != 1 or after_action.count("return 0;") != 1:
        return "fman_probe must not add a failure return after PCD action registration"
    if "goto " in after_action:
        return "fman_probe must not add a failure jump after PCD action registration"
    return None


try:
    with open(PATH) as stream:
        source = stream.read()
except FileNotFoundError:
    print(f"### F-278: FATAL: {PATH} not found")
    sys.exit(1)

error = validate_release_lifecycle(source)
if error and MARKER in source:
    print(f"### F-278: FATAL: {error}")
    sys.exit(1)

if MARKER in source:
    print("### F-278: already applied")
    sys.exit(0)

count = source.count(OLD)
if count != 1:
    print(f"### F-278: FATAL: anchor found {count} times (expected 1)")
    sys.exit(1)

source = source.replace(OLD, NEW, 1)
error = validate_release_lifecycle(source)
if error:
    print(f"### F-278: FATAL: {error}")
    sys.exit(1)

with open(PATH, "w") as stream:
    stream.write(source)
print("### F-278: applied")
