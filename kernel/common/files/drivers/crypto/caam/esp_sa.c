// SPDX-License-Identifier: GPL-2.0
/*
 * ESP tunnel SAs run by the SEC's IPsec protocol engine, see soc/fsl/caam_esp.h.
 * RM: LS1046A SEC Reference Manual, Rev. 0.
 */

#include "compat.h"
#include "regs.h"
#include "intern.h"
#include "desc.h"
#include "desc_constr.h"
#include "jr.h"
#include "pdb.h"
#include <linux/dma-mapping.h>
#include <linux/ip.h>
#include <net/ip.h>
#include <soc/fsl/caam_esp.h>

#define ESP_PCLID_TUNNEL	(0x11 << OP_PCLID_SHIFT)	/* PROTID 11h */
#define ESP_OIHI_FROM_PDB	0x0c				/* RM table 9-17 */
#define ESP_CSTA_IDLE		BIT(1)
#define ESP_SALT_LEN		4
#define ESP_TAILDROP		(512 * 1024)	/* bytes waiting for one SA */

/* RM table 6-2 */
#define PREHDR_OFFSET_SHIFT	26	/* in 64-byte units */
#define PREHDR_ABS		BIT(25)	/* with ADDBUF: exactly one output buffer */
#define PREHDR_ADDBUF		BIT(24)
#define PREHDR_BPID_SHIFT	16

struct esp_hwdesc {
	u32 prehdr[2];
	u32 desc[MAX_SDLEN];
} __aligned(64);

struct caam_esp_sa {
	struct qman_fq fq;
	struct device *jrdev;
	struct esp_hwdesc *hw;		/* coherent; holds the key */
	dma_addr_t hw_dma;
	bool encap;
};

/* esp_build_begin: tests/ipsec_substrate.py compiles the code up to esp_build_end */

/*
 * The SA's jobs share this descriptor one after another (SERIAL). Without
 * SAVECTX, which would carry one packet's GCM state into the next, and with a
 * store of the PDB by every job: that store is what makes the SEC order the next
 * fetch of the sequence number and replay window behind this one (RM 7.3.1).
 */
static void esp_build_tail(u32 *desc, const struct caam_esp_params *p, u32 optype, size_t pdb_len)
{
	unsigned int key_len = p->key_len - ESP_SALT_LEN;
	u32 *skip;

	skip = append_jump(desc, JUMP_JSL | JUMP_TEST_ALL | JUMP_COND_SHRD);
	append_key_as_imm(desc, p->key, key_len, key_len, CLASS_1 | KEY_DEST_CLASS_REG);
	set_jump_tgt_here(desc, skip);
	append_operation(desc, optype | ESP_PCLID_TUNNEL | OP_PCL_IPSEC_AES_GCM16);
	append_jump(desc, JUMP_COND_CALM | (1 << JUMP_OFFSET_SHIFT));
	append_store(desc, 0, pdb_len / CAAM_CMD_SZ,
		     LDST_CLASS_DECO | (1 << LDST_OFFSET_SHIFT) | LDST_SRCDST_WORD_DESCBUF_SHARED);
	append_jump(desc, JUMP_COND_CALM | (1 << JUMP_OFFSET_SHIFT));
}

/*
 * @iv: where this SA's IVs start. The SEC counts them up in the PDB; its own
 * random ones are 64 bits and would repeat under one key after about 2^32 packets.
 */
static void esp_build_encap(u32 *desc, const struct caam_esp_params *p, u64 iv)
{
	const size_t pdb_len = sizeof(struct ipsec_encap_pdb) + sizeof(struct iphdr);
	struct ipsec_encap_pdb *pdb = (void *)(desc + 1);
	struct iphdr *ip = (void *)pdb->ip_hdr;

	init_sh_desc_pdb(desc, HDR_SHARE_SERIAL, pdb_len);
	memset(pdb, 0, pdb_len);
	pdb->options = cpu_to_caam32((p->copy_df ? PDBHMO_ESP_DFBIT : 0) |
				     IPPROTO_IPIP << PDBNH_ESP_ENCAP_SHIFT | ESP_OIHI_FROM_PDB);
	pdb->seq_num = cpu_to_caam32(p->last_seq + 1);
	memcpy(pdb->gcm.salt, p->key + p->key_len - ESP_SALT_LEN, ESP_SALT_LEN);
	pdb->gcm.iv = cpu_to_caam64(iv);
	pdb->spi = cpu_to_caam32(be32_to_cpu(p->spi));
	pdb->ip_hdr_len = cpu_to_caam32(sizeof(*ip));
	/* The SEC adds length, ID and TOS and updates the checksum from this one. */
	ip->version = 4;
	ip->ihl = sizeof(*ip) / 4;
	ip->ttl = IPDEFTTL;
	ip->protocol = IPPROTO_ESP;
	ip->tot_len = htons(sizeof(*ip));
	ip->saddr = p->saddr;
	ip->daddr = p->daddr;
	ip->check = ip_fast_csum(ip, ip->ihl);
	esp_build_tail(desc, p, OP_TYPE_ENCAP_PROTOCOL, pdb_len);
}

