// SPDX-License-Identifier: GPL-2.0
/*
 * ASK2 - XFRM packet offload. XFRM is the only source of SAs. The SEC does the
 * crypto, the sequence numbers and the replay window; XFRM does the rest for
 * every packet (XFRM_DEV_OFFLOAD_FLAG_CPU). With ipsec_steer:
 *   - Outbound (W1-3): FMan sends outbound IPv4 TCP flows to the SA's SEC queue;
 *     SEC writes ESP into steer.pool and enqueues via O/H 0x05 to egress TX.
 *   - Inbound (W1-5): WAN G4 ESP class (HXS 12) sends matching ESP to the SA's
 *     SEC queue; SEC decrypts and inserts a private 4B 802.1Q SA provenance tag
 *     (1..4094), enqueues to O/H 0x05 where admitted flows match (5-tuple + tag),
 *     strip the tag, and transmit to LAN; misses go to sa->to_cp with unverified
 *     sec_path for full Linux XFRM_POLICY_FWD / local-input verification.
 */

#include <linux/delay.h>
#include <linux/dma-mapping.h>
#include <linux/etherdevice.h>
#include <linux/fsl/fman_pcd.h>
#include <linux/idr.h>
#include <linux/if_vlan.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <linux/unaligned.h>
#include <net/netfilter/nf_flow_table.h>
#include <net/route.h>
#include <net/xfrm.h>
#include <soc/fsl/bman.h>
#include <soc/fsl/caam_esp.h>
#include <soc/fsl/qman.h>
#include "include/ask_internal.h"

struct device *fman_get_dev(struct fman *fman);

/*
 * Fill in the SEC's parameters for @x, or refuse it. XFRM does not process the
 * packets of an offloaded SA, so anything the SEC would ignore is refused here.
 * The caller adds the output queue and buffer pool, and must send only IPv4
 * packets to an outbound SA: the key manager leaves the inner family open
 * (XFRM_STATE_AF_UNSPEC), while the SEC always writes "IPv4 inside".
 */
int ask_xfrm_params(const struct xfrm_state *x, struct caam_esp_params *p)
{
	const struct xfrm_replay_state_esn *esn = x->replay_esn;
	bool encap = x->xso.dir == XFRM_DEV_OFFLOAD_OUT;
	bool gcm;

	if (x->xso.type != XFRM_DEV_OFFLOAD_PACKET ||
	    (!encap && x->xso.dir != XFRM_DEV_OFFLOAD_IN) ||
	    x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return -EOPNOTSUPP;
	if (x->id.proto != IPPROTO_ESP || x->props.mode != XFRM_MODE_TUNNEL ||
	    x->props.family != AF_INET || x->inner_mode.family != AF_INET)
		return -EOPNOTSUPP;
	/* Only board-qualified suites: AES-CBC + HMAC-SHA-256-128 (W1-1) and
	 * AES-128-GCM-16 (W1-1g). Other AEAD/CTR/HMAC suites stay refused until
	 * they pass their own board gates.
	 */
	gcm = x->aead && !x->ealg && !x->aalg &&
	      !strcmp(x->aead->alg_name, "rfc4106(gcm(aes))") &&
	      x->aead->alg_key_len == 160 && x->aead->alg_icv_len == 128;
	if (!gcm && (x->aead || !x->ealg || !x->aalg ||
		     strcmp(x->ealg->alg_name, "cbc(aes)") ||
		     strcmp(x->aalg->alg_name, "hmac(sha256)") ||
		     x->aalg->alg_trunc_len != 128))
		return -EOPNOTSUPP;
	if (x->props.flags & ~(XFRM_STATE_NOPMTUDISC | XFRM_STATE_AF_UNSPEC) ||
	    x->props.extra_flags || x->encap || x->calg || x->coaddr || x->tfcpad || x->security)
		return -EOPNOTSUPP;
	if (x->mark.m || x->props.smark.m)
		return -EOPNOTSUPP;

	*p = (struct caam_esp_params) {
		.encap = encap,
		.spi = x->id.spi,
		.saddr = x->props.saddr.a4,
		.daddr = x->id.daddr.a4,
		.copy_df = !(x->props.flags & XFRM_STATE_NOPMTUDISC),
	};
	if (gcm) {
		p->cipher = x->aead->alg_name;
		p->key = (const u8 *)x->aead->alg_key;
		p->key_len = x->aead->alg_key_len / 8;
		p->icv_len = x->aead->alg_icv_len / 8;
	} else {
		p->cipher = x->ealg->alg_name;
		p->key = (const u8 *)x->ealg->alg_key;
		p->key_len = x->ealg->alg_key_len / 8;
		p->auth = x->aalg->alg_name;
		p->auth_key = (const u8 *)x->aalg->alg_key;
		p->auth_key_len = x->aalg->alg_key_len / 8;
		p->icv_len = x->aalg->alg_trunc_len / 8;
	}
	/* Windows above 32 use replay_esn without extended sequence numbers too. */
	if (encap) {
		p->last_seq = esn ? esn->oseq : x->replay.oseq;
	} else {
		p->last_seq = esn ? esn->seq : x->replay.seq;
		p->replay_window = esn ? esn->replay_window : x->props.replay_window;
	}
	return 0;
}

/* Off until the path has passed its board tests (plans/ASK2-IPSEC-OFFLOAD-PLAN.md). */
static bool ask_ipsec;
module_param_named(ipsec, ask_ipsec, bool, 0444);
MODULE_PARM_DESC(ipsec, "Offer IPsec packet offload on the FMan ports (test only)");

/*
 * strongSwan installs IKE bypass policies on every UP interface that offers ESP
 * offload, so a test must be able to keep the management port out.
 */
static unsigned long ask_ipsec_ports;
module_param_named(ipsec_ports, ask_ipsec_ports, ulong, 0444);
MODULE_PARM_DESC(ipsec_ports, "With ipsec: bitmask of FMan RX port IDs that offer it (0: all)");

static bool ask_xfrm_port_offered(unsigned long mask, u8 port)
{
	if (!mask)
		return true;
	return port < BITS_PER_LONG && (mask & (1UL << port));
}

struct ask_xfrm_sa {
	struct list_head list;
	struct list_head esp_list;	/* live WAN G4 ESP records, under ask_xfrm_esp_lock */
	struct work_struct work;
	struct caam_esp_sa *sec;
	struct xfrm_state __rcu *x;	/* cleared synchronously on state_delete */
	struct net_device *dev;		/* held while in_steered */
	u64 id;				/* names the SA in a flow's key, never reused */
	bool encap;
	bool in_steered;
	bool esp_record_live;
	bool to_cp_retained;		/* unwind failed: never kfree(sa) */
	u8 wan_port;
	u8 esp_class_idx;
	u16 vlan_tag;			/* 1..4094 private SA provenance tag */
	u64 esp_fe_token;
	u8 esp_key[ASK_FE_KEY_SIZE_G4_ESP];
	struct qman_fq from_sec;	/* O/H 0x05 input FQ: Context B = to_cp.fqid */
	struct qman_fq to_cp;		/* CPU exception FQ for O/H 0x05 misses */
};

static LIST_HEAD(ask_xfrm_sas);
static LIST_HEAD(ask_xfrm_esp_sas);	/* live/deleting WAN G4 ESP records */
static DEFINE_SPINLOCK(ask_xfrm_lock);
static DEFINE_MUTEX(ask_xfrm_esp_lock);	/* serializes WAN G4 ESP add/del/quiesce */
static DEFINE_IDA(ask_xfrm_tag_ida);

/*
 * Steering, outbound & inbound:
 *   Outbound: Rx port's flow record puts the peer's MACs on the packet and
 *     enqueues to the SA's SEC queue. SEC writes ESP into steer.pool and
 *     enqueues to steer.egress[port].fq -> O/H 0x05 -> egress TX FQ.
 *   Inbound (W1-5): WAN port's G4 ESP class (HXS 12) enqueues matching ESP to
 *     the SA's SEC queue. SEC decrypts, inserts private 802.1Q tag (sa->vlan_tag)
 *     into steer.pool, and enqueues to sa->from_sec -> O/H 0x05. Admitted flows
 *     hit (5-tuple + vlan_tag), strip the tag, and transmit to LAN; misses go
 *     via Context B to sa->to_cp (bounded by shared frame-mode to_cp_cgr).
 *
 * steer.pool, steer.errors, steer.to_cp_cgr, and steer.egress[] are never freed.
 */
#define STEER_OH_PORT		ASK_IPSEC_OH_PORT
#define STEER_BUF_SIZE		2048
#define STEER_BUFS		4096
#define STEER_TO_CP_CGR_FRAMES	128
#define STEER_CTX_A		0xa000000200000000ULL	/* DPAA RM table 5-20: OVFQ, A1V, A1 = 2 */
#define STEER_FD_ERR_MASK	0xf76ee3e8U		/* FMan RX/O/H errors + SEC SSRC[31:28] */

static bool ask_ipsec_steer;
module_param_named(ipsec_steer, ask_ipsec_steer, bool, 0444);
MODULE_PARM_DESC(ipsec_steer, "With ipsec: IPv4 IPsec flows bypass the CPUs (test only)");

static unsigned long ask_steer_errors;		/* frames from the SEC that reached a CPU */

static DEFINE_MUTEX(steer_lock);
static struct {
	struct bman_pool *pool;
	struct device *fman_dev;
	unsigned int bufs;
	struct qman_fq errors;		/* to a CPU */
	struct qman_cgr to_cp_cgr;	/* shared frame-mode taildrop for all sa->to_cp */
	bool to_cp_cgr_ready;
	u32 channel;			/* of the O/H port, 0: not running */
	int icid;			/* of all CPU portals */
	atomic_t to_cp_cpu_rr;
	struct {
		struct qman_fq fq;
		u32 tx_fqid;
	} egress[0x12];			/* by the port's Rx hardware ID */
} steer;

static int ask_steer_errors_get(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%lu\n", READ_ONCE(ask_steer_errors) + (READ_ONCE(steer.channel) ?
			  fman_pcd_fe_oh_discards(ask_hw_get_fman(), STEER_OH_PORT) : 0));
}

