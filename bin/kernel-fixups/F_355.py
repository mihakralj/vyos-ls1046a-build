"""F-355: routed multicast replication roots and member chains (W3-5).

Adds FMAN_PCD_FE_OWNER_MC ehash roots to fman_pcd.c: a root record in the
ingress port's routed table runs 04 11 12 21|29 02 and its REPLICATE_PKT
(0x02) parameter points at a chain of up to eight keyless member records
(41 INSERT_L2_HDR, 01 ENQUEUE_PKT) from the same table's DDR record pool.
No MURAM is written. A membership change builds a new chain, swaps the
root's 8-byte-aligned pointer with one 64-bit store and runs INV0 SYNC; on
a SYNC timeout the old chain is quarantined with the table poisoned and
freed by the next successful barrier. Every path that frees a flow record
frees its chain. Encoders: include/linux/fsl/fman_pcd_mc.h.
Spec: specs/w3-5-multicast-replicate-spec.md.
"""

import sys
from pathlib import Path

MARK = "F-355"
PCD = Path("drivers/net/ethernet/freescale/fman/fman_pcd.c")

HELPERS = """
/* F-355 (W3-5): a multicast root's member chain, one rec_pool block each.
 * Owned by its root flow; freed only after the SYNC that retires it. */
struct fman_pcd_mc_chain {
\tstruct dma_pool *pool;
\tstruct list_head qnode;\t/* t->quarantined_mc after a failed SYNC */
\tunsigned int n;
\tu8 *rec[FMAN_PCD_MC_MAX_MEMBERS];
\tdma_addr_t dma[FMAN_PCD_MC_MAX_MEMBERS];
};

static void fman_pcd_mc_chain_release(struct fman_pcd_mc_chain *c)
{
\tunsigned int i;

\tif (!c)
\t\treturn;
\tfor (i = 0; i < c->n; i++)
\t\tdma_pool_free(c->pool, c->rec[i], c->dma[i]);
\tkfree(c);
}

/* After a completed SYNC: no lookup can still walk a quarantined chain. */
static void fman_pcd_mc_quarantine_free(struct fman_pcd_ehash_table *t)
{
\tstruct fman_pcd_mc_chain *c, *tmp;

\tlist_for_each_entry_safe(c, tmp, &t->quarantined_mc, qnode) {
\t\tlist_del(&c->qnode);
\t\tfman_pcd_mc_chain_release(c);
\t}
}
"""