static void esp_build_decap(u32 *desc, const struct caam_esp_params *p)
{
	struct ipsec_decap_pdb *pdb = (void *)(desc + 1);
	u32 options = sizeof(struct iphdr) << PDBHDRLEN_ESP_DECAP_SHIFT;

	switch (p->replay_window) {
	case 32:
		options |= PDBOPTS_ESP_ARS32;
		break;
	case 64:
		options |= PDBOPTS_ESP_ARS64;
		break;
	case 128:
		options |= PDBOPTS_ESP_ARS128;
		break;
	}
	init_sh_desc_pdb(desc, HDR_SHARE_SERIAL, sizeof(*pdb));
	memset(pdb, 0, sizeof(*pdb));
	pdb->options = cpu_to_caam32(options);
	memcpy(pdb->gcm.salt, p->key + p->key_len - ESP_SALT_LEN, ESP_SALT_LEN);
	esp_build_tail(desc, p, OP_TYPE_DECAP_PROTOCOL, sizeof(*pdb));
}

static int esp_check(const struct caam_esp_params *p)
{
	if (p->key_len != 20 && p->key_len != 28 && p->key_len != 36)
		return -EOPNOTSUPP;
	if (!p->out_fqid || p->buf_size <= CAAM_ESP_HEADROOM || p->buf_size & 1)
		return -EINVAL;
	/* The SEC never sends the all-ones number (RM table 9-2). */
	if (p->encap)
		return p->last_seq >= U32_MAX - 1 ? -EOVERFLOW : 0;
	/* Taking over a running inbound SA would need its replay bitmap. */
	if (p->last_seq)
		return -EOPNOTSUPP;
	switch (p->replay_window) {
	case 0: case 32: case 64: case 128:
		return 0;
	}
	return -EOPNOTSUPP;
}

/* esp_build_end */

static void esp_free(struct caam_esp_sa *sa)
{
	if (sa->hw) {
		memzero_explicit(sa->hw, sizeof(*sa->hw));
		dma_free_coherent(sa->jrdev->parent, sizeof(*sa->hw), sa->hw, sa->hw_dma);
	}
	caam_jr_free(sa->jrdev);
	kfree(sa);
}

struct caam_esp_sa *caam_esp_sa_create(const struct caam_esp_params *p)
{
	struct caam_drv_private *ctrlpriv;
	struct qm_mcc_initfq opts = {};
	struct caam_esp_sa *sa;
	int ret;

	ret = esp_check(p);
	if (ret)
		return ERR_PTR(ret);
	sa = kzalloc(sizeof(*sa), GFP_KERNEL);
	if (!sa)
		return ERR_PTR(-ENOMEM);
	/* The job ring is not used. It leads to the controller and pins it. */
	sa->jrdev = caam_jr_alloc();
	if (IS_ERR(sa->jrdev)) {
		ret = PTR_ERR(sa->jrdev);
		kfree(sa);
		return ERR_PTR(ret);
	}
	ctrlpriv = dev_get_drvdata(sa->jrdev->parent);
	if (!ctrlpriv->qi_present || caam_dpaa2 || ctrlpriv->no_page0) {
		ret = -ENODEV;
		goto err;
	}
	sa->encap = p->encap;
	sa->hw = dma_alloc_coherent(sa->jrdev->parent, sizeof(*sa->hw), &sa->hw_dma, GFP_KERNEL);
	if (!sa->hw) {
		ret = -ENOMEM;
		goto err;
	}
	if (p->encap)
		esp_build_encap(sa->hw->desc, p, get_random_u64());
	else
		esp_build_decap(sa->hw->desc, p);
	sa->hw->prehdr[0] = cpu_to_caam32(desc_len(sa->hw->desc));
	sa->hw->prehdr[1] = cpu_to_caam32((CAAM_ESP_HEADROOM / 64) << PREHDR_OFFSET_SHIFT |
					  PREHDR_ABS | PREHDR_ADDBUF |
					  p->bpid << PREHDR_BPID_SHIFT | p->buf_size);
	dma_wmb();	/* the descriptor before the queue that points at it */