static const struct kernel_param_ops ask_steer_errors_ops = {
	.set = param_set_ulong,
	.get = ask_steer_errors_get,
};
module_param_cb(ipsec_steer_errors, &ask_steer_errors_ops, &ask_steer_errors, 0444);
MODULE_PARM_DESC(ipsec_steer_errors, "Frames from the SEC that were not sent");

static void ask_steer_release_fd(const struct qm_fd *fd)
{
	struct bm_buffer buf = {};

	if (qm_fd_addr(fd) && fd->bpid == bman_get_bpid(steer.pool) &&
	    qm_fd_get_format(fd) == qm_fd_contig) {
		bm_buffer_set64(&buf, qm_fd_addr(fd));
		bm_buffer_set_bpid(&buf, fd->bpid);
		while (bman_release(steer.pool, &buf, 1))
			cpu_relax();
	}
}

static enum qman_cb_dqrr_result ask_steer_error(struct qman_portal *portal, struct qman_fq *fq,
						const struct qm_dqrr_entry *dq, bool sched_napi)
{
	const struct qm_fd *fd = &dq->fd;

	WRITE_ONCE(ask_steer_errors, ask_steer_errors + 1);	/* one portal */
	pr_warn_ratelimited("ask: IPsec: frame not sent, status 0x%08x bpid %u length %u\n",
			    be32_to_cpu(fd->status), fd->bpid, qm_fd_get_length(fd));
	ask_steer_release_fd(fd);
	return qman_cb_dqrr_consume;
}

/*
 * W1-5 O/H 0x05 miss -> CPU exception handler for one inbound steered SA.
 * Always copies into a kernel skb and returns the steer.pool buffer immediately
 * so CPU queues never pin SEC pool buffers. Validates the private 802.1Q SA tag,
 * strips it while preserving both original MACs, attaches an unverified sec_path
 * for full XFRM_POLICY_FWD / local-input verification, and delivers via
 * netif_receive_skb().
 */
static enum qman_cb_dqrr_result ask_xfrm_in_to_cp(struct qman_portal *portal, struct qman_fq *fq,
						  const struct qm_dqrr_entry *dq, bool sched_napi)
{
	struct ask_xfrm_sa *sa = container_of(fq, struct ask_xfrm_sa, to_cp);
	const struct qm_fd *fd = &dq->fd;
	u32 status = be32_to_cpu(fd->status);
	unsigned int off, len, out_len;
	struct xfrm_state *x = NULL;
	struct sec_path *sp;
	struct sk_buff *skb;
	dma_addr_t addr;
	u8 *data;

	if (unlikely(status & STEER_FD_ERR_MASK)) {
		WRITE_ONCE(ask_steer_errors, READ_ONCE(ask_steer_errors) + 1);
		pr_warn_ratelimited("ask: IPsec: inbound to_cp err status 0x%08x\n", status);
		goto drop;
	}
	if (unlikely(qm_fd_get_format(fd) != qm_fd_contig ||
		     fd->bpid != bman_get_bpid(steer.pool)))
		goto drop;

	off = qm_fd_get_offset(fd);
	len = qm_fd_get_length(fd);
	if (unlikely(len < ETH_HLEN + VLAN_HLEN + sizeof(struct iphdr) ||
		     off + len > STEER_BUF_SIZE))
		goto drop;

	rcu_read_lock();
	x = rcu_dereference(sa->x);
	if (unlikely(!x || x->km.state != XFRM_STATE_VALID ||
		     !refcount_inc_not_zero(&x->refcnt))) {
		rcu_read_unlock();
		goto drop;
	}
	rcu_read_unlock();

	addr = qm_fd_addr(fd);
	dma_sync_single_for_cpu(steer.fman_dev, addr + off, len, DMA_BIDIRECTIONAL);
	data = (u8 *)phys_to_virt(addr) + off;

	/* Verify SEC's private 802.1Q provenance tag matches this SA. */
	if (unlikely(data[2 * ETH_ALEN] != 0x81 || data[2 * ETH_ALEN + 1] != 0x00 ||
		     get_unaligned_be16(data + 2 * ETH_ALEN + 2) != sa->vlan_tag)) {
		dma_sync_single_for_device(steer.fman_dev, addr + off, len, DMA_BIDIRECTIONAL);
		xfrm_state_put(x);
		goto drop;
	}

	out_len = len - VLAN_HLEN;
	skb = netdev_alloc_skb_ip_align(sa->dev, out_len);
	if (unlikely(!skb)) {
		dma_sync_single_for_device(steer.fman_dev, addr + off, len, DMA_BIDIRECTIONAL);
		xfrm_state_put(x);
		goto drop;
	}
	memcpy(skb_put(skb, 2 * ETH_ALEN), data, 2 * ETH_ALEN);
	memcpy(skb_put(skb, out_len - 2 * ETH_ALEN), data + 2 * ETH_ALEN + VLAN_HLEN,
	       out_len - 2 * ETH_ALEN);
	dma_sync_single_for_device(steer.fman_dev, addr + off, len, DMA_BIDIRECTIONAL);
	ask_steer_release_fd(fd);

	sp = secpath_set(skb);
	if (unlikely(!sp)) {
		xfrm_state_put(x);
		kfree_skb(skb);
		return qman_cb_dqrr_consume;
	}
	sp->xvec[0] = x;
	sp->len = 1;
	WRITE_ONCE(x->curlft.use_time, ktime_get_real_seconds());

	skb->protocol = eth_type_trans(skb, sa->dev);
	skb->ip_summed = CHECKSUM_NONE;
	/* Runs in QMan portal hard-IRQ or VDQCR context: netif_rx() defers to backlog NAPI. */
	netif_rx(skb);
	return qman_cb_dqrr_consume;

drop:
	ask_steer_release_fd(fd);
	return qman_cb_dqrr_consume;
}

