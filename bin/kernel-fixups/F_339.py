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
detach. Nothing calls these functions unless IPsec steering is enabled.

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
        "/* F-339: flow table on an initialised, disabled O/H port. */\n"
        "int fman_pcd_fe_oh_attach(struct fman *fm, u8 hw_port_id, u32 miss_fqid);\n"
        "int fman_pcd_fe_oh_detach(struct fman *fm, u8 hw_port_id);\n", 1)],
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
