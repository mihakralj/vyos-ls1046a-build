"""F-339: hash-table dispatch on an offline (O/H) port, for IPsec steering (T-OA-C2).

SEC returns its output to an O/H port's queue. Only the classifier microcode
checks SEC's status word, so that port needs a hash-table lookup even when its
table is empty. fman_pcd_fe_oh_attach() gives an O/H port its own routed-key
table:
  - two KeyGen schemes: the lower one builds the key and enters the table, the
    higher one takes the misses and enqueues to miss_fqid. The frame queue's
    Context A can override that queue with Context B (OVFQ); a miss of type
    ENQUE in the node would in turn override Context B.
  - the workspace of fman_pcd_fe_port_set(), unchanged.
  - flows through the existing fman_pcd_fe_flow_add()/_del().
The port must be configured, initialised and disabled, both for attach and for
detach.

fman_pcd_fe_oh_start() also writes NXP's O/H settings for this use
(fman_port_oh_adv_offload()). Without them good frames are lost to DMA bus errors
and frames the SEC refused are enqueued like good ones. With them the port drops
refused frames and releases their buffers; fman_pcd_fe_oh_discards() counts them.

Two more functions read the ICIDs of FMan ports and CPU portals: steering
is safe only where they are equal. Nothing calls any of this unless IPsec
steering is enabled.

Applies after F-338. Idempotent; count-gated anchors.
"""

import sys

FMAN = "drivers/net/ethernet/freescale/fman/"
MARK = "F-339"

KG_CODE = r"""/* F-323-KG-END */

/* F-339-KG-BEGIN */
static int kg_oh_disarm_locked(struct fman_keygen *keygen, u8 hw_port_id)
{
	int i, err, ret = 0;

	for (i = 0; i < FM_KG_MAX_NUM_OF_SCHEMES; i++) {
		struct keygen_scheme *s = &keygen->schemes[i];

		if (!s->used || s->hw_port_id != hw_port_id)
			continue;
		err = keygen_bind_port_to_schemes(keygen, (u8)i, false);
		if (!err)
			err = keygen_scheme_clear(keygen, (u8)i);
		if (err)
			ret = err;
	}
	return ret;
}

int fman_pcd_kg_oh_disarm(struct fman_pcd *pcd, u8 hw_port_id)
{
	struct fman *fman = fman_pcd_get_fman(pcd);
	struct mutex *lock = fman_pcd_get_lock(pcd);
	int err;

	if (hw_port_id < 0x02 || hw_port_id > 0x07)
		return -EINVAL;
	if (!fman || !fman->keygen)
		return -ENXIO;
	mutex_lock(lock);
	err = kg_oh_disarm_locked(fman->keygen, hw_port_id);
	mutex_unlock(lock);
	return err;
}

int fman_pcd_kg_oh_arm(struct fman_pcd *pcd, u8 hw_port_id, u32 ekfc,
		       u32 miss_fqid, u8 *miss_sid)
{
	struct fman *fman = fman_pcd_get_fman(pcd);
	struct mutex *lock = fman_pcd_get_lock(pcd);
	struct fman_keygen *keygen;
	struct keygen_scheme *slot;
	int i, n = 0, err = 0;
	u8 id[2];

	if (hw_port_id < 0x02 || hw_port_id > 0x07 || !ekfc)
		return -EINVAL;
	if (!fman || !fman->keygen)
		return -ENXIO;
	keygen = fman->keygen;

	mutex_lock(lock);
	for (i = 0; i < FM_KG_MAX_NUM_OF_SCHEMES; i++) {
		if (!keygen->schemes[i].used) {
			if (n < 2)
				id[n++] = (u8)i;
		} else if (keygen->schemes[i].hw_port_id == hw_port_id) {
			err = -EBUSY;
			goto out;
		}
	}
	if (n < 2) {
		err = -ENOSPC;
		goto out;
	}
	/* Both match every frame and the lowest one wins: table first, the
	 * miss scheme is entered only through the node's direct NIA.
	 */
	for (n = 0; n < 2 && !err; n++) {
		slot = &keygen->schemes[id[n]];
		memset(slot, 0, sizeof(*slot));
		slot->hw_port_id = hw_port_id;
		slot->base_fqid = miss_fqid;
		if (n) {
			slot->miss_rss = true;
		} else {
			slot->next_engine = 3;
			slot->ekfc = ekfc;
		}
		err = keygen_scheme_setup_verified(keygen, id[n]);
		if (err) {
			if (keygen_scheme_clear(keygen, id[n]))
				slot->used = true;	/* keep it out of reuse */
			break;
		}
		err = keygen_bind_port_to_schemes(keygen, id[n], true);
	}
	if (err)
		(void)kg_oh_disarm_locked(keygen, hw_port_id);
	else
		*miss_sid = id[1];
out:
	mutex_unlock(lock);
	return err;
}
/* F-339-KG-END */
"""