static int ask_steer_fq(struct qman_fq *fq, u32 flags, u16 channel, u64 ctx_a, u32 ctx_b,
			bool use_cgr, u8 cgid)
{
	struct qm_mcc_initfq opts = {};
	int ret;

	ret = qman_create_fq(0, QMAN_FQ_FLAG_DYNAMIC_FQID | QMAN_FQ_FLAG_NO_ENQUEUE | flags, fq);
	if (ret)
		return ret;
	opts.we_mask = cpu_to_be16(QM_INITFQ_WE_FQCTRL | QM_INITFQ_WE_DESTWQ);
	/* With its context set, QMan maps a CPU queue's object for DMA. Ours is static. */
	if (flags & QMAN_FQ_FLAG_TO_DCPORTAL)
		opts.we_mask |= cpu_to_be16(QM_INITFQ_WE_CONTEXTA | QM_INITFQ_WE_CONTEXTB);
	opts.fqd.fq_ctrl = cpu_to_be16(QM_FQCTRL_PREFERINCACHE |
				       (use_cgr ? QM_FQCTRL_CGE : 0));
	if (use_cgr) {
		opts.we_mask |= cpu_to_be16(QM_INITFQ_WE_CGID);
		opts.fqd.cgid = cgid;
	}
	qm_fqd_set_destwq(&opts.fqd, channel, 3);
	qm_fqd_context_a_set64(&opts.fqd, ctx_a);
	opts.fqd.context_b = cpu_to_be32(ctx_b);
	ret = qman_init_fq(fq, QMAN_INITFQ_FLAG_SCHED, &opts);
	if (ret) {
		qman_destroy_fq(fq);
		fq->fqid = 0;
	}
	return ret;
}

static int ask_steer_stop_fq(struct qman_fq *fq, bool drain_sw)
{
	struct qm_mcr_queryfq_np np;
	int ret, i;

	if (!fq->fqid)
		return 0;
	if (!drain_sw) {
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
	}
	ret = qman_retire_fq(fq, NULL);
	if (ret < 0)
		return ret;
	for (i = 0; READ_ONCE(fq->state) != qman_fq_state_retired; i++) {
		if (i == 1000)
			return -ETIMEDOUT;
		usleep_range(1000, 2000);
	}
	/* Pending retirement completes in qm_mr_process_task() (preempt_disable):
	 * synchronize_rcu() orders its fq->flags stores and fq->cb.fqs read. */
	if (ret == 1)
		synchronize_rcu();
	if (drain_sw && (fq->flags & QMAN_FQ_STATE_NE)) {
		ret = qman_volatile_dequeue(fq, QMAN_VOLATILE_FLAG_WAIT |
					    QMAN_VOLATILE_FLAG_FINISH,
					    QM_VDQCR_PRECEDENCE_VDQCR |
					    QM_VDQCR_NUMFRAMES_TILLEMPTY);
		if (ret)
			return ret;
	}
	if (fq->flags & QMAN_FQ_STATE_NE)
		return -ENOTEMPTY;
	ret = qman_oos_fq(fq);
	if (ret)
		return ret;
	qman_destroy_fq(fq);
	fq->fqid = 0;
	return 0;
}

/* Each step is done once; a later SA continues after a failed one. */
static int ask_steer_start(void)
{
	struct fman *fm = ask_hw_get_fman();
	int cpu, ret, icid = -1;

	if (steer.channel)
		return 0;
	if (!fm)
		return -ENODEV;
	steer.fman_dev = fman_get_dev(fm);
	for_each_cpu(cpu, qman_affine_cpus()) {
		ret = qman_portal_icid(qman_affine_channel(cpu));
		if (ret < 0)
			return ret;
		if (icid >= 0 && ret != icid)
			return -EXDEV;
		icid = ret;
	}
	steer.icid = icid;
	if (!steer.pool)
		steer.pool = bman_new_pool();
	if (!steer.pool)
		return -ENOMEM;
	while (steer.bufs < STEER_BUFS) {
		struct device *dev = steer.fman_dev;
		struct bm_buffer buf = {};
		struct page *page;
		dma_addr_t dma;
		int i;

		page = alloc_page(GFP_KERNEL);
		if (!page)
			return -ENOMEM;
		dma = dma_map_page(dev, page, 0, PAGE_SIZE, DMA_BIDIRECTIONAL);
		if (dma_mapping_error(dev, dma)) {
			__free_page(page);
			return -ENOMEM;
		}
		for (i = 0; i < PAGE_SIZE / STEER_BUF_SIZE; i++) {
			bm_buffer_set64(&buf, dma + i * STEER_BUF_SIZE);
			bm_buffer_set_bpid(&buf, bman_get_bpid(steer.pool));
			while (bman_release(steer.pool, &buf, 1))
				cpu_relax();
			steer.bufs++;
		}
	}
	if (!steer.to_cp_cgr_ready) {
		struct qm_mcc_initcgr initcgr = {};

		ret = qman_alloc_cgrid(&steer.to_cp_cgr.cgrid);
		if (ret < 0)
			return ret;
		initcgr.we_mask = cpu_to_be16(QM_CGR_WE_MODE | QM_CGR_WE_CS_THRES |
					      QM_CGR_WE_CSCN_EN | QM_CGR_WE_CSTD_EN);
		initcgr.cgr.mode = QMAN_CGR_MODE_FRAME;
		initcgr.cgr.cscn_en = 0;
		initcgr.cgr.cstd_en = QM_CGR_EN;
		qm_cgr_cs_thres_set64(&initcgr.cgr.cs_thres, STEER_TO_CP_CGR_FRAMES, 0);
		ret = qman_create_cgr(&steer.to_cp_cgr, QMAN_CGR_FLAG_USE_INIT, &initcgr);
		if (ret < 0) {
			qman_release_cgrid(steer.to_cp_cgr.cgrid);
			return ret;
		}
		steer.to_cp_cgr_ready = true;
	}
	if (!steer.errors.fqid) {
		steer.errors.cb.dqrr = ask_steer_error;
		ret = ask_steer_fq(&steer.errors, 0,
				   qman_affine_channel(cpumask_first(qman_affine_cpus())),
				   0, 0, false, 0);
		if (ret)
			return ret;
	}
	ret = fman_pcd_fe_oh_start(fm, STEER_OH_PORT, steer.errors.fqid, &steer.channel);
	if (ret) {
		steer.channel = 0;
		return ret;
	}
	ask_pr_info("IPsec: O/H port 0x%02x checks the SEC's output, errors to FQ 0x%x, pool %d (%u bufs), to_cp CGR %u (%u frames)\n",
		    STEER_OH_PORT, steer.errors.fqid, bman_get_bpid(steer.pool), steer.bufs,
		    steer.to_cp_cgr.cgrid, STEER_TO_CP_CGR_FRAMES);
	return 0;
}