	sa->fq.cb.ern = p->ern;
	ret = qman_create_fq(0, QMAN_FQ_FLAG_DYNAMIC_FQID | QMAN_FQ_FLAG_TO_DCPORTAL |
			     (p->ern ? 0 : QMAN_FQ_FLAG_NO_ENQUEUE), &sa->fq);
	if (ret)
		goto err;
	opts.we_mask = cpu_to_be16(QM_INITFQ_WE_FQCTRL | QM_INITFQ_WE_DESTWQ | QM_INITFQ_WE_TDTHRESH |
				   QM_INITFQ_WE_CONTEXTA | QM_INITFQ_WE_CONTEXTB);
	opts.fqd.fq_ctrl = cpu_to_be16(QM_FQCTRL_CPCSTASH | QM_FQCTRL_TDE);
	qm_fqd_set_destwq(&opts.fqd, qm_channel_caam, 2);
	qm_fqd_set_taildrop(&opts.fqd, ESP_TAILDROP, 1);
	qm_fqd_context_a_set64(&opts.fqd, sa->hw_dma);
	opts.fqd.context_b = cpu_to_be32(p->out_fqid);
	ret = qman_init_fq(&sa->fq, QMAN_INITFQ_FLAG_SCHED, &opts);
	if (ret) {
		qman_destroy_fq(&sa->fq);
		goto err;
	}
	return sa;

err:
	esp_free(sa);
	return ERR_PTR(ret);
}
EXPORT_SYMBOL_GPL(caam_esp_sa_create);

struct qman_fq *caam_esp_sa_fq(struct caam_esp_sa *sa)
{
	return &sa->fq;
}
EXPORT_SYMBOL_GPL(caam_esp_sa_fq);

u32 caam_esp_sa_seq(const struct caam_esp_sa *sa)
{
	const void *pdb = sa->hw->desc + 1;

	if (sa->encap)
		return caam32_to_cpu(READ_ONCE(((const struct ipsec_encap_pdb *)pdb)->seq_num)) - 1;
	return caam32_to_cpu(READ_ONCE(((const struct ipsec_decap_pdb *)pdb)->seq_num));
}
EXPORT_SYMBOL_GPL(caam_esp_sa_seq);

static int esp_stop_fq(struct qman_fq *fq)
{
	struct qm_mcr_queryfq_np np;
	int ret, i;

	/* The SEC empties the queue. A retired queue would keep what is left. */
	for (i = 0; ; i++) {
		ret = qman_query_fq_np(fq, &np);
		if (ret)
			return ret;
		if (!(be32_to_cpu(np.frm_cnt) & qm_mcr_frm_cnt_mask))
			break;
		if (i == 1000)
			return -ETIMEDOUT;
		usleep_range(1000, 2000);
	}
	ret = qman_retire_fq(fq, NULL);
	if (ret < 0)
		return ret;
	for (i = 0; READ_ONCE(fq->state) != qman_fq_state_retired; i++) {
		if (i == 1000)
			return -ETIMEDOUT;
		usleep_range(1000, 2000);
	}
	if (fq->flags & QMAN_FQ_STATE_NE)
		return -ENOTEMPTY;
	return qman_oos_fq(fq);
}

/*
 * An empty, stopped queue does not mean that the SEC has finished the jobs it
 * took from it. An idle SEC does. With other SAs busy it may never be idle; then
 * accept new IPsec jobs being taken 30 s later with the DECO watchdog on, as no
 * older job can still be running.
 */
static int esp_wait_sec_done(struct device *ctrldev)
{
	struct caam_drv_private *ctrlpriv = dev_get_drvdata(ctrldev);
	struct caam_perfmon __iomem *pm = &ctrlpriv->ctrl->perfmon;
	unsigned long start = jiffies;
	u64 jobs = 0;

	while (!(rd_reg32(&pm->status) & ESP_CSTA_IDLE)) {
		u64 now = rd_reg64(&pm->ob_enc_req) + rd_reg64(&pm->ib_dec_req);

		if (time_before(jiffies, start + 30 * HZ))
			jobs = now;
		else if (now != jobs && rd_reg32(&ctrlpriv->ctrl->mcr) & MCFGR_WDENABLE)
			return 0;
		else if (time_after(jiffies, start + 33 * HZ))
			return -ETIMEDOUT;
		usleep_range(500, 1000);
	}
	return 0;
}

int caam_esp_sa_destroy(struct caam_esp_sa *sa)
{
	int ret;

	ret = esp_stop_fq(&sa->fq);
	if (!ret)
		ret = esp_wait_sec_done(sa->jrdev->parent);
	if (ret) {
		dev_err(sa->jrdev, "ESP SA on FQ 0x%x did not stop (%d), keeping its memory\n",
			qman_fq_fqid(&sa->fq), ret);
		return ret;
	}
	qman_destroy_fq(&sa->fq);
	esp_free(sa);
	return 0;
}
EXPORT_SYMBOL_GPL(caam_esp_sa_destroy);