PCD_CODE = r"""EXPORT_SYMBOL_GPL(fman_pcd_fe_class_stats);
/* F-323-PCD-END */

/* F-339-PCD-BEGIN */
/*
 * Give an O/H port its own routed-key flow table. Frames that hit no flow go to
 * miss_fqid, or to Context B of the queue they came from if its Context A says
 * so. The port must be initialised and disabled. An Rx port must have been
 * engaged before: that builds the objects all tables share.
 */
int fman_pcd_fe_oh_attach(struct fman *fm, u8 hw_port_id, u32 miss_fqid)
{
	static const size_t size[3] = { 256, 64, 32 };
	unsigned long off[3] = { 0 };
	struct fman_pcd_ehash_table *t = NULL;
	struct muram_info *muram;
	struct fman_port *port;
	struct fman_pcd *pcd;
	bool kg = false;
	u8 sid = 0;
	int i, err;

	if (!fm || hw_port_id < 0x02 || hw_port_id > 0x07 || !miss_fqid)
		return -EINVAL;
	pcd = fman_get_pcd(fm);
	muram = fman_get_muram(fm);
	if (!pcd || !muram)
		return -ENXIO;
	port = fman_port_lookup_oh(fm, hw_port_id);
	if (!port)
		return -ENODEV;

	mutex_lock(&pcd->fe_lock);
	if (test_bit(hw_port_id, pcd->fe_port_armed)) {
		err = -EBUSY;
		goto out;
	}
	err = fman_pcd_fe_retained_check(pcd, hw_port_id);
	if (err)
		goto out;
	if (!pcd->fe_vm_chain_built || pcd->fe_vm_chain_faulted ||
	    pcd->fe_obs_armed) {
		err = -EAGAIN;
		goto out;
	}
	err = fman_pcd_port_ensure_params_page(pcd, port);
	if (err)
		goto out;

	for (i = 0; i < 3; i++) {
		unsigned long o = fman_pcd_muram_alloc(pcd, size[i]);

		if (IS_ERR_VALUE(o)) {
			err = (int)o;
			goto unwind;
		}
		off[i] = o;
		memset_io((void __iomem *)fman_muram_offset_to_vbase(muram, o),
			  0, size[i]);
	}
	err = fman_pcd_ehash_table_set(pcd, 0x7FFF,
				       fman_pcd_fe_profiles[FMAN_PCD_FE_PROFILE_ROUTED].key_size,
				       0);
	if (err)
		goto unwind;
	t = list_last_entry(&pcd->fe_ehash_tables, struct fman_pcd_ehash_table,
			    node);
	t->per_port = true;

	err = fman_pcd_kg_oh_arm(pcd, hw_port_id,
				 fman_pcd_fe_profiles[FMAN_PCD_FE_PROFILE_ROUTED].ekfc,
				 miss_fqid, &sid);
	if (err)
		goto unwind;
	kg = true;
	err = fman_pcd_fe_class_write_node(muram, off[0], 0, t,
					   pcd->fe_int_buf_off, true,
					   0x00480100U | sid);
	if (err)
		goto unwind;

	pcd->fe_scaffold_gro = off[0];
	pcd->fe_scaffold_mto = off[1];
	pcd->fe_scaffold_ato = off[2];
	pcd->fe_arming_v4_table = t;
	pcd->fe_arming_port_id = hw_port_id;
	err = fman_pcd_fe_port_set(pcd, hw_port_id);
	if (err) {
		if (fman_pcd_fe_port_find(pcd, hw_port_id))
			goto fault;
		/* Not handed over. A staged table would block every Rx port. */
		pcd->fe_scaffold_gro = 0;
		pcd->fe_scaffold_mto = 0;
		pcd->fe_scaffold_ato = 0;
		pcd->fe_arming_v4_table = NULL;
		pcd->fe_arming_port_id = 0;
		goto unwind;
	}
	err = fman_port_set_oh_cc_base(port, (u32)off[0]);
	if (err)
		goto fault;
	set_bit(hw_port_id, pcd->fe_port_armed);
	pr_info("fman_pcd: F-339 O/H port 0x%02x has a flow table, misses to scheme %u FQ 0x%x\n",
		hw_port_id, sid, miss_fqid);
	goto out;

unwind:
	/* The port is disabled and does not point here yet. */
	if (kg && fman_pcd_kg_oh_disarm(pcd, hw_port_id))
		goto fault;
	if (t && fman_pcd_ehash_table_free(pcd, t))
		goto fault;
	for (i = 0; i < 3; i++)
		if (off[i])
			fman_pcd_muram_free(pcd, off[i], size[i]);
	goto out;
fault:
	set_bit(hw_port_id, pcd->fe_port_faulted);
	pr_err("fman_pcd: F-339 O/H port 0x%02x attach failed (%d); state retained, do not enable the port\n",
	       hw_port_id, err);
out:
	mutex_unlock(&pcd->fe_lock);
	return err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_attach);

/* Inverse of attach. The port must be disabled and its table empty. */
int fman_pcd_fe_oh_detach(struct fman *fm, u8 hw_port_id)
{
	struct fman_port *port;
	struct fman_pcd *pcd;
	int err;

	if (!fm || hw_port_id < 0x02 || hw_port_id > 0x07)
		return -EINVAL;
	pcd = fman_get_pcd(fm);
	if (!pcd)
		return -ENXIO;
	port = fman_port_lookup_oh(fm, hw_port_id);
	if (!port)
		return -ENODEV;

	mutex_lock(&pcd->fe_lock);
	err = fman_pcd_fe_disarm_preflight_locked(pcd, hw_port_id);
	if (err || !test_bit(hw_port_id, pcd->fe_port_armed))
		goto out;
	clear_bit(hw_port_id, pcd->fe_port_armed);
	err = fman_port_set_oh_cc_base(port, 0);
	if (!err)
		err = fman_pcd_kg_oh_disarm(pcd, hw_port_id);
	if (!err)
		err = fman_pcd_fe_port_del(pcd, hw_port_id);
	if (err) {
		set_bit(hw_port_id, pcd->fe_port_faulted);
		pr_err("fman_pcd: F-339 O/H port 0x%02x detach uncertain (%d); state retained\n",
		       hw_port_id, err);
	}
out:
	mutex_unlock(&pcd->fe_lock);
	return err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_detach);
/* F-339-PCD-END */

/*
 * Set up an unused O/H port with a flow table and start it. miss_fqid also gets
 * the port's error frames. Frames for the port go to queues on *channel.
 */
/* F-339-START-BEGIN */
int fman_pcd_fe_oh_start(struct fman *fm, u8 hw_port_id, u32 miss_fqid, u32 *channel)
{
	struct fman_port *port;
	int err;

	port = fman_port_oh_prepare(fm, hw_port_id, miss_fqid);
	if (IS_ERR(port))
		return PTR_ERR(port);
	err = fman_pcd_fe_oh_attach(fm, hw_port_id, miss_fqid);
	if (err)
		return err;
	*channel = fman_port_get_qman_channel_id(port);
	err = fman_port_oh_adv_offload(port, (void __iomem *)
			fman_muram_offset_to_vbase(fman_get_muram(fm),
						   fman_port_get_params_page(port)));
	if (!err)
		err = fman_port_oh_enable(port, true);
	if (err) {
		fman_port_oh_enable(port, false);
		fman_pcd_fe_oh_detach(fm, hw_port_id);
	}
	return err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_start);

/* Frames a started O/H port has dropped for their status, modulo 2^32. */
u32 fman_pcd_fe_oh_discards(struct fman *fm, u8 hw_port_id)
{
	struct fman_port *port = fman_port_lookup_oh(fm, hw_port_id);

	return port ? fman_port_oh_discards(port) : 0;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_oh_discards);
/* F-339-START-END */

/* The ICID in the descriptors of frames that @hw_port_id enqueues (FMBM_SPICID). */
int fman_pcd_port_icid(struct fman *fm, u8 hw_port_id)
{
	if (!fm || !hw_port_id || hw_port_id >= ARRAY_SIZE(fm->liodn_offset))
		return -EINVAL;
	return fm->liodn_offset[hw_port_id] & 0x3ff;
}
EXPORT_SYMBOL_GPL(fman_pcd_port_icid);
"""