/* Give an outbound SA on @dev a queue for FMan. */
static int ask_steer_params(const struct xfrm_state *x, struct net_device *dev, u8 port,
			    struct caam_esp_params *p)
{
	u32 tx_fqid;
	int ret;

	/* XFRM does not count steered packets, so it could not keep such a limit. */
	if (x->lft.soft_byte_limit != XFRM_INF || x->lft.hard_byte_limit != XFRM_INF ||
	    x->lft.soft_packet_limit != XFRM_INF || x->lft.hard_packet_limit != XFRM_INF)
		return -EOPNOTSUPP;
	if (port >= ARRAY_SIZE(steer.egress))
		return -EINVAL;
	ret = ask_hw_ipsec_tx_fqid(dev, &tx_fqid);
	if (ret)
		return ret;
	mutex_lock(&steer_lock);
	ret = ask_steer_start();
	if (!ret && !steer.egress[port].fq.fqid) {
		ret = ask_steer_fq(&steer.egress[port].fq, QMAN_FQ_FLAG_TO_DCPORTAL,
				   steer.channel, STEER_CTX_A, tx_fqid, false, 0);
		steer.egress[port].tx_fqid = tx_fqid;
	}
	if (!ret && steer.egress[port].tx_fqid != tx_fqid)
		ret = -EBUSY;
	if (!ret) {
		p->out_fqid = steer.egress[port].fq.fqid;
		p->bpid = bman_get_bpid(steer.pool);
		p->buf_size = STEER_BUF_SIZE;
	}
	mutex_unlock(&steer_lock);
	return ret;
}

static void ask_xfrm_build_g4_esp_key(const struct xfrm_state *x,
				      u8 k[ASK_FE_KEY_SIZE_G4_ESP])
{
	memset(k, 0, ASK_FE_KEY_SIZE_G4_ESP);
	memcpy(k + 0, &x->id.spi, 4);
	k[4] = 0x45;				/* IPv4 ihl==5 (rejects outer options) */
	memcpy(k + 5, &x->props.saddr.a4, 4);
	memcpy(k + 9, &x->id.daddr.a4, 4);
	/* [13..44]: zeroed IPv6 src+dst lanes */
	k[45] = IPPROTO_ESP;
	put_unaligned_be16(ETH_P_IP, k + 46);	/* untagged IPv4 (rejects 802.1Q/802.1p/PPPoE) */
	k[48] = 0x00;				/* (byte[6] & 0xBF) == 0 (rejects MF=1 frags) */
}

/*
 * Check inbound SA eligibility for W1-5 steering (WAN G4 ESP -> SEC -> O/H 0x05 -> to_cp).
 * Refuses VTI (if_id != 0), AF_UNSPEC (inner IPv6 would carry 0x0800), byte/packet
 * lifetimes, jumbo WAN MTU, ICID mismatch, or ports with bridge L2_DA active.
 */
static int ask_steer_in_prepare(const struct xfrm_state *x, struct net_device *dev, u8 port,
				struct ask_xfrm_sa *sa, struct caam_esp_params *p)
{
	struct fman *fm = ask_hw_get_fman();
	const cpumask_t *cpus;
	unsigned int cpu_idx;
	int ret, tag, cpu;

	if (!fm)
		return -ENODEV;
	if (x->if_id || (x->props.flags & XFRM_STATE_AF_UNSPEC))
		return -EOPNOTSUPP;
	if (x->lft.soft_byte_limit != XFRM_INF || x->lft.hard_byte_limit != XFRM_INF ||
	    x->lft.soft_packet_limit != XFRM_INF || x->lft.hard_packet_limit != XFRM_INF)
		return -EOPNOTSUPP;
	if (dev->mtu + ETH_HLEN + VLAN_HLEN > STEER_BUF_SIZE - CAAM_ESP_HEADROOM)
		return -EOPNOTSUPP;

	ret = ask_hw_g4_esp_ensure(port, &sa->esp_class_idx);
	if (ret)
		return ret;

	mutex_lock(&steer_lock);
	ret = ask_steer_start();
	mutex_unlock(&steer_lock);
	if (ret)
		return ret;

	if (fman_pcd_port_icid(fm, port) != steer.icid)
		return -EXDEV;

	tag = ida_alloc_range(&ask_xfrm_tag_ida, 1, 4094, GFP_KERNEL);
	if (tag < 0)
		return tag;
	sa->vlan_tag = (u16)tag;

	cpus = qman_affine_cpus();
	cpu_idx = (unsigned int)atomic_inc_return(&steer.to_cp_cpu_rr) % cpumask_weight(cpus);
	cpu = cpumask_nth(cpu_idx, cpus);

	sa->to_cp.cb.dqrr = ask_xfrm_in_to_cp;
	ret = ask_steer_fq(&sa->to_cp, 0, qman_affine_channel(cpu), 0, 0,
			   true, steer.to_cp_cgr.cgrid);
	if (ret)
		goto err_tag;

	ret = ask_steer_fq(&sa->from_sec, QMAN_FQ_FLAG_TO_DCPORTAL, steer.channel,
			   STEER_CTX_A, sa->to_cp.fqid, false, 0);
	if (ret)
		goto err_to_cp;

