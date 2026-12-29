"""F-346: 1G Fiber SFP Clause-37 Autoneg <-> Fixed 1000BASE-X RX-frame-verified
auto-fallback in pcs-lynx and fman_memac.

Some 1G optical SFP transceivers/peers require Clause-37 in-band autonegotiation
while others disable Clause-37 and operate in fixed 1000BASE-X only; forcing
fixed mode blindly against a Clause-37 peer causes a one-way link where PCS sync
comes up locally while the peer discards traffic waiting for AN.

1. include/linux/pcs-lynx.h & drivers/net/pcs/pcs-lynx.c:
   - Add force_1000basex_fixed on struct lynx_pcs so lynx_pcs_get_state() and
     lynx_pcs_config() treat 1000BASE-X as PHYLINK_PCS_NEG_INBAND_DISABLED while
     in fixed fallback mode (allowing phylink to bring mEMAC RX/TX up instead
     of failing Clause-37 LPA decode).
   - Export lynx_pcs_set_1000basex_fixed() and lynx_pcs_read_c22_link().

2. drivers/net/ethernet/freescale/fman/fman_memac.c:
   - Add module parameter pcs_1g_autoneg (2 = auto default, 1 = Clause-37 AN,
     0 = fixed 1000BASE-X).
   - Run 1 Hz memac_1g_pcs_auto_step() delayed_work while configured in
     PHY_INTERFACE_MODE_1000BASEX. It applies a run-time parameter write; with
     pcs_1g_autoneg == 2:
       * 3 s without link -> toggle Clause-37 AN <-> fixed 1000BASE-X
       * In fixed mode, verify mEMAC rfrm advances within 10 s; if 0 RX frames
         arrive in 10 s (one-way link) or link drops, revert immediately to
         Clause-37 AN.

Applies after F-345. Idempotent; count-gated anchors.
"""

import sys

MARK = "F-346"

PCS_LYNX_H = "include/linux/pcs-lynx.h"
PCS_LYNX_C = "drivers/net/pcs/pcs-lynx.c"
MEMAC_C = "drivers/net/ethernet/freescale/fman/fman_memac.c"

PCS_LYNX_H_EDITS = [
    (
        "declare lynx_pcs 1000basex helpers",
        "void lynx_pcs_destroy(struct phylink_pcs *pcs);\n",
        ("void lynx_pcs_destroy(struct phylink_pcs *pcs);\n"
        "/* F-346: 1000BASE-X Clause-37 <-> fixed fallback helpers */\n"
        "int lynx_pcs_set_1000basex_fixed(struct phylink_pcs *pcs, bool fixed);\n"
        "bool lynx_pcs_read_c22_link(struct phylink_pcs *pcs);\n"),
    ),
]