PORT_OLD = "EXPORT_SYMBOL_GPL(fman_port_lookup_oh);\n"
PORT_NEW = PORT_OLD + r"""
/*
 * F-339: initialise an O/H port that nothing has used since boot, leaving it
 * disabled. A second call with the same queue, after a failed start, returns it
 * again: a second init would book the port's FIFO twice.
 */
struct fman_port *fman_port_oh_prepare(struct fman *fm, u8 port_id, u32 fqid)
{
	struct fman_port_params params = {};
	struct fman_port *p, *port = NULL;
	int err;

	mutex_lock(&fman_port_active_lock);
	list_for_each_entry(p, &fman_port_active_list, node)
		if (p->dts_params.type == FMAN_PORT_TYPE_OH &&
		    p->dts_params.fman == fm && p->dts_params.id == port_id)
			port = p;
	mutex_unlock(&fman_port_active_lock);
	if (!port)
		return ERR_PTR(-ENODEV);
	if (port->bmi_regs) {
		if (port->cfg ||
		    ioread32be(&port->bmi_regs->oh.fmbm_ocfg) & BMI_PORT_CFG_EN ||
		    ioread32be(&port->bmi_regs->oh.fmbm_oefqid) != fqid)
			return ERR_PTR(-EBUSY);
		return port;
	}
	params.specific_params.non_rx_params.dflt_fqid = fqid;
	params.specific_params.non_rx_params.err_fqid = fqid;
	err = fman_port_config(port, &params);
	if (!err)
		err = fman_port_init(port);
	return err ? ERR_PTR(err) : port;
}
"""