	p->out_fqid = sa->from_sec.fqid;
	p->bpid = bman_get_bpid(steer.pool);
	p->buf_size = STEER_BUF_SIZE;
	p->vlan_tag = sa->vlan_tag;
	sa->wan_port = port;
	sa->in_steered = true;
	ask_xfrm_build_g4_esp_key(x, sa->esp_key);
	return 0;

err_to_cp:
	if (ask_steer_stop_fq(&sa->to_cp, true)) {
		/* Keep sa and vlan_tag permanently so QMan fq_table never UAFs. */
		sa->to_cp_retained = true;
		return ret;
	}
err_tag:
	ida_free(&ask_xfrm_tag_ida, sa->vlan_tag);
	sa->vlan_tag = 0;
	return ret;
}

static int ask_xfrm_in_match_sa(const struct flow_offload_tuple *t,
				u64 *in_id, u16 *in_tag, u64 *policy_epoch)
{
	struct flowi fl = {};
	struct ask_xfrm_sa *sa;
	u64 cand_ids[16];
	u16 cand_tags[16];
	struct xfrm_state *cand_x[16];
	unsigned int n = 0, i;
	u64 epoch;
	int ret = -EOPNOTSUPP;

	if (t->l3proto != NFPROTO_IPV4 ||
	    (t->l4proto != IPPROTO_TCP && t->l4proto != IPPROTO_UDP))
		return -EOPNOTSUPP;

	fl.u.ip4.saddr = t->src_v4.s_addr;
	fl.u.ip4.daddr = t->dst_v4.s_addr;
	fl.u.ip4.flowi4_proto = t->l4proto;
	fl.u.ip4.fl4_sport = t->src_port;
	fl.u.ip4.fl4_dport = t->dst_port;
	fl.u.ip4.flowi4_iif = t->iifidx;

	epoch = xfrm_fwd_policy_epoch();

	/* Snapshot candidate live inbound steered SAs on t->iifidx (newest first). */
	spin_lock_bh(&ask_xfrm_lock);
	list_for_each_entry(sa, &ask_xfrm_sas, list) {
		struct xfrm_state *x;

		if (n >= ARRAY_SIZE(cand_x))
			break;
		if (!sa->in_steered || !sa->esp_record_live || !sa->dev ||
		    sa->dev->ifindex != t->iifidx)
			continue;
		x = rcu_dereference_protected(sa->x, lockdep_is_held(&ask_xfrm_lock));
		if (!x || x->km.state != XFRM_STATE_VALID ||
		    !refcount_inc_not_zero(&x->refcnt))
			continue;
		cand_ids[n] = sa->id;
		cand_tags[n] = sa->vlan_tag;
		cand_x[n] = x;
		n++;
	}
	spin_unlock_bh(&ask_xfrm_lock);

	for (i = 0; i < n; i++) {
		if (xfrm_flowtable_fwd_check(&init_net, &fl, AF_INET, cand_x[i]) ==
		    XFRM_FT_FWD_ALLOW_SA) {
			*in_id = cand_ids[i];
			*in_tag = cand_tags[i];
			*policy_epoch = epoch;
			ret = 0;
			break;
		}
	}
	for (i = 0; i < n; i++)
		xfrm_state_put(cand_x[i]);

	return ret;
}

/*
 * One direction of a flow the flowtable offers.
 *   - 0 with *id: outbound through that SA.
 *   - 0 with *in_id: inbound through that SA (O/H 0x05 table keyed by *in_tag).
 *   - 0 with both 0: plain non-IPsec flow (verified no XFRM_POLICY_FWD applies).
 *   - negative: must stay in software.
 */
int ask_xfrm_flow(const struct flow_offload_tuple *t, const struct flow_offload_tuple *other,
		  u64 *id, u64 *in_id, u16 *in_tag, u64 *policy_epoch)
{
	const struct ask_xfrm_sa *sa;
	const struct xfrm_state *x;
	const struct rtable *rt;
	struct flowi fl = {};
	u64 epoch;
	int ret = -EOPNOTSUPP;

	*id = 0;
	*in_id = 0;
	*in_tag = 0;
	*policy_epoch = 0;

	epoch = xfrm_fwd_policy_epoch();

	if (t->xmit_type != FLOW_OFFLOAD_XMIT_XFRM) {
		if (t->l3proto == NFPROTO_IPV4) {
			bool is_nat = t->src_v4.s_addr != other->dst_v4.s_addr ||
				      t->dst_v4.s_addr != other->src_v4.s_addr ||
				      t->src_port != other->dst_port ||
				      t->dst_port != other->src_port;

			/* Post-NAT addresses can match a different XFRM_POLICY_FWD. */
			if (is_nat &&
			    (READ_ONCE(init_net.xfrm.policy_count[XFRM_POLICY_FWD]) ||
			     READ_ONCE(init_net.xfrm.policy_default[XFRM_POLICY_FWD]) ==
			     XFRM_USERPOLICY_BLOCK))
				return -EOPNOTSUPP;

			fl.u.ip4.saddr = t->src_v4.s_addr;
			fl.u.ip4.daddr = t->dst_v4.s_addr;
			fl.u.ip4.flowi4_proto = t->l4proto;
			fl.u.ip4.fl4_sport = t->src_port;
			fl.u.ip4.fl4_dport = t->dst_port;
			fl.u.ip4.flowi4_iif = t->iifidx;
			/* Fast path: no FWD policy and reverse is not XMIT_XFRM. */
			if (other->xmit_type != FLOW_OFFLOAD_XMIT_XFRM &&
			    xfrm_flowtable_fwd_check(&init_net, &fl, AF_INET, NULL) ==
			    XFRM_FT_FWD_NONE) {
				*policy_epoch = epoch;
				return 0;
			}
			if (!ask_ipsec_steer)
				return -EOPNOTSUPP;
			return ask_xfrm_in_match_sa(t, in_id, in_tag, policy_epoch);
		}
		/* IPv6 inbound: fail closed if reverse is XFRM or any FWD policy exists. */
		if (other->xmit_type == FLOW_OFFLOAD_XMIT_XFRM ||
		    READ_ONCE(init_net.xfrm.policy_count[XFRM_POLICY_FWD]) ||
		    READ_ONCE(init_net.xfrm.policy_default[XFRM_POLICY_FWD]) ==
		    XFRM_USERPOLICY_BLOCK)
			return -EOPNOTSUPP;
		*policy_epoch = epoch;
		return 0;
	}

	if (!ask_ipsec_steer || t->l3proto != NFPROTO_IPV4 || !t->dst_cache)
		return -EOPNOTSUPP;
	/*
	 * FMan would split a packet above the tunnel's MTU before the SEC, which cannot
	 * read the result. With DF it goes to the CPU instead, and TCP sets DF.
	 */
	if (t->l4proto != IPPROTO_TCP)
		return -EOPNOTSUPP;
	/* Reject hub-and-spoke same-WAN-port and FWD-policy-gated outbound flows. */
	if (t->iifidx == other->iifidx)
		return -EOPNOTSUPP;
	fl.u.ip4.saddr = t->src_v4.s_addr;
	fl.u.ip4.daddr = t->dst_v4.s_addr;
	fl.u.ip4.flowi4_proto = t->l4proto;
	fl.u.ip4.fl4_sport = t->src_port;
	fl.u.ip4.fl4_dport = t->dst_port;
	fl.u.ip4.flowi4_iif = t->iifidx;
	if (xfrm_flowtable_fwd_check(&init_net, &fl, AF_INET, NULL) != XFRM_FT_FWD_NONE)
		return -EOPNOTSUPP;
	x = dst_xfrm(t->dst_cache);
	if (!x || xfrm_dst_child(t->dst_cache)->xfrm || x->xso.type != XFRM_DEV_OFFLOAD_PACKET ||
	    x->xso.dir != XFRM_DEV_OFFLOAD_OUT)
		return -EOPNOTSUPP;
	rt = (const struct rtable *)xfrm_dst_path(t->dst_cache);
	if (rt->rt_gw_family == AF_INET6)
		return -EOPNOTSUPP;
	rcu_read_lock();
	sa = (void *)READ_ONCE(x->xso.offload_handle);
	if (sa && caam_esp_sa_fqid(sa->sec) && x->xso.dev &&
	    x->xso.dev == rt->dst.dev && x->xso.dev->ifindex == other->iifidx &&
	    x->xso.dev->mtu + ETH_HLEN <= STEER_BUF_SIZE - CAAM_ESP_HEADROOM) {
		*id = sa->id;
		*policy_epoch = epoch;
		ret = 0;
	}
	rcu_read_unlock();
	return ret;
}

