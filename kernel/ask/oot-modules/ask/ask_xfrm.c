// SPDX-License-Identifier: GPL-2.0
/*
 * ASK2 - XFRM packet offload. XFRM is the only source of SAs. Not connected to
 * a netdev yet: no port has xfrmdev_ops or advertises NETIF_F_HW_ESP.
 */

#include <linux/kernel.h>
#include <net/xfrm.h>
#include <soc/fsl/caam_esp.h>
#include "include/ask_internal.h"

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

	if (x->xso.type != XFRM_DEV_OFFLOAD_PACKET ||
	    (!encap && x->xso.dir != XFRM_DEV_OFFLOAD_IN) ||
	    x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return -EOPNOTSUPP;
	if (x->id.proto != IPPROTO_ESP || x->props.mode != XFRM_MODE_TUNNEL ||
	    x->props.family != AF_INET || x->inner_mode.family != AF_INET)
		return -EOPNOTSUPP;
	if (!x->aead && (!x->ealg || !x->aalg))
		return -EOPNOTSUPP;
	if (x->props.flags & ~(XFRM_STATE_NOPMTUDISC | XFRM_STATE_AF_UNSPEC) ||
	    x->props.extra_flags || x->encap || x->calg || x->coaddr || x->tfcpad || x->security)
		return -EOPNOTSUPP;
	/* A mark or an inbound interface ID would have to be checked per packet. */
	if (x->mark.m || x->props.smark.m || (!encap && x->if_id))
		return -EOPNOTSUPP;

	*p = (struct caam_esp_params) {
		.encap = encap,
		.spi = x->id.spi,
		.saddr = x->props.saddr.a4,
		.daddr = x->id.daddr.a4,
		.copy_df = !(x->props.flags & XFRM_STATE_NOPMTUDISC),
	};
	/* caam_esp_sa_create() knows which algorithms the SEC has. */
	if (x->aead) {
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

int ask_xfrm_init(void)
{
	ask_pr_dbg("xfrm: init (stub)\n");
	return 0;
}

void ask_xfrm_exit(void)
{
	ask_pr_dbg("xfrm: exit (stub)\n");
}