ADV_OLD = "EXPORT_SYMBOL_GPL(fman_port_adv_offload);\n"
ADV_NEW = ADV_OLD + r"""
/* F-339-PORT-BEGIN */
/*
 * NXP's settings for an O/H port with flow tables: FM_PORT_Init(), FM_PORT_SetPCD(),
 * FM_PORT_ConfigureMuramPage() and FM_RFSDM_DEFAULT of its SDK. They replace what
 * init_bmi_oh() and init_qmi() wrote. The port must be disabled; @page is its
 * FM_CTL parameter page.
 *
 * The classifier only marks a frame that the SEC refused (CLS_DISCARD). The discard
 * mask makes the BMI drop it; with OP_FIX_EN and the page's discard mask the
 * microcode releases its buffer, which is lost otherwise. EBD in FMBM_OPP is no
 * substitute: it releases the buffers of good frames as well.
 */
int fman_port_oh_adv_offload(struct fman_port *port, void __iomem *page)
{
	struct fman_port_oh_bmi_regs __iomem *bmi;
	u32 __iomem *pp = page;
	int i;

	if (!port || !page || port->port_type != FMAN_PORT_TYPE_OH)
		return -EINVAL;
	bmi = &port->bmi_regs->oh;
	if (ioread32be(&bmi->fmbm_ocfg) & BMI_PORT_CFG_EN)
		return -EBUSY;
	{
		const struct {
			u32 __iomem *reg;
			u32 val;
		} set[] = {
			{ pp + FMAN_PP_MISC_OFF / 4, FMAN_PP_MISC_ALWAYS_ON |
			  FMAN_PP_OFFLOAD_SUPPORT_EN | 0x80000000 },	/* OP_FIX_EN */
			{ pp + 0x50 / 4, 0x00440000 },		/* after the fetch: parser */
			{ &port->qmi_regs->fmqm_pndn, 0x00000018 }, /* FM_CTL: PRE_BMI_FETCH_FULL_FRAME */
			{ &bmi->fmbm_ofne, 0x00000012 },	/* FM_CTL: POST_BMI_FETCH */
			{ &bmi->fmbm_ofene, 0x00000022 },	/* FM_CTL: POST_BMI_ENQ */
			{ &bmi->fmbm_ocmne, 0x0000000e },	/* FM_CTL: POP_TO_N_STEP */
			{ &bmi->fmbm_ofca, 0x820c0000 },	/* ORDER, SYNC, MR = MA | DEAS */
			{ &bmi->fmbm_ofsdm, 0x010ee3e8 },	/* discard: FM_RFSDM_DEFAULT */
			{ &bmi->fmbm_ofsem, 0x06600000 },	/* error queue: the rest */
			{ pp + FMAN_PP_ERRDISC_OFF / 4, 0x076ee3e8 }, /* both */
			{ pp + 0x48 / 4, 0x010ee3e8 },		/* discardMask: as fmbm_ofsdm */
			{ &bmi->fmbm_ostc, 0x80000000 },	/* count */
		};

		for (i = 0; i < ARRAY_SIZE(set); i++)
			iowrite32be(set[i].val, set[i].reg);
		for (i = 0; i < ARRAY_SIZE(set); i++) {
			if (ioread32be(set[i].reg) == set[i].val)
				continue;
			dev_err(port->dev, "F-339: O/H setting %d reads 0x%08x, not 0x%08x\n",
				i, ioread32be(set[i].reg), set[i].val);
			return -EIO;
		}
	}
	return 0;
}

/* Frames dropped for their status (FMBM_OFFC). */
u32 fman_port_oh_discards(struct fman_port *port)
{
	return port->bmi_regs ? ioread32be(&port->bmi_regs->oh.fmbm_offc) : 0;
}
/* F-339-PORT-END */
"""