/* Caller holds ask_xfrm_lock. */
static struct ask_xfrm_sa *ask_xfrm_find(u64 id)
{
	struct ask_xfrm_sa *sa;

	list_for_each_entry(sa, &ask_xfrm_sas, list)
		if (sa->id == id)
			return sa;
	return NULL;
}

bool ask_xfrm_id_live(u64 id)
{
	bool live;

	spin_lock_bh(&ask_xfrm_lock);
	live = ask_xfrm_find(id) != NULL;
	spin_unlock_bh(&ask_xfrm_lock);
	return live;
}

bool ask_xfrm_in_id_live(u64 id)
{
	struct ask_xfrm_sa *sa;
	bool live = false;

	spin_lock_bh(&ask_xfrm_lock);
	sa = ask_xfrm_find(id);
	if (sa && sa->in_steered && sa->esp_record_live)
		live = true;
	spin_unlock_bh(&ask_xfrm_lock);
	return live;
}

/* Re-validate inbound SA, tag, and FWD policy epoch under ask_flow_lifecycle_lock. */
int ask_xfrm_in_flow_check(u64 id, u16 tag, u64 policy_epoch)
{
	struct ask_xfrm_sa *sa;
	int ret = -ESTALE;

	if (!id || !tag || policy_epoch != xfrm_fwd_policy_epoch())
		return -ESTALE;
	spin_lock_bh(&ask_xfrm_lock);
	sa = ask_xfrm_find(id);
	if (sa && sa->in_steered && sa->esp_record_live && sa->vlan_tag == tag)
		ret = 0;
	spin_unlock_bh(&ask_xfrm_lock);
	return ret;
}

/*
 * The SA's queue for frames from @in_port. Fails for a deleted SA. The caller holds the
 * flow lifecycle lock until its record is in the table that ask_flow_xfrm_flush() walks.
 */
int ask_xfrm_flow_fqid(u64 id, u8 in_port, u32 *fqid)
{
	struct ask_xfrm_sa *sa;
	int ret = -EOPNOTSUPP;

	/* With another ICID the SEC could send a sequence number twice, see caam_esp.h. */
	if (fman_pcd_port_icid(ask_hw_get_fman(), in_port) != steer.icid)
		return ret;
	spin_lock_bh(&ask_xfrm_lock);
	sa = ask_xfrm_find(id);
	if (sa && caam_esp_sa_fqid(sa->sec)) {
		*fqid = caam_esp_sa_fqid(sa->sec);
		ret = 0;
	}
	spin_unlock_bh(&ask_xfrm_lock);
	return ret;
}

static int ask_xfrm_del_esp_record(struct ask_xfrm_sa *sa)
{
	struct fman *fm = ask_hw_get_fman();
	int rc = 0;

	mutex_lock(&ask_xfrm_esp_lock);
	if (sa->esp_fe_token) {
		rc = fm ? fman_pcd_fe_class_flow_del_identified(fm, sa->wan_port,
								sa->esp_class_idx,
								sa->esp_key,
								sizeof(sa->esp_key),
								FMAN_PCD_FE_OWNER_ASK,
								sa->esp_fe_token) : -ENODEV;
		if (rc == 0 || rc == -ENOENT || rc == -ESTALE) {
			list_del_init(&sa->esp_list);
			spin_lock_bh(&ask_xfrm_lock);
			sa->esp_record_live = false;
			spin_unlock_bh(&ask_xfrm_lock);
			sa->esp_fe_token = 0;
			rc = 0;
		}
	}
	mutex_unlock(&ask_xfrm_esp_lock);
	return rc;
}

/*
 * Called by ask_hw_offload_quiesce_port_owners(), ask_hw_netdev_event(),
 * and on NETDEV_CHANGEMTU exceeding steer buffer headroom. Withdraws all WAN
 * G4 ESP class records on @hw_port_id (including deleting SAs still pending
 * ask_xfrm_sa_release) and flushes dependent O/H 0x05 flows.
 */
int ask_xfrm_port_quiesce(u8 hw_port_id)
{
	struct fman *fm = ask_hw_get_fman();
	struct ask_xfrm_sa *sa, *tmp;
	unsigned int touched = 0;
	int rc = 0;

	mutex_lock(&ask_xfrm_esp_lock);
	list_for_each_entry_safe(sa, tmp, &ask_xfrm_esp_sas, esp_list) {
		int drc;

		if (sa->wan_port != hw_port_id || !sa->esp_fe_token)
			continue;
		touched++;
		drc = fm ? fman_pcd_fe_class_flow_del_identified(fm, hw_port_id,
								 sa->esp_class_idx,
								 sa->esp_key,
								 sizeof(sa->esp_key),
								 FMAN_PCD_FE_OWNER_ASK,
								 sa->esp_fe_token) : -ENODEV;
		if (drc == 0 || drc == -ENOENT || drc == -ESTALE) {
			list_del_init(&sa->esp_list);
			spin_lock_bh(&ask_xfrm_lock);
			sa->esp_record_live = false;
			spin_unlock_bh(&ask_xfrm_lock);
			sa->esp_fe_token = 0;
		} else if (!rc) {
			rc = drc;
		}
	}
	mutex_unlock(&ask_xfrm_esp_lock);
	if (touched) {
		int frc = ask_flow_xfrm_flush_all(false);

		if (frc && !rc)
			rc = frc;
	}
	return rc;
}

static void ask_xfrm_policy_changed_cb(void)
{
	(void)ask_flow_xfrm_flush_all(true);
}