PCS_LYNX_C_EDITS = [
    (
        "add force_1000basex_fixed to struct lynx_pcs",
        ("struct lynx_pcs {\n"
        "\tstruct phylink_pcs pcs;\n"
        "\tstruct mdio_device *mdio;\n"
        "};\n"),
        ("struct lynx_pcs {\n"
        "\tstruct phylink_pcs pcs;\n"
        "\tstruct mdio_device *mdio;\n"
        "\tbool force_1000basex_fixed;\t/* F-346 */\n"
        "};\n"),
    ),
    (
        "honor force_1000basex_fixed in lynx_pcs_get_state",
        ("\tstruct lynx_pcs *lynx = phylink_pcs_to_lynx(pcs);\n"
        "\n"
        "\tswitch (state->interface) {\n"),
        ("\tstruct lynx_pcs *lynx = phylink_pcs_to_lynx(pcs);\n"
        "\n"
        "\tif (state->interface == PHY_INTERFACE_MODE_1000BASEX &&\n"
        "\t    READ_ONCE(lynx->force_1000basex_fixed))\n"
        "\t\tneg_mode = PHYLINK_PCS_NEG_INBAND_DISABLED;\n"
        "\n"
        "\tswitch (state->interface) {\n"),
    ),
    (
        "honor force_1000basex_fixed in lynx_pcs_config",
        ("\tstruct lynx_pcs *lynx = phylink_pcs_to_lynx(pcs);\n"
        "\n"
        "\tswitch (ifmode) {\n"),
        ("\tstruct lynx_pcs *lynx = phylink_pcs_to_lynx(pcs);\n"
        "\n"
        "\tif (ifmode == PHY_INTERFACE_MODE_1000BASEX &&\n"
        "\t    READ_ONCE(lynx->force_1000basex_fixed))\n"
        "\t\tneg_mode = PHYLINK_PCS_NEG_INBAND_DISABLED;\n"
        "\n"
        "\tswitch (ifmode) {\n"),
    ),
    (
        "implement lynx_pcs_set_1000basex_fixed and lynx_pcs_read_c22_link",
        ("static void lynx_pcs_an_restart(struct phylink_pcs *pcs)\n"
        "{\n"
        "\tstruct lynx_pcs *lynx = phylink_pcs_to_lynx(pcs);\n"
        "\n"
        "\tphylink_mii_c22_pcs_an_restart(lynx->mdio);\n"
        "}\n"),
        ("static void lynx_pcs_an_restart(struct phylink_pcs *pcs)\n"
        "{\n"
        "\tstruct lynx_pcs *lynx = phylink_pcs_to_lynx(pcs);\n"
        "\n"
        "\tif (READ_ONCE(lynx->force_1000basex_fixed))\n"
        "\t\treturn;\n"
        "\tphylink_mii_c22_pcs_an_restart(lynx->mdio);\n"
        "}\n"
        "\n"
        "int lynx_pcs_set_1000basex_fixed(struct phylink_pcs *pcs, bool fixed)\n"
        "{\n"
        "\tstruct lynx_pcs *lynx;\n"
        "\tu16 bmcr;\n"
        "\tint err;\n"
        "\n"
        "\tif (IS_ERR_OR_NULL(pcs))\n"
        "\t\treturn -EINVAL;\n"
        "\tlynx = phylink_pcs_to_lynx(pcs);\n"
        "\tWRITE_ONCE(lynx->force_1000basex_fixed, fixed);\n"
        "\tbmcr = fixed ? 0 : (BMCR_ANENABLE | BMCR_ANRESTART);\n"
        "\terr = mdiodev_modify(lynx->mdio, MII_BMCR,\n"
        "\t\t\t     BMCR_ANENABLE | BMCR_ANRESTART | BMCR_ISOLATE,\n"
        "\t\t\t     bmcr);\n"
        "\tif (!err)\n"
        "\t\tphylink_pcs_change(pcs, false);\n"
        "\treturn err;\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(lynx_pcs_set_1000basex_fixed);\n"
        "\n"
        "bool lynx_pcs_read_c22_link(struct phylink_pcs *pcs)\n"
        "{\n"
        "\tstruct lynx_pcs *lynx;\n"
        "\tint bmsr;\n"
        "\n"
        "\tif (IS_ERR_OR_NULL(pcs))\n"
        "\t\treturn false;\n"
        "\tlynx = phylink_pcs_to_lynx(pcs);\n"
        "\tbmsr = mdiodev_read(lynx->mdio, MII_BMSR);\n"
        "\tif (bmsr >= 0 && !(bmsr & BMSR_LSTATUS))\n"
        "\t\tbmsr = mdiodev_read(lynx->mdio, MII_BMSR);\n"
        "\treturn bmsr >= 0 && !!(bmsr & BMSR_LSTATUS);\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(lynx_pcs_read_c22_link);\n"),
    ),
]

