// SPDX-License-Identifier: GPL-2.0
/*
 * ASK2 - XFRM packet offload. XFRM is the only source of SAs. The SEC does the
 * crypto, the sequence numbers and the replay window; XFRM does the rest for
 * every packet (XFRM_DEV_OFFLOAD_FLAG_CPU). With ipsec_steer, FMan also sends the
 * packets of outbound IPv4 flows to the SEC, and no CPU sees them.
 */

#include <linux/delay.h>
#include <linux/dma-mapping.h>
#include <linux/fsl/fman_pcd.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <net/netfilter/nf_flow_table.h>
#include <net/route.h>
#include <net/xfrm.h>
#include <soc/fsl/bman.h>
#include <soc/fsl/caam_esp.h>
#include <soc/fsl/qman.h>
#include "include/ask_internal.h"

struct device *fman_get_dev(struct fman *fman);

/* Test-only W1-1g gate override: admits AES-128-GCM-16 only; production keeps refusing AEAD. */
static bool ask_ipsec_gcm_test;
module_param_named(ipsec_gcm_test, ask_ipsec_gcm_test, bool, 0444);
MODULE_PARM_DESC(ipsec_gcm_test, "With ipsec: admit AES-128-GCM-16 for the A24a board gate (test only)");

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
	bool gcm_test;

	if (x->xso.type != XFRM_DEV_OFFLOAD_PACKET ||
	    (!encap && x->xso.dir != XFRM_DEV_OFFLOAD_IN) ||
	    x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return -EOPNOTSUPP;
	if (x->id.proto != IPPROTO_ESP || x->props.mode != XFRM_MODE_TUNNEL ||
	    x->props.family != AF_INET || x->inner_mode.family != AF_INET)
		return -EOPNOTSUPP;
	gcm_test = ask_ipsec_gcm_test && x->aead && !x->ealg && !x->aalg &&
		   !strcmp(x->aead->alg_name, "rfc4106(gcm(aes))") &&
		   x->aead->alg_key_len == 160 && x->aead->alg_icv_len == 128;
	/* Only the initial board-test suite; leave AEAD off until its SEC gate passes. */
	if (!gcm_test && (x->aead || !x->ealg || !x->aalg ||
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
	if (gcm_test) {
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
	struct work_struct work;
	struct caam_esp_sa *sec;
	const struct xfrm_state *x;	/* valid while on the list */
	u64 id;				/* names the SA in a flow's key, never reused */
};

static LIST_HEAD(ask_xfrm_sas);
static DEFINE_SPINLOCK(ask_xfrm_lock);

/*
 * Steering, outbound: the Rx port's flow record puts the peer's MAC addresses on the
 * packet and enqueues it to the SA's queue into the SEC. The SEC writes the ESP
 * packet into a buffer of steer.pool and enqueues it to the egress port's queue into
 * an O/H port. That port's classifier drops what the SEC marked as failed (A1 = 2)
 * and sends the rest to the queue in context B, the egress port's.
 *
 * Nothing here is ever freed: hardware can hold it at any time. The queue into the
 * O/H port has no limit of its own, as nobody would free a buffer the SEC could not
 * enqueue. The pool is the limit: when it is empty, the SEC fails frames.
 */
#define STEER_OH_PORT	0x05
#define STEER_BUF_SIZE	2048
#define STEER_BUFS	2048
#define STEER_CTX_A	0xa000000200000000ULL	/* DPAA RM table 5-20: OVFQ, A1V, A1 = 2 */

static bool ask_ipsec_steer;
module_param_named(ipsec_steer, ask_ipsec_steer, bool, 0444);
MODULE_PARM_DESC(ipsec_steer, "With ipsec: outbound IPv4 flows bypass the CPUs (test only)");

static unsigned long ask_steer_errors;		/* frames from the SEC that reached a CPU */

static DEFINE_MUTEX(steer_lock);
static struct {
	struct bman_pool *pool;
	unsigned int bufs;
	struct qman_fq errors;		/* to a CPU */
	u32 channel;			/* of the O/H port, 0: not running */
	int icid;			/* of all CPU portals */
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

static enum qman_cb_dqrr_result ask_steer_error(struct qman_portal *portal, struct qman_fq *fq,
						const struct qm_dqrr_entry *dq, bool sched_napi)
{
	const struct qm_fd *fd = &dq->fd;
	struct bm_buffer buf = {};

	WRITE_ONCE(ask_steer_errors, ask_steer_errors + 1);	/* one portal */
	pr_warn_ratelimited("ask: IPsec: frame not sent, status 0x%08x bpid %u length %u\n",
			    be32_to_cpu(fd->status), fd->bpid, qm_fd_get_length(fd));
	if (qm_fd_addr(fd) && fd->bpid == bman_get_bpid(steer.pool) &&
	    qm_fd_get_format(fd) == qm_fd_contig) {
		bm_buffer_set64(&buf, qm_fd_addr(fd));
		bm_buffer_set_bpid(&buf, fd->bpid);
		while (bman_release(steer.pool, &buf, 1))
			cpu_relax();
	}
	return qman_cb_dqrr_consume;
}

static int ask_steer_fq(struct qman_fq *fq, u32 flags, u16 channel, u64 ctx_a, u32 ctx_b)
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
	opts.fqd.fq_ctrl = cpu_to_be16(QM_FQCTRL_PREFERINCACHE);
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

/* Each step is done once; a later SA continues after a failed one. */
static int ask_steer_start(void)
{
	struct fman *fm = ask_hw_get_fman();
	int cpu, ret, icid = -1;

	if (steer.channel)
		return 0;
	if (!fm)
		return -ENODEV;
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
		struct device *dev = fman_get_dev(fm);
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
	if (!steer.errors.fqid) {
		steer.errors.cb.dqrr = ask_steer_error;
		ret = ask_steer_fq(&steer.errors, 0,
				   qman_affine_channel(cpumask_first(qman_affine_cpus())), 0, 0);
		if (ret)
			return ret;
	}
	ret = fman_pcd_fe_oh_start(fm, STEER_OH_PORT, steer.errors.fqid, &steer.channel);
	if (ret) {
		steer.channel = 0;
		return ret;
	}
	ask_pr_info("IPsec: O/H port 0x%02x checks the SEC's output, errors to FQ 0x%x, pool %d\n",
		    STEER_OH_PORT, steer.errors.fqid, bman_get_bpid(steer.pool));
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
				   steer.channel, STEER_CTX_A, tx_fqid);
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

/*
 * One direction of a flow the flowtable offers. 0 with *id: through that SA. 0 without:
 * no IPsec. Otherwise it must stay in software. The caller keeps the flow.
 */
int ask_xfrm_flow(const struct flow_offload_tuple *t, const struct flow_offload_tuple *other,
		  u64 *id)
{
	const struct ask_xfrm_sa *sa;
	const struct xfrm_state *x;
	const struct rtable *rt;
	int ret = -EOPNOTSUPP;

	*id = 0;
	/* The way back: cleartext from the tunnel's port, which no policy has checked. */
	if (t->xmit_type != FLOW_OFFLOAD_XMIT_XFRM)
		return other->xmit_type == FLOW_OFFLOAD_XMIT_XFRM ? -EOPNOTSUPP : 0;
	if (!ask_ipsec_steer || t->l3proto != NFPROTO_IPV4 || !t->dst_cache)
		return -EOPNOTSUPP;
	/*
	 * FMan would split a packet above the tunnel's MTU before the SEC, which cannot
	 * read the result. With DF it goes to the CPU instead, and TCP sets DF.
	 */
	if (t->l4proto != IPPROTO_TCP)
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
	live = ask_xfrm_find(id);
	spin_unlock_bh(&ask_xfrm_lock);
	return live;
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

static void ask_xfrm_sa_release(struct work_struct *work)
{
	struct ask_xfrm_sa *sa = container_of(work, struct ask_xfrm_sa, work);
	int i, ret = 0;

	synchronize_net();	/* ask_xfrm_output(), _input() and _flow() */
	if (caam_esp_sa_fqid(sa->sec)) {
		for (i = 0; (ret = ask_flow_xfrm_flush()) && i < 10; i++)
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
	if (p.encap && ask_ipsec_steer) {
		ret = ask_steer_params(x, dev, port, &p);
		if (ret)
			ask_pr_info("IPsec: SA 0x%08x is not steered (%d), CPUs handle its packets\n",
				    be32_to_cpu(x->id.spi), ret);
	}
	sa = kzalloc(sizeof(*sa), GFP_KERNEL);
	if (!sa)
		return -ENOMEM;
	sa->id = atomic64_inc_return(&last_id);
	sa->sec = caam_esp_sa_create(&p);
	if (IS_ERR(sa->sec)) {
		ret = PTR_ERR(sa->sec);
		kfree(sa);
		NL_SET_ERR_MSG(extack, "ask: the SEC refused the SA");
		return ret;
	}
	INIT_WORK(&sa->work, ask_xfrm_sa_release);
	sa->x = x;
	x->xso.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	WRITE_ONCE(x->xso.offload_handle, (unsigned long)sa);
	spin_lock_bh(&ask_xfrm_lock);
	list_add(&sa->list, &ask_xfrm_sas);
	spin_unlock_bh(&ask_xfrm_lock);
	return 0;
}

/* Must not sleep. */
static void ask_xfrm_state_delete(struct net_device *dev, struct xfrm_state *x)
{
	struct ask_xfrm_sa *sa = (void *)x->xso.offload_handle;

	if (!sa)
		return;
	WRITE_ONCE(x->xso.offload_handle, 0);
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
		const struct xfrm_state *x = sa->x;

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
	/* XFRM calls the ops without a module reference: never unload again. */
	__module_get(THIS_MODULE);
	ask_pr_info("IPsec packet offload is offered (test only)\n");
}