static void ask_xfrm_sa_release(struct work_struct *work)
{
	struct ask_xfrm_sa *sa = container_of(work, struct ask_xfrm_sa, work);
	int i, ret = 0;

	synchronize_net();	/* ask_xfrm_output(), _input(), _flow(), and to_cp RCU */

	if (sa->in_steered) {
		/* Step 1: withdraw WAN G4 ESP class record (stop WAN -> TO_SEC). */
		ret = ask_xfrm_del_esp_record(sa);
		if (ret) {
			ask_pr_warn("IPsec: WAN ESP record delete failed (%d), retaining SA/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		/* Step 2: flush all O/H 0x05 flows (including pending & orphan check). */
		for (i = 0; (ret = ask_flow_xfrm_flush_all(false)) && i < 10; i++)
			msleep(1000);
		if (ret) {
			ask_pr_warn("IPsec: O/H 0x05 flows/orphans remain (%d), retaining SA/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		/* Step 3: drain TO_SEC queues and wait for SEC idle / watchdog proof. */
		ret = caam_esp_sa_destroy(sa->sec);
		if (ret) {
			ask_pr_warn("IPsec: SEC teardown failed (%d), retaining FQs/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		/* Step 4a: stop and destroy O/H 0x05 input FQ (from_sec). */
		ret = ask_steer_stop_fq(&sa->from_sec, false);
		if (ret) {
			ask_pr_warn("IPsec: from_sec FQ stop failed (%d), retaining to_cp/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		/* Step 4b: allow in-flight O/H 0x05 tasks to finish before stopping to_cp. */
		msleep(20);
		synchronize_net();
		/* Step 4c: retire, volatile-drain, OOS, and destroy CPU to_cp FQ. */
		ret = ask_steer_stop_fq(&sa->to_cp, true);
		if (ret) {
			ask_pr_warn("IPsec: to_cp FQ stop failed (%d), retaining SA/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		synchronize_net();
		/* Step 5: all hardware references gone -> safe to release dev & tag. */
		if (sa->dev)
			dev_put(sa->dev);
		ida_free(&ask_xfrm_tag_ida, sa->vlan_tag);
		kfree(sa);
		return;
	}

	if (caam_esp_sa_fqid(sa->sec)) {
		for (i = 0; (ret = ask_flow_xfrm_flush_all(false)) && i < 10; i++)
			msleep(1000);
		if (ret) {
			ask_pr_warn("IPsec: flows of a deleted SA remain (%d), keeping the SA\n", ret);
			return;
		}
	}
	caam_esp_sa_destroy(sa->sec);	/* reports and keeps what it cannot stop */
	kfree(sa);
}

static int ask_xfrm_state_add(struct net_device *dev, struct xfrm_state *x,
			      struct netlink_ext_ack *extack)
{
	static atomic64_t last_id;
	struct caam_esp_params p;
	struct ask_xfrm_sa *sa;
	int ret;
	u8 port;

	/* A placeholder while the key manager negotiates: no keys yet. */
	if (x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return 0;
	if (ask_hw_dev_port(dev, &port) || !(ask_hw_port_family_mask(port) & ASK_FAM_V4)) {
		NL_SET_ERR_MSG(extack, "ask: IPv4 offload is not enabled on this port");
		return -EOPNOTSUPP;
	}
	ret = ask_xfrm_params(x, &p);
	if (ret) {
		NL_SET_ERR_MSG(extack, "ask: the SEC cannot run this kind of SA");
		return ret;
	}
	sa = kzalloc(sizeof(*sa), GFP_KERNEL);
	if (!sa)
		return -ENOMEM;
	INIT_LIST_HEAD(&sa->esp_list);
	sa->encap = p.encap;
	if (p.encap && ask_ipsec_steer) {
		ret = ask_steer_params(x, dev, port, &p);
		if (ret)
			ask_pr_info("IPsec: SA 0x%08x is not steered (%d), CPUs handle its packets\n",
				    be32_to_cpu(x->id.spi), ret);
	} else if (!p.encap && ask_ipsec_steer) {
		ret = ask_steer_in_prepare(x, dev, port, sa, &p);
		if (ret) {
			if (sa->to_cp_retained) {
				ask_pr_warn("IPsec: inbound SA 0x%08x unwind retained to_cp; refusing SA\n",
					    be32_to_cpu(x->id.spi));
				NL_SET_ERR_MSG(extack, "ask: inbound queue cleanup failed");
				return -EIO;
			}
			ask_pr_info("IPsec: inbound SA 0x%08x is not steered (%d), CPUs handle its packets\n",
				    be32_to_cpu(x->id.spi), ret);
		}
	}
	sa->id = atomic64_inc_return(&last_id);
	sa->sec = caam_esp_sa_create(&p);
	if (IS_ERR(sa->sec)) {
		ret = PTR_ERR(sa->sec);
		if (sa->in_steered) {
			if (!ask_steer_stop_fq(&sa->from_sec, false) &&
			    !ask_steer_stop_fq(&sa->to_cp, true)) {
				ida_free(&ask_xfrm_tag_ida, sa->vlan_tag);
				kfree(sa);
			}
		} else {
			kfree(sa);
		}
		NL_SET_ERR_MSG(extack, "ask: the SEC refused the SA");
		return ret;
	}
	INIT_WORK(&sa->work, ask_xfrm_sa_release);
	if (sa->in_steered) {
		dev_hold(dev);
		sa->dev = dev;
	}
	RCU_INIT_POINTER(sa->x, x);
	x->xso.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	WRITE_ONCE(x->xso.offload_handle, (unsigned long)sa);
	spin_lock_bh(&ask_xfrm_lock);
	list_add(&sa->list, &ask_xfrm_sas);
	spin_unlock_bh(&ask_xfrm_lock);

	if (sa->in_steered) {
		struct fman *fm = ask_hw_get_fman();
		struct fman_pcd_fe_flow_action act = {};
		unsigned long enq_off = ask_hw_get_enq_fe_off();
		struct ask_xfrm_sa *dup;
		u64 tok = 0;

		mutex_lock(&ask_xfrm_esp_lock);
		ret = 0;
		/* Duplicate XFRM_MSG_NEWSA arrives before SAD -EEXIST check: never
		 * evict a live SA's WAN G4 ESP silicon record (F-219). */
		list_for_each_entry(dup, &ask_xfrm_esp_sas, esp_list) {
			if (dup->wan_port == sa->wan_port &&
			    !memcmp(dup->esp_key, sa->esp_key, sizeof(sa->esp_key))) {
				ret = -EEXIST;
				break;
			}
		}
		if (!ret && READ_ONCE(dev->mtu) + ETH_HLEN + VLAN_HLEN >
		    STEER_BUF_SIZE - CAAM_ESP_HEADROOM)
			ret = -EMSGSIZE;
		if (!ret)
			ret = ask_hw_g4_esp_ensure(sa->wan_port, &sa->esp_class_idx);
		if (!ret) {
			tok = fman_pcd_fe_alloc_token();
			act.table_idx = sa->esp_class_idx;
			memcpy(act.key, sa->esp_key, sizeof(sa->esp_key));
			act.key_size = sizeof(sa->esp_key);
			act.enq_off = enq_off;
			act.rx_fqid = caam_esp_sa_fqid(sa->sec);
			act.flags = FMAN_PCD_FE_OWNER_ASK;
			act.owner_token = tok;
			ret = (fm && enq_off && tok) ?
				fman_pcd_fe_flow_add(fm, sa->wan_port, &act) : -ENODEV;
		}
		if (ret) {
			ask_pr_warn("IPsec: WAN G4 ESP insert failed for SA 0x%08x (%d); CPU path active\n",
				    be32_to_cpu(x->id.spi), ret);
		} else {
			sa->esp_fe_token = tok;
			list_add(&sa->esp_list, &ask_xfrm_esp_sas);
			spin_lock_bh(&ask_xfrm_lock);
			sa->esp_record_live = true;
			spin_unlock_bh(&ask_xfrm_lock);
			ask_pr_info("IPsec: inbound SA 0x%08x steered on port 0x%02x row %u -> SEC FQ 0x%x -> O/H 0x%02x (tag %u, to_cp 0x%x)\n",
				    be32_to_cpu(x->id.spi), sa->wan_port, sa->esp_class_idx,
				    act.rx_fqid, STEER_OH_PORT, sa->vlan_tag, sa->to_cp.fqid);
		}
		mutex_unlock(&ask_xfrm_esp_lock);
	}
	return 0;
}

/* Must not sleep. */
static void ask_xfrm_state_delete(struct net_device *dev, struct xfrm_state *x)
{
	struct ask_xfrm_sa *sa = (void *)x->xso.offload_handle;

	if (!sa)
		return;
	WRITE_ONCE(x->xso.offload_handle, 0);
	RCU_INIT_POINTER(sa->x, NULL);
	spin_lock_bh(&ask_xfrm_lock);
	list_del(&sa->list);
	spin_unlock_bh(&ask_xfrm_lock);
	queue_work(system_unbound_wq, &sa->work);
}

/* Both run under rcu_read_lock(). */
static int ask_xfrm_output(struct xfrm_state *x, struct sk_buff *skb)
{
	struct ask_xfrm_sa *sa = (void *)READ_ONCE(x->xso.offload_handle);

	return sa ? caam_esp_output(sa->sec, skb) : -EINVAL;
}

static int ask_xfrm_input(struct xfrm_state *x, struct sk_buff *skb)
{
	struct ask_xfrm_sa *sa = (void *)READ_ONCE(x->xso.offload_handle);

	return sa ? caam_esp_input(sa->sec, skb) : -EINVAL;
}

/* Caller holds ask_xfrm_lock. The fields xfrm_state_find() compares. */
static bool ask_xfrm_tmpl_offloaded(const struct xfrm_policy *xp, const struct xfrm_tmpl *t)
{
	const struct ask_xfrm_sa *sa;

	list_for_each_entry(sa, &ask_xfrm_sas, list) {
		const struct xfrm_state *x =
			rcu_dereference_protected(sa->x, lockdep_is_held(&ask_xfrm_lock));

		if (!x)
			continue;
		if (x->xso.dir == XFRM_DEV_OFFLOAD_OUT && x->xso.dev == xp->xdo.dev &&
		    x->if_id == xp->if_id &&
		    x->id.spi == t->id.spi && x->id.proto == t->id.proto &&
		    x->props.reqid == t->reqid && x->props.mode == t->mode &&
		    x->props.family == t->encap_family &&
		    xfrm_addr_equal(&x->id.daddr, &t->id.daddr, t->encap_family))
			return true;
	}
	return false;
}

/*
 * XFRM pairs an offloaded policy only with offloaded SAs. strongSwan's "auto"
 * asks for each separately, so a policy whose SA was refused is refused as well:
 * both then run in software. A trap policy names no SPI yet.
 */
static int ask_xfrm_policy_add(struct xfrm_policy *xp, struct netlink_ext_ack *extack)
{
	bool ok = true;
	int i;

	spin_lock_bh(&ask_xfrm_lock);
	for (i = 0; i < xp->xfrm_nr && xp->xdo.dir == XFRM_DEV_OFFLOAD_OUT; i++)
		if (xp->xfrm_vec[i].id.spi &&
		    !ask_xfrm_tmpl_offloaded(xp, &xp->xfrm_vec[i]))
			ok = false;
	spin_unlock_bh(&ask_xfrm_lock);
	if (!ok) {
		NL_SET_ERR_MSG(extack, "ask: the SA of this policy is not offloaded");
		return -EOPNOTSUPP;
	}
	/* The SEC checks no selectors: XFRM must. */
	xp->xdo.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	return 0;
}

/*
 * Never called: ask_xfrm_params() refuses ESN. Without the op XFRM fails
 * strongSwan's second try (crypto offload) instead of using software.
 */
static void ask_xfrm_advance_esn(struct xfrm_state *x)
{
}

static int ask_xfrm_netdev_event(struct notifier_block *nb, unsigned long event, void *ptr)
{
	struct net_device *dev = netdev_notifier_info_to_dev(ptr);
	u8 port;

	if (event == NETDEV_CHANGEMTU &&
	    dev->mtu + ETH_HLEN + VLAN_HLEN > STEER_BUF_SIZE - CAAM_ESP_HEADROOM &&
	    !ask_hw_dev_port(dev, &port)) {
		int qrc = ask_xfrm_port_quiesce(port);

		if (qrc)
			ask_pr_warn("IPsec: MTU quiesce on %s (port 0x%02x) returned %d\n",
				    netdev_name(dev), port, qrc);
	}
	return NOTIFY_DONE;
}

static struct notifier_block ask_xfrm_netdev_nb = {
	.notifier_call = ask_xfrm_netdev_event,
};

static const struct xfrmdev_ops ask_xfrmdev_ops = {
	.xdo_dev_state_add	= ask_xfrm_state_add,
	.xdo_dev_state_delete	= ask_xfrm_state_delete,
	.xdo_dev_state_advance_esn = ask_xfrm_advance_esn,
	.xdo_dev_policy_add	= ask_xfrm_policy_add,
	.xdo_dev_packet_output	= ask_xfrm_output,
	.xdo_dev_packet_input	= ask_xfrm_input,
};

void ask_xfrm_attach(void)
{
	struct net_device *dev;
	u8 port;

	if (!ask_ipsec)
		return;
	rtnl_lock();
	for_each_netdev(&init_net, dev) {
		if (dev->xfrmdev_ops || ask_hw_dev_port(dev, &port) ||
		    !ask_xfrm_port_offered(ask_ipsec_ports, port))
			continue;
		dev->xfrmdev_ops = &ask_xfrmdev_ops;
		/* All three, or the next feature update clears the bit. */
		dev->hw_features |= NETIF_F_HW_ESP;
		dev->wanted_features |= NETIF_F_HW_ESP;
		dev->features |= NETIF_F_HW_ESP;
		netdev_features_change(dev);
	}
	rtnl_unlock();
	register_netdevice_notifier(&ask_xfrm_netdev_nb);
	xfrm_fwd_policy_notify_register(ask_xfrm_policy_changed_cb);
	/* XFRM calls the ops without a module reference: never unload again. */
	__module_get(THIS_MODULE);
	ask_pr_info("IPsec packet offload is offered (test only)\n");
}