MEMAC_EDITS = [
    (
        "include moduleparam/workqueue and define pcs_1g_autoneg",
        ("#include <linux/phy/phy.h>\n"
        "#include <linux/of_mdio.h>\n"),
        ("#include <linux/phy/phy.h>\n"
        "#include <linux/of_mdio.h>\n"
        "#include <linux/moduleparam.h>\n"
        "#include <linux/workqueue.h>\n"
        "\n"
        "/* F-346: 1G fiber SFP Clause-37 AN <-> fixed 1000BASE-X mode:\n"
        " *   2 = auto fallback with RX-frame verification (default)\n"
        " *   1 = Clause-37 in-band autonegotiation only\n"
        " *   0 = fixed 1000BASE-X (no Clause-37 AN)\n"
        " */\n"
        "static int pcs_1g_autoneg = 2;\n"
        "module_param(pcs_1g_autoneg, int, 0644);\n"
        "MODULE_PARM_DESC(pcs_1g_autoneg,\n"
        "\t\t \"1000BASE-X PCS autoneg mode (0=fixed, 1=clause37, 2=auto)\");\n"),
    ),
    (
        "add 1G PCS auto-fallback state fields to struct fman_mac",
        ("\tbool allmulti_enabled;\n"
        "\tbool rgmii_no_half_duplex;\n"
        "};\n"),
        ("\tbool allmulti_enabled;\n"
        "\tbool rgmii_no_half_duplex;\n"
        "\t/* F-346: 1000BASE-X Clause-37 <-> fixed auto-fallback state */\n"
        "\tstruct delayed_work pcs_1g_work;\n"
        "\tbool pcs_1g_active;\n"
        "\tbool pcs_1g_fixed;\n"
        "\tbool pcs_1g_link;\n"
        "\tbool pcs_1g_heard;\n"
        "\tu8 pcs_1g_down_ticks;\n"
        "\tu8 pcs_1g_quiet_ticks;\n"
        "\tbool pcs_1g_forced;\n"
        "\tbool pcs_1g_inband_an;\n"
        "\tu64 pcs_1g_rx_snap;\n"
        "};\n"),
    ),
    (
        "stop pcs_1g_work before serdes power-off in memac_disable",
        ("static void memac_disable(struct fman_mac *memac)\n"
        "{\n"
        "\tphy_power_off(memac->serdes);\n"
        "\tphy_exit(memac->serdes);\n"
        "}\n"),
        ("static void memac_disable(struct fman_mac *memac)\n"
        "{\n"
        "\tWRITE_ONCE(memac->pcs_1g_active, false);\n"
        "\tcancel_delayed_work_sync(&memac->pcs_1g_work);\n"
        "\tphy_power_off(memac->serdes);\n"
        "\tphy_exit(memac->serdes);\n"
        "}\n"),
    ),
    (
        "add memac_1g_pcs_auto_step and wire memac_mac_config",
        ("static void memac_mac_config(struct phylink_config *config, unsigned int mode,\n"
        "\t\t\t     const struct phylink_link_state *state)\n"
        "{\n"
        "\tstruct mac_device *mac_dev = fman_config_to_mac(config);\n"
        "\tstruct memac_regs __iomem *regs = mac_dev->fman_mac->regs;\n"
        "\tu32 tmp = ioread32be(&regs->if_mode);\n"
        "\n"
        "\ttmp &= ~(IF_MODE_MASK | IF_MODE_RGMII);\n"
        "\ttmp |= memac_if_mode(state->interface);\n"
        "\tif (phylink_autoneg_inband(mode))\n"
        "\t\ttmp |= IF_MODE_RGMII_AUTO;\n"
        "\tiowrite32be(tmp, &regs->if_mode);\n"
        "}\n"),
        ("static u64 memac_read_rfrm(struct memac_regs __iomem *regs)\n"
        "{\n"
        "\tu32 hi1, lo, hi2;\n"
        "\n"
        "\tdo {\n"
        "\t\thi1 = ioread32be(&regs->rfrm_u);\n"
        "\t\tlo = ioread32be(&regs->rfrm_l);\n"
        "\t\thi2 = ioread32be(&regs->rfrm_u);\n"
        "\t} while (hi1 != hi2);\n"
        "\treturn ((u64)hi1 << 32) | lo;\n"
        "}\n"
        "\n"
        "static void memac_1g_pcs_auto_step(struct work_struct *work)\n"
        "{\n"
        "\tstruct fman_mac *memac =\n"
        "\t\tcontainer_of(to_delayed_work(work), struct fman_mac, pcs_1g_work);\n"
        "\tint mode = READ_ONCE(pcs_1g_autoneg);\n"
        "\tbool hw_link;\n"
        "\tu64 rx_pkts;\n"
        "\n"
        "\tif (!READ_ONCE(memac->pcs_1g_active) || IS_ERR_OR_NULL(memac->sgmii_pcs))\n"
        "\t\treturn;\n"
        "\t/* The parameter was changed at run time: program the forced mode\n"
        "\t * once and keep polling, so writing 2 resumes the fallback. */\n"
        "\tif (mode == 0 || mode == 1) {\n"
        "\t\tif (!memac->pcs_1g_forced || memac->pcs_1g_fixed != !mode) {\n"
        "\t\t\tmemac->pcs_1g_forced = true;\n"
        "\t\t\tmemac->pcs_1g_fixed = !mode;\n"
        "\t\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs, !mode);\n"
        "\t\t}\n"
        "\t\tgoto again;\n"
        "\t}\n"
        "\t/* Respect explicit ethtool autoneg off / MLO_AN_FIXED in auto mode. */\n"
        "\tif (!READ_ONCE(memac->pcs_1g_inband_an)) {\n"
        "\t\tif (memac->pcs_1g_forced || !memac->pcs_1g_fixed) {\n"
        "\t\t\tmemac->pcs_1g_forced = false;\n"
        "\t\t\tmemac->pcs_1g_fixed = true;\n"
        "\t\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs, true);\n"
        "\t\t}\n"
        "\t\tgoto again;\n"
        "\t}\n"
        "\tif (memac->pcs_1g_forced) {\n"
        "\t\tmemac->pcs_1g_forced = false;\n"
        "\t\tmemac->pcs_1g_fixed = false;\n"
        "\t\tmemac->pcs_1g_link = false;\n"
        "\t\tmemac->pcs_1g_heard = false;\n"
        "\t\tmemac->pcs_1g_down_ticks = 0;\n"
        "\t\tmemac->pcs_1g_quiet_ticks = 0;\n"
        "\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs, false);\n"
        "\t}\n"
        "\n"
        "\thw_link = lynx_pcs_read_c22_link(memac->sgmii_pcs);\n"
        "\trx_pkts = memac_read_rfrm(memac->regs);\n"
        "\n"
        "\tif (hw_link) {\n"
        "\t\tmemac->pcs_1g_down_ticks = 0;\n"
        "\t\tif (memac->pcs_1g_fixed && !memac->pcs_1g_heard) {\n"
        "\t\t\tif (rx_pkts != memac->pcs_1g_rx_snap) {\n"
        "\t\t\t\tmemac->pcs_1g_heard = true;\n"
        "\t\t\t} else if (++memac->pcs_1g_quiet_ticks >= 10) {\n"
        "\t\t\t\tmemac->pcs_1g_fixed = false;\n"
        "\t\t\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs,\n"
        "\t\t\t\t\t\t\t     false);\n"
        "\t\t\t\thw_link = false;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t} else if (memac->pcs_1g_link && memac->pcs_1g_fixed) {\n"
        "\t\tmemac->pcs_1g_fixed = false;\n"
        "\t\tmemac->pcs_1g_down_ticks = 0;\n"
        "\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs, false);\n"
        "\t} else if (++memac->pcs_1g_down_ticks >= 3) {\n"
        "\t\tmemac->pcs_1g_fixed = !memac->pcs_1g_fixed;\n"
        "\t\tmemac->pcs_1g_down_ticks = 0;\n"
        "\t\tmemac->pcs_1g_quiet_ticks = 0;\n"
        "\t\tmemac->pcs_1g_heard = false;\n"
        "\t\tmemac->pcs_1g_rx_snap = rx_pkts;\n"
        "\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs,\n"
        "\t\t\t\t\t     memac->pcs_1g_fixed);\n"
        "\t}\n"
        "\n"
        "\tmemac->pcs_1g_link = hw_link;\n"
        "again:\n"
        "\tif (READ_ONCE(memac->pcs_1g_active))\n"
        "\t\tschedule_delayed_work(&memac->pcs_1g_work, HZ);\n"
        "}\n"
        "\n"
        "static void memac_mac_config(struct phylink_config *config, unsigned int mode,\n"
        "\t\t\t     const struct phylink_link_state *state)\n"
        "{\n"
        "\tstruct mac_device *mac_dev = fman_config_to_mac(config);\n"
        "\tstruct fman_mac *memac = mac_dev->fman_mac;\n"
        "\tstruct memac_regs __iomem *regs = memac->regs;\n"
        "\tu32 tmp = ioread32be(&regs->if_mode);\n"
        "\n"
        "\ttmp &= ~(IF_MODE_MASK | IF_MODE_RGMII);\n"
        "\ttmp |= memac_if_mode(state->interface);\n"
        "\tif (phylink_autoneg_inband(mode))\n"
        "\t\ttmp |= IF_MODE_RGMII_AUTO;\n"
        "\tiowrite32be(tmp, &regs->if_mode);\n"
        "\n"
        "\tif (state->interface == PHY_INTERFACE_MODE_1000BASEX &&\n"
        "\t    !IS_ERR_OR_NULL(memac->sgmii_pcs)) {\n"
        "\t\tint an_mode = READ_ONCE(pcs_1g_autoneg);\n"
        "\t\tbool inband_an = phylink_autoneg_inband(mode) &&\n"
        "\t\t\t\t linkmode_test_bit(ETHTOOL_LINK_MODE_Autoneg_BIT,\n"
        "\t\t\t\t\t\t   state->advertising);\n"
        "\t\tbool inband_changed = READ_ONCE(memac->pcs_1g_inband_an) != inband_an;\n"
        "\n"
        "\t\tWRITE_ONCE(memac->pcs_1g_inband_an, inband_an);\n"
        "\t\t/* The work runs in every mode, so a later write takes effect. */\n"
        "\t\tif (an_mode == 0 || an_mode == 1 || inband_changed ||\n"
        "\t\t    !READ_ONCE(memac->pcs_1g_active)) {\n"
        "\t\t\tWRITE_ONCE(memac->pcs_1g_active, false);\n"
        "\t\t\tcancel_delayed_work_sync(&memac->pcs_1g_work);\n"
        "\t\t\tmemac->pcs_1g_forced = an_mode == 0 || an_mode == 1;\n"
        "\t\t\tmemac->pcs_1g_fixed = an_mode == 0 ||\n"
        "\t\t\t\t\t      (an_mode == 2 && !inband_an);\n"
        "\t\t\tmemac->pcs_1g_link = false;\n"
        "\t\t\tmemac->pcs_1g_heard = false;\n"
        "\t\t\tmemac->pcs_1g_down_ticks = 0;\n"
        "\t\t\tmemac->pcs_1g_quiet_ticks = 0;\n"
        "\t\t\tmemac->pcs_1g_rx_snap = memac_read_rfrm(regs);\n"
        "\t\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs,\n"
        "\t\t\t\t\t\t     memac->pcs_1g_fixed);\n"
        "\t\t\tWRITE_ONCE(memac->pcs_1g_active, true);\n"
        "\t\t\tschedule_delayed_work(&memac->pcs_1g_work, HZ);\n"
        "\t\t}\n"
        "\t} else if (READ_ONCE(memac->pcs_1g_active)) {\n"
        "\t\tWRITE_ONCE(memac->pcs_1g_active, false);\n"
        "\t\tcancel_delayed_work_sync(&memac->pcs_1g_work);\n"
        "\t\tif (!IS_ERR_OR_NULL(memac->sgmii_pcs))\n"
        "\t\t\tlynx_pcs_set_1000basex_fixed(memac->sgmii_pcs, false);\n"
        "\t}\n"
        "}\n"),
    ),
    (
        "cancel pcs_1g_work in memac_free and init in memac_config",
        ("static int memac_free(struct fman_mac *memac)\n"
        "{\n"
        "\tfree_init_resources(memac);\n"
        "\n"
        "\tpcs_put(memac->sgmii_pcs);\n"),
        ("static int memac_free(struct fman_mac *memac)\n"
        "{\n"
        "\tWRITE_ONCE(memac->pcs_1g_active, false);\n"
        "\tcancel_delayed_work_sync(&memac->pcs_1g_work);\n"
        "\tfree_init_resources(memac);\n"
        "\n"
        "\tpcs_put(memac->sgmii_pcs);\n"),
    ),
    (
        "INIT_DELAYED_WORK in memac_config before any memac_free error path",
        ("\tif (!memac)\n"
        "\t\treturn NULL;\n"
        "\n"
        "\t/* allocate memory for the m_emac driver parameters data structure */\n"),
        ("\tif (!memac)\n"
        "\t\treturn NULL;\n"
        "\tINIT_DELAYED_WORK(&memac->pcs_1g_work, memac_1g_pcs_auto_step);\n"
        "\n"
        "\t/* allocate memory for the m_emac driver parameters data structure */\n"),
    ),
]


def apply_one(path: str, edits: list[tuple[str, str, str]]) -> None:
    try:
        with open(path) as f:
            s = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {path} not found")
        sys.exit(1)

    if MARK in s:
        for name, _old, new in edits:
            if new not in s:
                print(f"### {MARK}: FATAL: marker present in {path} but '{name}' missing")
                sys.exit(1)
        print(f"### {MARK}: {path} already applied")
        return

    for name, old, new in edits:
        n = s.count(old)
        if n != 1:
            print(f"### {MARK}: FATAL: '{name}' in {path} matched {n} times (expected 1)")
            sys.exit(1)
        s = s.replace(old, new, 1)

    with open(path, "w") as f:
        f.write(s)
    print(f"### {MARK}: applied {len(edits)} edit(s) to {path}")


def main() -> None:
    apply_one(PCS_LYNX_H, PCS_LYNX_H_EDITS)
    apply_one(PCS_LYNX_C, PCS_LYNX_C_EDITS)
    apply_one(MEMAC_C, MEMAC_EDITS)


if __name__ == "__main__":
    main()