QMAN_OLD = "int qman_is_probed(void)\n"
QMAN_NEW = r"""/*
 * F-339: the ICID in the descriptors of frames that a software portal enqueues
 * (QCSPi_ICID_CFG). The SEC keeps two frames of one SA in order only if theirs
 * are the same.
 */
int qman_portal_icid(u16 channel)
{
	int idx = channel - QM_CHANNEL_SWPORTAL0;

	if (idx < 0 || idx >= 50 || (qman_ip_rev & 0xFF00) < QMAN_REV30)
		return -EINVAL;
	return (qm_ccsr_in(REG_REV3_QCSP_LIO_CFG(idx)) >> 16) & 0x3ff;
}
EXPORT_SYMBOL_GPL(qman_portal_icid);

int qman_is_probed(void)
"""

LOOKUP_OLD = "\tport = fman_port_lookup_rx(fman, port_id);\n"
LOOKUP_NEW = ("\tport = port_id < 0x08 ? fman_port_lookup_oh(fman, port_id) :\t/* F-339 */\n"
              "\t\t\t\tfman_port_lookup_rx(fman, port_id);\n")

# (anchor, replacement, expected count)
EDITS = {
    FMAN + "fman_pcd_kg.c": [("/* F-323-KG-END */\n", KG_CODE, 1)],
    FMAN + "fman_pcd_internal.h": [(
        "\n#endif /* __FMAN_PCD_INTERNAL_H */\n",
        "/* F-339: the two schemes of an O/H port with a flow table. */\n"
        "int fman_pcd_kg_oh_arm(struct fman_pcd *pcd, u8 hw_port_id, u32 ekfc,\n"
        "\t\t       u32 miss_fqid, u8 *miss_sid);\n"
        "int fman_pcd_kg_oh_disarm(struct fman_pcd *pcd, u8 hw_port_id);\n"
        "\n#endif /* __FMAN_PCD_INTERNAL_H */\n", 1)],
    "include/linux/fsl/fman_pcd.h": [(
        "int fman_pcd_fe_disengage(struct fman *fm, u8 hw_port_id);\t/* F-289 */\n",
        "int fman_pcd_fe_disengage(struct fman *fm, u8 hw_port_id);\t/* F-289 */\n"
        "/* F-339: flow table on an O/H port; start() does it all for an unused one. */\n"
        "int fman_pcd_fe_oh_start(struct fman *fm, u8 hw_port_id, u32 miss_fqid, u32 *channel);\n"
        "int fman_pcd_fe_oh_attach(struct fman *fm, u8 hw_port_id, u32 miss_fqid);\n"
        "int fman_pcd_fe_oh_detach(struct fman *fm, u8 hw_port_id);\n"
        "u32 fman_pcd_fe_oh_discards(struct fman *fm, u8 hw_port_id);\n"
        "int fman_pcd_port_icid(struct fman *fm, u8 hw_port_id);\n", 1)],
    FMAN + "fman_port.c": [(PORT_OLD, PORT_NEW, 1), (ADV_OLD, ADV_NEW, 1)],
    FMAN + "fman_port.h": [(
        "int fman_port_oh_enable(struct fman_port *port, bool enable);\n",
        "int fman_port_oh_enable(struct fman_port *port, bool enable);\n"
        "/* F-339 */\n"
        "struct fman_port *fman_port_oh_prepare(struct fman *fm, u8 port_id, u32 fqid);\n"
        "int fman_port_oh_adv_offload(struct fman_port *port, void __iomem *page);\n"
        "u32 fman_port_oh_discards(struct fman_port *port);\n", 1)],
    "drivers/soc/fsl/qbman/qman_ccsr.c": [(QMAN_OLD, QMAN_NEW, 1)],
    "include/soc/fsl/qman.h": [(
        "u16 qman_affine_channel(int cpu);\n",
        "u16 qman_affine_channel(int cpu);\n\n"
        "/* F-339: ICID of frames enqueued on a portal, given its channel. */\n"
        "int qman_portal_icid(u16 channel);\n", 1)],
    FMAN + "fman_pcd.c": [
        # fman_pcd_fe_port_set() and fman_pcd_fe_port_del()
        (LOOKUP_OLD, LOOKUP_NEW, 2),
        ("\tbool owner_listed = false;\n\n\tif (port_id < 0x08 || port_id >= 0x28)\n",
         "\tbool owner_listed = false;\n\n\tif (port_id < 0x02 || port_id >= 0x28)\t/* F-339 */\n", 1),
        ("\tstruct fman_pcd_fe_port *fp;\n\n\tif (port_id < 0x08 || port_id >= 0x28)\n",
         "\tstruct fman_pcd_fe_port *fp;\n\n\tif (port_id < 0x02 || port_id >= 0x28)\t/* F-339 */\n", 1),
        ("\tint err;\n\n\terr = fman_pcd_fe_disarm_preflight_locked(pcd, port_id);\n",
         "\tint err;\n\n\tif (port_id < 0x08)\t/* F-339: fman_pcd_fe_oh_detach() */\n\t\treturn -EINVAL;\n"
         "\terr = fman_pcd_fe_disarm_preflight_locked(pcd, port_id);\n", 1),
        ("\t/* F-193(prod-flow-add-target-fqid): resolve the own-port fallback FQID\n",
         "\t/* F-339: an O/H port has no receive queue to fall back to. */\n"
         "\tif (hw_port_id < 0x08 && !action->drop_action &&\n"
         "\t    !action->rx_fqid && !action->tx_fqid) {\n"
         "\t\tmutex_unlock(&pcd->fe_lock);\n"
         "\t\treturn -EINVAL;\n"
         "\t}\n\n"
         "\t/* F-193(prod-flow-add-target-fqid): resolve the own-port fallback FQID\n", 1),
        ("EXPORT_SYMBOL_GPL(fman_pcd_fe_class_stats);\n/* F-323-PCD-END */\n", PCD_CODE, 1),
    ],
}


def main():
    out = {}
    for path, edits in EDITS.items():
        try:
            with open(path) as f:
                s = f.read()
        except FileNotFoundError:
            print(f"### {MARK}: FATAL: {path} not found")
            return 1
        if MARK in s:
            if any(s.count(new) != n for _old, new, n in edits):
                print(f"### {MARK}: FATAL: {path} is only partly changed")
                return 1
            print(f"### {MARK}: {path} already applied")
            continue
        for old, new, n in edits:
            if s.count(old) != n:
                print(f"### {MARK}: FATAL: {path}: {old.strip().splitlines()[0]!r} found {s.count(old)} times, expected {n}")
                return 1
            s = s.replace(old, new)
        out[path] = s
    for path, s in out.items():
        with open(path, "w") as f:
            f.write(s)
        print(f"### {MARK}: patched {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