API = """
/* F-355 (W3-5): members are encoded last to first so every record links an
 * already encoded successor; the caller publishes after dma_wmb(). */
static int fman_pcd_mc_chain_build(struct fman_pcd_ehash_table *t, u32 enq_off,
\t\t\t\t   const struct fman_pcd_mc_member *m,
\t\t\t\t   unsigned int n,
\t\t\t\t   struct fman_pcd_mc_chain **out)
{
\tstruct fman_pcd_mc_chain *c;
\tunsigned int i;
\tint err = fman_pcd_mc_members_check(m, n);

\tif (err)
\t\treturn err;
\tc = kzalloc(sizeof(*c), GFP_KERNEL);
\tif (!c)
\t\treturn -ENOMEM;
\tc->pool = t->rec_pool;
\tINIT_LIST_HEAD(&c->qnode);
\tfor (i = 0; i < n; i++) {
\t\tc->rec[i] = dma_pool_zalloc(t->rec_pool, GFP_KERNEL, &c->dma[i]);
\t\tif (!c->rec[i]) {
\t\t\tfman_pcd_mc_chain_release(c);
\t\t\treturn -ENOMEM;
\t\t}
\t\tc->n++;
\t\tif (!fman_pcd_mc_addr_ok((u64)c->dma[i])) {
\t\t\tfman_pcd_mc_chain_release(c);
\t\t\treturn -ERANGE;
\t\t}
\t}
\tfor (i = n; i-- > 0;) {
\t\tu8 *ctx = c->rec[i] + FMAN_EHASH_FLOW_REC_SIZE;
\t\tu64 next = i + 1 < n ? (u64)c->dma[i + 1] : 0;

\t\t*(__be32 *)(ctx + FMAN_FE_CTX_MUX_OFF) = cpu_to_be32(enq_off);
\t\t*(__be32 *)(ctx + FMAN_FE_CTX_ENQ_OFF) =
\t\t\tcpu_to_be32(m[i].tx_fqid & 0x00ffffff);
\t\terr = fman_pcd_mc_encode_member(c->rec[i], &m[i], next,
\t\t\t\t\t\t(u64)c->dma[i] +
\t\t\t\t\t\tFMAN_EHASH_FLOW_REC_SIZE);
\t\tif (err) {
\t\t\tfman_pcd_mc_chain_release(c);
\t\t\treturn err;
\t\t}
\t}
\t*out = c;
\treturn 0;
}

/* F-355: the routed table of an armed port, refusing what row 0 cannot
 * reach (F-323: a G4 class owns the UDP HXS). Caller holds fe_lock. */
static int fman_pcd_mc_table_locked(struct fman_pcd *pcd, u8 hw_port_id,
\t\t\t\t    const u8 *key,
\t\t\t\t    struct fman_pcd_ehash_table **tp)
{
\tstruct fman_pcd_fe_port *fp;
\tstruct fman_pcd_ehash_table *t;
\tu8 hxs;
\tint c, err;

\terr = fman_pcd_fe_flow_ready_locked(pcd, hw_port_id);
\tif (err)
\t\treturn err;
\thxs = fman_pcd_fe_hxs_for_l4_proto(key[41]);
\tfp = fman_pcd_fe_port_find(pcd, hw_port_id);
\tfor (c = 0; hxs && fp && c < FMAN_PCD_FE_MAX_CLASSES; c++)
\t\tif (fp->classes[c].active && fp->classes[c].hxs_slot == hxs)
\t\t\treturn -EBUSY;
\tt = fman_pcd_ehash_table_for_port(pcd, hw_port_id);
\tif (!t)
\t\treturn -ENODEV;
\tif (t->key_size != FMAN_PCD_FE_ROUTED_KEY_SIZE)
\t\treturn -EINVAL;
\tif (t->draining)
\t\treturn -ESHUTDOWN;
\tif (fman_fpm_inv0_faulted(fman_pcd_get_fman(pcd)))
\t\treturn -ESHUTDOWN;
\terr = fman_pcd_ehash_recover(t);
\tif (err)
\t\treturn err;
\t*tp = t;
\treturn 0;
}

static int fman_pcd_mc_args_ok(struct fman *fm, const u8 *key, u8 key_size,
\t\t\t       const struct fman_pcd_mc_member *m,
\t\t\t       unsigned int n, u64 owner_token)
{
\tif (!fm || !key || key_size != FMAN_PCD_FE_ROUTED_KEY_SIZE ||
\t    !owner_token || key[41] != 17)	/* UDP */
\t\treturn -EINVAL;
\treturn fman_pcd_mc_members_check(m, n);
}

int fman_pcd_fe_mc_root_add(struct fman *fm, u8 hw_port_id, const u8 *key,
\t\t\t    u8 key_size, const struct fman_pcd_mc_member *m,
\t\t\t    unsigned int n, u64 owner_token)
{
\tstruct fman_pcd_ehash_cu *old_cu = NULL;
\tstruct fman_pcd_mc_chain *c = NULL;
\tstruct fman_pcd_ehash_flow *flow;
\tstruct fman_pcd_ehash_table *t;
\tstruct fman_pcd_fe_obj *enq_obj;
\tstruct fman_pcd *pcd;
\tunsigned int miss_fqid;
\tdma_addr_t rdma;
\tu32 extc;
\tu16 index;
\tu8 *r, *ctx;
\tint err;

\terr = fman_pcd_mc_args_ok(fm, key, key_size, m, n, owner_token);
\tif (err)
\t\treturn err;
\tpcd = fman_get_pcd(fm);
\tif (!pcd)
\t\treturn -ENXIO;

\tmutex_lock(&pcd->fe_lock);
\terr = fman_pcd_mc_table_locked(pcd, hw_port_id, key, &t);
\tif (err)
\t\tgoto out;
\terr = fman_pcd_ehash_token_add_check(t, key, key_size,
\t\t\t\t\t     FMAN_PCD_FE_OWNER_MC, owner_token);
\tif (err)
\t\tgoto out;
\tenq_obj = list_first_entry_or_null(&pcd->fe_enq,
\t\t\t\t\t   struct fman_pcd_fe_obj, node);
\tmiss_fqid = fman_pcd_resolve_miss_fqid(pcd, hw_port_id);
\tif (!enq_obj || !pcd->fe_stats_off || !miss_fqid) {
\t\terr = -ENOENT;
\t\tgoto out;
\t}
\t/* F-219: at most one live record per key (our own older root). */
\terr = fman_pcd_ehash_del_key(t, key, key_size);
\tif (err && err != -ENOENT)
\t\tgoto out;
\terr = fman_pcd_mc_chain_build(t, (u32)enq_obj->muram_off, m, n, &c);
\tif (err)
\t\tgoto out;

\tflow = kzalloc(sizeof(*flow), GFP_KERNEL);
\tr = flow ? dma_pool_zalloc(t->rec_pool, GFP_KERNEL, &rdma) : NULL;
\tif (!r) {
\t\tkfree(flow);
\t\tfman_pcd_mc_chain_release(c);
\t\terr = -ENOMEM;
\t\tgoto out;
\t}
\tctx = r + FMAN_EHASH_FLOW_REC_SIZE;
\t*(__be32 *)(ctx + FMAN_FE_CTX_MUX_OFF) = cpu_to_be32((u32)enq_obj->muram_off);
\t*(__be32 *)(ctx + FMAN_FE_CTX_ENQ_OFF) = cpu_to_be32(miss_fqid & 0x00ffffff);
\terr = fman_pcd_mc_encode_root(r, key, m[0].eth_type,
\t\t\t\t      (u32)pcd->fe_stats_off, (u64)c->dma[0],
\t\t\t\t      (u64)rdma + FMAN_EHASH_FLOW_REC_SIZE);
\tif (err) {
\t\tdma_pool_free(t->rec_pool, r, rdma);
\t\tkfree(flow);
\t\tfman_pcd_mc_chain_release(c);
\t\tgoto out;
\t}
\tindex = fman_pcd_ehash_bucket_index(key, key_size, t->hash_shift,
\t\t\t\t\t    t->hash_mask);
\tflow->owner = FMAN_PCD_FE_OWNER_MC;
\tflow->owner_token = owner_token;
\tflow->record = r;
\tflow->record_dma = rdma;
\tflow->ctx = ctx;
\tflow->ctx_dma = rdma + FMAN_EHASH_FLOW_REC_SIZE;
\tflow->bucket_h = (u64 *)((u8 *)t->table_base +
\t\t\t\t (size_t)index * FMAN_EHASH_BUCKET_SIZE);
\tflow->index = index;
\tflow->key_size = key_size;
\tflow->mc = c;

\t/* The publish's barrier orders the chain and root before the head. */
\tdma_wmb();
\tspin_lock(&pcd->fe_stats_lock);
\thlist_add_head(&flow->bnode, &t->bidx[index]);
\tspin_unlock(&pcd->fe_stats_lock);
\terr = fman_pcd_ehash_bucket_publish(t, index, NULL, &old_cu);
\tif (err) {
\t\tspin_lock(&pcd->fe_stats_lock);
\t\thlist_del(&flow->bnode);
\t\tspin_unlock(&pcd->fe_stats_lock);
\t\tdma_pool_free(t->rec_pool, r, rdma);
\t\tkfree(flow);
\t\tfman_pcd_mc_chain_release(c);
\t\tgoto out;
\t}
\tlist_add(&flow->node, &t->flows);
\tif (fman_pcd_ehash_sync(t, &extc)) {
\t\tehash_insert_sync_timeouts++;
\t\tif (old_cu)
\t\t\tlist_add_tail(&old_cu->quarantine_node,
\t\t\t\t      &t->quarantined_cu);
\t\tt->poisoned = true;
\t\tpr_warn_ratelimited("fman_pcd: F-355 mc root insert SYNC failed (fmfp_extc=0x%08x): bucket %u generation quarantined\\n",
\t\t\t\t    extc, index);
\t} else if (old_cu) {
\t\tfman_pcd_ehash_cu_free(t, old_cu);
\t}
out:
\tmutex_unlock(&pcd->fe_lock);
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_mc_root_add);

int fman_pcd_fe_mc_root_update(struct fman *fm, u8 hw_port_id,
\t\t\t       const u8 *key, u8 key_size,
\t\t\t       const struct fman_pcd_mc_member *m,
\t\t\t       unsigned int n, u64 owner_token)
{
\tstruct fman_pcd_mc_chain *c = NULL, *old;
\tstruct fman_pcd_ehash_flow *f;
\tstruct fman_pcd_ehash_table *t;
\tstruct fman_pcd_fe_obj *enq_obj;
\tstruct fman_pcd *pcd;
\tu8 l3;
\tu32 extc;
\tint err;

\terr = fman_pcd_mc_args_ok(fm, key, key_size, m, n, owner_token);
\tif (err)
\t\treturn err;
\tpcd = fman_get_pcd(fm);
\tif (!pcd)
\t\treturn -ENXIO;

\tmutex_lock(&pcd->fe_lock);
\terr = fman_pcd_mc_table_locked(pcd, hw_port_id, key, &t);
\tif (err)
\t\tgoto out;
\tf = fman_pcd_ehash_lookup(t, key, key_size);
\tif (!f) {
\t\terr = -ENOENT;
\t\tgoto out;
\t}
\tl3 = m[0].eth_type == 0x0800 ? FMAN_PCD_MC_OPC_UPDATE_TTL :
\t\t\t\t       FMAN_PCD_MC_OPC_UPDATE_HOPLIMIT;
\tif (f->owner != FMAN_PCD_FE_OWNER_MC || f->owner_token != owner_token ||
\t    !f->mc || ((u8 *)f->record)[FMAN_PCD_MC_ROOT_OPC_OFF + 3] != l3) {
\t\terr = -ESTALE;
\t\tgoto out;
\t}
\tenq_obj = list_first_entry_or_null(&pcd->fe_enq,
\t\t\t\t\t   struct fman_pcd_fe_obj, node);
\tif (!enq_obj) {
\t\terr = -ENOENT;
\t\tgoto out;
\t}
\terr = fman_pcd_mc_chain_build(t, (u32)enq_obj->muram_off, m, n, &c);
\tif (err)
\t\tgoto out;
\t/* One aligned 64-bit store: a lookup sees the old or the new chain. */
\tdma_wmb();
\tWRITE_ONCE(*(__be64 *)((u8 *)f->record + FMAN_PCD_MC_ROOT_REPL_OFF),
\t\t   cpu_to_be64((u64)c->dma[0]));
\told = f->mc;
\tf->mc = c;
\terr = fman_pcd_ehash_sync(t, &extc);
\tif (err) {
\t\tlist_add_tail(&old->qnode, &t->quarantined_mc);
\t\tt->poisoned = true;
\t\tpr_warn_ratelimited("fman_pcd: F-355 mc chain swap SYNC failed (%d, fmfp_extc=0x%08x): old chain quarantined\\n",
\t\t\t\t    err, extc);
\t} else {
\t\tfman_pcd_mc_chain_release(old);
\t}
out:
\tmutex_unlock(&pcd->fe_lock);
\treturn err;
}
EXPORT_SYMBOL_GPL(fman_pcd_fe_mc_root_update);

"""

F286_OWNER_ANCHOR = "\tu64 owner_token;\t\t/* F-286: software owner identity */\n"
F354_FLOW_TAIL = "\tbool dscp_pcp;\t\t\t/* F-354: record has INSERT_VLAN bit 30 */\n"
FREE_FLOW = "dma_pool_free(t->rec_pool, flow->record, flow->record_dma);"
FREE_X = "dma_pool_free(t->rec_pool, x->record, x->record_dma);"

# (old, new, label, expected anchor count)
EDITS = (
    ("#include <linux/fsl/fman_pcd.h>\n",
     ("#include <linux/fsl/fman_pcd.h>\n"
     "#include <linux/fsl/fman_pcd_mc.h>\t/* F-355 */\n"),
     "include the multicast record encoders", 1),
    ("\tstruct list_head quarantined_flows;\n\tbool poisoned;",
     ("\tstruct list_head quarantined_flows;\n"
     "\tstruct list_head quarantined_mc;\t/* F-355: chains awaiting a SYNC */\n"
     "\tbool poisoned;"),
     "quarantined_mc list", 1),
    ("\tINIT_LIST_HEAD(&t->quarantined_flows);\n",
     ("\tINIT_LIST_HEAD(&t->quarantined_flows);\n"
     "\tINIT_LIST_HEAD(&t->quarantined_mc);\t/* F-355 */\n"),
     "init quarantined_mc", 1),
    ("\tu64 owner_token;\t\t/* F-286: software owner identity */\n};\n",
     "\tu64 owner_token;\t\t/* F-286: software owner identity */\n"
     "\tstruct fman_pcd_mc_chain *mc;\t/* F-355: multicast root's chain */\n"
     "};\n" + HELPERS,
     "flow chain pointer and chain helpers", 1),
    ("\t\t" + FREE_FLOW + "\n",
     "\t\tfman_pcd_mc_chain_release(flow->mc);\t/* F-355 */\n\t\t" + FREE_FLOW + "\n",
     "free a flow's chain with its record", 3),
    ("\t" + FREE_X + "\n",
     "\tfman_pcd_mc_chain_release(x->mc);\t/* F-355 */\n\t" + FREE_X + "\n",
     "free a deleted root's chain", 1),
    ("\tt->poisoned = false;\n\tehash_poison_clears++;\t/* F-288 */\n\treturn 0;\n",
     ("\tfman_pcd_mc_quarantine_free(t);\t/* F-355 */\n"
     "\tt->poisoned = false;\n\tehash_poison_clears++;\t/* F-288 */\n\treturn 0;\n"),
     "recover frees quarantined chains", 1),
    (("\tif (t->poisoned)\n\t\tehash_poison_clears++;\t/* F-288 */\n"
     "\tt->poisoned = false;\n\tt->draining = false;\n"),
     ("\tfman_pcd_mc_quarantine_free(t);\t/* F-355 */\n"
     "\tif (t->poisoned)\n\t\tehash_poison_clears++;\t/* F-288 */\n"
     "\tt->poisoned = false;\n\tt->draining = false;\n"),
     "drain frees quarantined chains", 1),
    ("\nint fman_pcd_fe_flow_add(struct fman *fm, u8 hw_port_id,\n",
     "\n" + API.lstrip("\n") + "int fman_pcd_fe_flow_add(struct fman *fm, u8 hw_port_id,\n",
     "multicast root add/update API", 1),
)


def replace_counted(source: str, old: str, new: str, label: str, count: int) -> str:
    found = source.count(old)
    if found != count:
        raise ValueError(f"{label}: expected {count} anchor(s), found {found}")
    return source.replace(old, new)


def apply(root: Path) -> None:
    path = root / PCD
    text = path.read_text()
    if MARK in text:
        if "fman_pcd_fe_mc_root_update" not in text:
            raise ValueError(f"partial {MARK} application detected")
        print(f"### {MARK}: already applied")
        return
    for old, new, label, count in EDITS:
        if F354_FLOW_TAIL in text and old.startswith(F286_OWNER_ANCHOR + "};"):
            # F-354 runs first in CI and appends dscp_pcp after owner_token.
            old = old.replace(F286_OWNER_ANCHOR, F286_OWNER_ANCHOR + F354_FLOW_TAIL, 1)
            new = new.replace(F286_OWNER_ANCHOR, F286_OWNER_ANCHOR + F354_FLOW_TAIL, 1)
        text = replace_counted(text, old, new, f"{PCD.name}: {label}", count)
    path.write_text(text)
    print(f"### {MARK}: multicast replication roots and member chains applied")


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        print(f"### {MARK}: FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
