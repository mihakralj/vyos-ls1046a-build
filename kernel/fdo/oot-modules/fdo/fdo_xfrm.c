// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - XFRM packet offload. XFRM is the only source of SAs. The SEC does the
 * crypto, the sequence numbers and the replay window; XFRM does the rest for
 * every packet (XFRM_DEV_OFFLOAD_FLAG_CPU). With ipsec_steer:
 *   - Outbound (W1-3 / W1-6a): FMan sends outbound IPv4 TCP/UDP flows to the
 *     SA's SEC queue with 05 PREEMPTIVE_CHECKS (DF=1 PMTUD) + FRAG_DISABLE
 *     (no pre-SEC frag); SEC writes ESP into steer.pool and enqueues to O/H
 *     0x05 where the per-SA G4 ESP record (HXS 12) enforces WAN MTU and
 *     fragments oversize DF=0 ESP frames in hardware before egress TX.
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
#include <linux/ipv6.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <linux/udp.h>
#include <linux/unaligned.h>
#include <linux/version.h>
#include <net/ipv6.h>
#include <net/netfilter/nf_flow_table.h>
#include <net/route.h>
#include <net/xfrm.h>
#include <soc/fsl/bman.h>
#include <soc/fsl/caam_esp.h>
#include <soc/fsl/qman.h>
#include "include/fdo_internal.h"

struct device *fman_get_dev(struct fman *fman);

/* Keep unqualified AES-CCM refused by default (tests/fdo_ipsec_gcm_fallback.py);
 * allow explicit opt-in via fdo.ipsec_ccm_test=1 for W1-6e silicon gating. */
static bool fdo_ipsec_ccm_test;
module_param_named(ipsec_ccm_test, fdo_ipsec_ccm_test, bool, 0644);
MODULE_PARM_DESC(ipsec_ccm_test, "Allow rfc4309(ccm(aes)) IPsec offload (test only)");

/*
 * W1-8: ESP transport mode, off by default. soc/fsl/caam_esp.h defines
 * CAAM_ESP_TRANSPORT when esp_sa.c builds the legacy IPsec (PROTID 01h) PDBs.
 * Those cover IP headers without IPv4 options or IPv6 extension headers; the
 * CAAM driver refuses other frames, and XFRM counts and drops them, until the
 * NH-offset unit of fdo_xfrm_trs_dpovrd() is proven on silicon.
 */
static bool fdo_ipsec_transport;
module_param_named(ipsec_transport, fdo_ipsec_transport, bool, 0444);
MODULE_PARM_DESC(ipsec_transport, "Offer ESP transport-mode packet offload (default: false)");

#ifdef CAAM_ESP_TRANSPORT
#define FDO_CAAM_ESP_TRANSPORT	true
#else
#define FDO_CAAM_ESP_TRANSPORT	false
#endif

static bool fdo_xfrm_transport_on(void)
{
	return FDO_CAAM_ESP_TRANSPORT && READ_ONCE(fdo_ipsec_transport);
}

/*
 * Which XFRM modes the SEC runs. Tunnel: as before. Transport (only when
 * @transport): the inner family is the outer one, no NAT-T (the SEC builds
 * the UDP header on its tunnel protocol only), no AF_UNSPEC selector, and an
 * inbound window of at most 64: ARS 128 on the legacy protocol is unproven.
 */
int fdo_xfrm_mode_check(const struct xfrm_state *x, bool transport)
{
	unsigned int window;

	if (x->id.proto != IPPROTO_ESP ||
	    (x->props.family != AF_INET && x->props.family != AF_INET6))
		return -EOPNOTSUPP;
	switch (x->props.mode) {
	case XFRM_MODE_TUNNEL:
		if (x->inner_mode.family != AF_INET && x->inner_mode.family != AF_INET6)
			return -EOPNOTSUPP;
		return 0;
	case XFRM_MODE_TRANSPORT:
		if (!transport || x->inner_mode.family != x->props.family || x->encap ||
		    (x->props.flags & XFRM_STATE_AF_UNSPEC))
			return -EOPNOTSUPP;
		window = x->replay_esn ? x->replay_esn->replay_window : x->props.replay_window;
		if (x->xso.dir == XFRM_DEV_OFFLOAD_IN && window > 64)
			return -EOPNOTSUPP;
		return 0;
	default:
		return -EOPNOTSUPP;
	}
}
#ifdef FDO_KUNIT_EXPORTS
EXPORT_SYMBOL_GPL(fdo_xfrm_mode_check);
#endif

#ifdef FDO_KUNIT_EXPORTS	/* no caller until the NH offset is proven (above) */
/*
 * Describe the IP header at @iph (@len linear bytes) of a transport frame.
 * Encapsulating, the headers Linux keeps ahead of ESP (ip6_find_1stfragopt():
 * hop-by-hop, routing, destination options before a routing header) stay in
 * the clear and the last next-header byte names the payload. Decapsulating,
 * every option header up to ESP stays, and the byte must name ESP. The SEC
 * reads NH OFFSET 1 as the fixed header's byte (IPv4 9, IPv6 6) and larger
 * values as that many 8-byte units into the IPv6 header (SEC RM 9.1.4.3).
 */
int fdo_xfrm_trs_hdr(const u8 *iph, unsigned int len, u8 family, bool encap,
		     struct fdo_xfrm_trs_hdr *h)
{
	unsigned int off, nh_pos;
	bool rhdr = false;
	u8 nexthdr;

	if (family == AF_INET) {
		if (len < sizeof(struct iphdr) || (iph[0] >> 4) != 4)
			return -EINVAL;
		off = (iph[0] & 0x0f) * 4U;
		if (off < sizeof(struct iphdr) || off > len)
			return -EINVAL;
		nh_pos = offsetof(struct iphdr, protocol);
		nexthdr = iph[nh_pos];
	} else if (family == AF_INET6) {
		if (len < sizeof(struct ipv6hdr) || (iph[0] >> 4) != 6)
			return -EINVAL;
		off = sizeof(struct ipv6hdr);
		nh_pos = offsetof(struct ipv6hdr, nexthdr);
		nexthdr = iph[nh_pos];
		for (;;) {
			if (nexthdr == NEXTHDR_ROUTING)
				rhdr = true;
			else if (nexthdr != NEXTHDR_HOP &&
				 !(nexthdr == NEXTHDR_DEST && (!encap || !rhdr)))
				break;
			if (off + 2 > len)
				return -EINVAL;
			nh_pos = off;
			nexthdr = iph[off];
			off += (iph[off + 1] + 1U) * 8U;
			if (off > FDO_XFRM_TRS_HDR_MAX)
				return -E2BIG;
			if (off > len)
				return -EINVAL;
		}
	} else {
		return -EINVAL;
	}
	if (off > FDO_XFRM_TRS_HDR_MAX)
		return -E2BIG;
	if (!encap && nexthdr != IPPROTO_ESP)
		return -EPROTO;
	h->len = off;
	h->nh_off = nh_pos < sizeof(struct ipv6hdr) ? 1 : nh_pos / 8;
	h->nexthdr = nexthdr;
	return 0;
}
EXPORT_SYMBOL_GPL(fdo_xfrm_trs_hdr);

/* SEC RM table 9-13: OVRD | IP Header Length | NH OFFSET | Next Header (encap) */
u32 fdo_xfrm_trs_dpovrd(const struct fdo_xfrm_trs_hdr *h, bool encap)
{
	return BIT(31) | (u32)h->len << 16 | (u32)h->nh_off << 8 |
	       (encap ? IPPROTO_ESP : 0);
}
EXPORT_SYMBOL_GPL(fdo_xfrm_trs_dpovrd);
#endif /* FDO_KUNIT_EXPORTS */

/*
 * Fill in the SEC's parameters for @x, or refuse it. XFRM does not process the
 * packets of an offloaded SA, so anything the SEC would ignore is refused here.
 * The caller adds the output queue and buffer pool, and must only steer flows
 * whose inner family matches the SA's configured inner_family. An AF_UNSPEC SA
 * names the outer one: outbound, the other family takes the CPU path with
 * DPOVRD; inbound, fdo_steer_in_prepare() decides.
 */
int fdo_xfrm_params(const struct xfrm_state *x, struct caam_esp_params *p)
{
	const struct xfrm_replay_state_esn *esn = x->replay_esn;
	bool encap = x->xso.dir == XFRM_DEV_OFFLOAD_OUT;
	bool aead = false;

	if (x->xso.type != XFRM_DEV_OFFLOAD_PACKET ||
	    (!encap && x->xso.dir != XFRM_DEV_OFFLOAD_IN) ||
	    x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return -EOPNOTSUPP;
	if (fdo_xfrm_mode_check(x, fdo_xfrm_transport_on()))
		return -EOPNOTSUPP;
	/* W1-6e suite allow-list matching esp_sa.c. AES-CCM stays refused by
	 * default (tests/fdo_ipsec_gcm_fallback.py) unless ipsec_ccm_test=1. */
	if (x->aead && !x->ealg && !x->aalg) {
		if (x->aead->alg_icv_len != 64 && x->aead->alg_icv_len != 96 &&
		    x->aead->alg_icv_len != 128)
			return -EOPNOTSUPP;
		if (!strcmp(x->aead->alg_name, "rfc4106(gcm(aes))")) {
			if (x->aead->alg_key_len != 160 &&
			    x->aead->alg_key_len != 224 &&
			    x->aead->alg_key_len != 288)
				return -EOPNOTSUPP;
		} else if (!strcmp(x->aead->alg_name, "rfc4309(ccm(aes))")) {
			if (!READ_ONCE(fdo_ipsec_ccm_test))
				return -EOPNOTSUPP;
			if (x->aead->alg_key_len != 152 &&
			    x->aead->alg_key_len != 216 &&
			    x->aead->alg_key_len != 280)
				return -EOPNOTSUPP;
		} else {
			return -EOPNOTSUPP;
		}
		aead = true;
	} else if (!x->aead && x->ealg && x->aalg) {
		unsigned int auth_block;

		if (!strcmp(x->ealg->alg_name, "cbc(aes)")) {
			if (x->ealg->alg_key_len != 128 &&
			    x->ealg->alg_key_len != 192 &&
			    x->ealg->alg_key_len != 256)
				return -EOPNOTSUPP;
		} else if (!strcmp(x->ealg->alg_name, "cbc(des3_ede)")) {
			if (x->ealg->alg_key_len != 192)
				return -EOPNOTSUPP;
		} else if (!strcmp(x->ealg->alg_name, "rfc3686(ctr(aes))")) {
			if (x->ealg->alg_key_len != 160 &&
			    x->ealg->alg_key_len != 224 &&
			    x->ealg->alg_key_len != 288)
				return -EOPNOTSUPP;
		} else {
			return -EOPNOTSUPP;
		}

		if (!strcmp(x->aalg->alg_name, "hmac(md5)")) {
			if (x->aalg->alg_trunc_len != 96 &&
			    x->aalg->alg_trunc_len != 128)
				return -EOPNOTSUPP;
			auth_block = 64;
		} else if (!strcmp(x->aalg->alg_name, "hmac(sha1)")) {
			if (x->aalg->alg_trunc_len != 96 &&
			    x->aalg->alg_trunc_len != 160)
				return -EOPNOTSUPP;
			auth_block = 64;
		} else if (!strcmp(x->aalg->alg_name, "hmac(sha256)")) {
			if (x->aalg->alg_trunc_len != 128)
				return -EOPNOTSUPP;
			auth_block = 64;
		} else if (!strcmp(x->aalg->alg_name, "hmac(sha384)")) {
			if (x->aalg->alg_trunc_len != 192)
				return -EOPNOTSUPP;
			auth_block = 128;
		} else if (!strcmp(x->aalg->alg_name, "hmac(sha512)")) {
			if (x->aalg->alg_trunc_len != 256)
				return -EOPNOTSUPP;
			auth_block = 128;
		} else {
			return -EOPNOTSUPP;
		}

		if (!x->aalg->alg_key_len || (x->aalg->alg_key_len % 8) ||
		    x->aalg->alg_key_len / 8 > auth_block)
			return -EOPNOTSUPP;
	} else {
		return -EOPNOTSUPP;
	}
	if (x->props.flags & ~(XFRM_STATE_NOPMTUDISC | XFRM_STATE_AF_UNSPEC |
			       XFRM_STATE_ESN) ||
	    x->props.extra_flags || x->calg || x->coaddr || x->tfcpad || x->security)
		return -EOPNOTSUPP;
	if (x->encap && (x->encap->encap_type != UDP_ENCAP_ESPINUDP ||
			 !x->encap->encap_sport || !x->encap->encap_dport ||
			 x->props.family != AF_INET))
		return -EOPNOTSUPP;
	if ((x->props.flags & XFRM_STATE_ESN) && !esn)
		return -EINVAL;
	if (x->mark.m || x->props.smark.m)
		return -EOPNOTSUPP;

	*p = (struct caam_esp_params) {
		.encap = encap,
		.spi = x->id.spi,
		.outer_v6 = x->props.family == AF_INET6,
		.inner_family = x->inner_mode.family,
		.copy_df = !(x->props.flags & XFRM_STATE_NOPMTUDISC),
	};
#ifdef CAAM_ESP_TRANSPORT
	p->transport = x->props.mode == XFRM_MODE_TRANSPORT;
#endif
	if (p->outer_v6) {
		memcpy(p->saddr6, x->props.saddr.a6, sizeof(p->saddr6));
		memcpy(p->daddr6, x->id.daddr.a6, sizeof(p->daddr6));
	} else {
		p->saddr = x->props.saddr.a4;
		p->daddr = x->id.daddr.a4;
	}
	if (x->encap) {
		p->natt = true;
		p->sport = x->encap->encap_sport;
		p->dport = x->encap->encap_dport;
	}
	if (aead) {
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
	p->esn = !!(x->props.flags & XFRM_STATE_ESN);
	/* Windows above 32 use replay_esn without extended sequence numbers too. */
	if (encap) {
		p->last_seq = esn ? (p->esn ? ((u64)esn->oseq_hi << 32) | esn->oseq
					    : esn->oseq)
				  : x->replay.oseq;
	} else {
		p->last_seq = esn ? (p->esn ? ((u64)esn->seq_hi << 32) | esn->seq
					    : esn->seq)
				  : x->replay.seq;
		p->replay_window = esn ? esn->replay_window : x->props.replay_window;
	}
	return 0;
}

/* W1-7: on by default after cold-DUT2 verification on rolling and trixie. */
static bool fdo_ipsec = true;
module_param_named(ipsec, fdo_ipsec, bool, 0444);
MODULE_PARM_DESC(ipsec, "Offer IPsec packet offload on the FMan ports (default: true)");

/*
 * strongSwan installs IKE bypass policies on every UP interface that offers ESP
 * offload, so a test must be able to keep the management port out.
 */
static unsigned long fdo_ipsec_ports;
module_param_named(ipsec_ports, fdo_ipsec_ports, ulong, 0444);
MODULE_PARM_DESC(ipsec_ports, "With ipsec: bitmask of FMan RX port IDs that offer it (0: all)");

static bool fdo_xfrm_port_offered(unsigned long mask, u8 port)
{
	if (!mask)
		return true;
	return port < BITS_PER_LONG && (mask & (1UL << port));
}

struct fdo_xfrm_oh_natt_root {
	struct list_head list;		/* under fdo_xfrm_esp_lock */
	struct list_head sas;		/* SAs sharing this 5-tuple, under fdo_xfrm_esp_lock */
	u8 wan_port;
	u8 family;
	union {
		__be32 saddr;
		__be32 saddr6[4];
	};
	union {
		__be32 daddr;
		__be32 daddr6[4];
	};
	__be16 sport, dport;
	u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
	u64 fe_token;
	bool del_failed;		/* the record may be gone although fe_token is set */
	u16 mtu;
	unsigned int refcnt;
};

struct fdo_xfrm_in_natt_root {
	struct list_head list;		/* under fdo_xfrm_esp_lock */
	u8 wan_port;
	u8 table_idx;
	u8 family;
	u8 fe_key_len;
	union {
		__be32 saddr;
		__be32 saddr6[4];
	};
	union {
		__be32 daddr;
		__be32 daddr6[4];
	};
	__be16 sport, dport;
	u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
	u64 fe_token;
	u16 used_mask;
};

struct fdo_xfrm_sa {
	struct list_head list;
	struct list_head esp_list;	/* live WAN G4 ESP / NAT-T records, under fdo_xfrm_esp_lock */
	struct list_head oh_esp_list;	/* live O/H 0x05 outbound ESP records, under fdo_xfrm_esp_lock */
	struct list_head oh_natt_node;	/* link on oh_natt_root->sas, under fdo_xfrm_esp_lock */
	struct work_struct work;
	struct caam_esp_sa *sec;
	struct xfrm_state __rcu *x;	/* cleared synchronously on state_delete */
	struct net_device *dev;		/* held while in_steered or out_steered */
	u64 id;				/* names the SA in a flow's key, never reused */
	bool encap;
	bool outer_v6;
	bool natt;
	bool out_steered;
	bool out_esp_record_live;	/* O/H 0x05 outbound ESP/NAT-T record live */
	bool in_steered;
	bool esp_record_live;
	bool natt_del_failed;		/* still owns natt_in_slot, under fdo_xfrm_esp_lock */
	bool in_release_deferred;	/* re-queue release work once natt_del_failed settles */
	bool oh_release_deferred;	/* dev_put + kfree once oh_natt_root->del_failed settles */
	bool to_cp_retained;		/* unwind failed: never kfree(sa) */
	u8 family;
	u8 inner_family;
	u8 wan_port;
	u8 esp_class_idx;
	u8 oh_esp_class_idx;
	u8 natt_in_table_idx;
	u8 natt_in_slot;
	u16 vlan_tag;			/* 1..4094 private SA provenance tag */
	u32 if_id;			/* XFRM interface ID (0 for policy-based) */
	u32 pcpu_num;			/* RFC 9611 XFRMA_SA_PCPU (U32_MAX if none) */
	u16 oh_esp_mtu;			/* WAN MTU programmed on O/H 0x05 row 1 */
	u16 esp_oh;			/* worst-case per-suite ESP expansion bytes */
	__be16 sport, dport;
	union {
		__be32 saddr;
		__be32 saddr6[4];
	};
	union {
		__be32 daddr;
		__be32 daddr6[4];
	};
	__be32 spi;
	u64 esp_fe_token;
	u64 oh_esp_fe_token;
	u8 esp_key[FDO_FE_KEY_SIZE_G4_ESP];
	struct fdo_xfrm_oh_natt_root *oh_natt_root;
	struct fdo_xfrm_in_natt_root *in_natt_root;
	struct qman_fq from_sec;	/* O/H 0x05 input FQ: Context B = to_cp.fqid */
	struct qman_fq to_cp;		/* CPU exception FQ for O/H 0x05 misses */
};

static LIST_HEAD(fdo_xfrm_sas);
static LIST_HEAD(fdo_xfrm_esp_sas);	/* live/deleting WAN G4 ESP / NAT-T records */
static LIST_HEAD(fdo_xfrm_oh_esp_sas);	/* live/deleting O/H 0x05 outbound ESP records */
static LIST_HEAD(fdo_xfrm_oh_natt_roots);	/* shared O/H 0x05 row-0 NAT-T records */
static LIST_HEAD(fdo_xfrm_in_natt_roots);	/* shared WAN 0x06 NAT-T records */
static DEFINE_SPINLOCK(fdo_xfrm_lock);
static DEFINE_MUTEX(fdo_xfrm_esp_lock);	/* serializes WAN + O/H G4 ESP/NAT-T add/del/quiesce */
static DEFINE_IDA(fdo_xfrm_tag_ida);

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
#define STEER_OH_PORT		FDO_IPSEC_OH_PORT
#define STEER_BUF_SIZE		2048
#define STEER_BUFS		4096
#define STEER_TO_CP_CGR_FRAMES	128
#define STEER_CTX_A		0xa000000200000000ULL	/* DPAA RM table 5-20: OVFQ, A1V, A1 = 2 */
#define STEER_FD_ERR_MASK	0xf76ee3e8U		/* FMan RX/O/H errors + SEC SSRC[31:28] */

static bool fdo_ipsec_steer = true;
module_param_named(ipsec_steer, fdo_ipsec_steer, bool, 0444);
MODULE_PARM_DESC(ipsec_steer, "With ipsec: IPv4/IPv6 IPsec flows bypass the CPUs (default: true)");

/*
 * Outbound flows through an XFRM interface (VyOS vti). The kernel (fixes/4100)
 * then skips that interface for them: its TX counters, qdisc and captures do not
 * see the packets, in software either. Inbound SAs with an if_id stay on the
 * CPUs. Read when an SA is installed.
 */
static bool fdo_ipsec_vti;
module_param_named(ipsec_vti, fdo_ipsec_vti, bool, 0444);
MODULE_PARM_DESC(ipsec_vti, "With ipsec_steer: outbound flows through XFRM interfaces bypass the CPUs (default: false)");

/*
 * strongSwan marks its tunnel SAs af-unspec: one SA carries IPv4 and IPv6. The
 * SEC then has to write the EtherType per packet (SEC RM 9.1.9.1), which no
 * board has proven yet. Off: such SAs are not steered inbound. Read when an SA
 * is installed.
 */
static bool fdo_ipsec_in_mixed;
module_param_named(ipsec_in_mixed, fdo_ipsec_in_mixed, bool, 0444);
MODULE_PARM_DESC(ipsec_in_mixed, "With ipsec_steer: inbound SAs for both IP versions (strongSwan) bypass the CPUs (default: false)");

/* Stays 0 if the SEC writes the EtherType. */
static unsigned long fdo_ipsec_in_relabelled;
module_param_named(ipsec_in_relabelled, fdo_ipsec_in_relabelled, ulong, 0444);
MODULE_PARM_DESC(ipsec_in_relabelled, "Decrypted packets whose EtherType a CPU corrected");

static unsigned long fdo_steer_errors;		/* frames from the SEC that reached a CPU */

static DEFINE_MUTEX(steer_lock);
static struct {
	struct bman_pool *pool;
	struct device *fman_dev;
	unsigned int bufs;
	struct qman_fq errors;		/* to a CPU */
	struct qman_cgr to_cp_cgr;	/* shared frame-mode taildrop for all sa->to_cp */
	bool to_cp_cgr_ready;
	u32 channel;			/* of the O/H port, 0: not running */
	u8 oh_esp_class_idx;		/* O/H 0x05 G4 ESP class row (HXS 12) */
	int icid;			/* of all CPU portals */
	atomic_t to_cp_cpu_rr;
	struct {
		struct qman_fq fq;
		u32 tx_fqid;
	} egress[0x12];			/* by the port's Rx hardware ID */
} steer;

static int fdo_steer_errors_get(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%lu\n", READ_ONCE(fdo_steer_errors) + (READ_ONCE(steer.channel) ?
			  fman_pcd_fe_oh_discards(fdo_hw_get_fman(), STEER_OH_PORT) : 0));
}

static const struct kernel_param_ops fdo_steer_errors_ops = {
	.set = param_set_ulong,
	.get = fdo_steer_errors_get,
};
module_param_cb(ipsec_steer_errors, &fdo_steer_errors_ops, &fdo_steer_errors, 0444);
MODULE_PARM_DESC(ipsec_steer_errors, "Frames from the SEC that were not sent");

static void fdo_steer_release_fd(const struct qm_fd *fd)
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

static enum qman_cb_dqrr_result fdo_steer_error(struct qman_portal *portal, struct qman_fq *fq,
						const struct qm_dqrr_entry *dq, bool sched_napi)
{
	const struct qm_fd *fd = &dq->fd;

	WRITE_ONCE(fdo_steer_errors, fdo_steer_errors + 1);	/* one portal */
	pr_warn_ratelimited("fdo: IPsec: frame not sent, status 0x%08x bpid %u length %u\n",
			    be32_to_cpu(fd->status), fd->bpid, qm_fd_get_length(fd));
	fdo_steer_release_fd(fd);
	return qman_cb_dqrr_consume;
}

/* Make the EtherType of the frame at @eth name the IP version that follows it. */
static bool fdo_xfrm_in_fix_proto(u8 *eth)
{
	u8 version = eth[ETH_HLEN] >> 4;
	u16 proto;

	if (version != 4 && version != 6)
		return false;	/* no IP packet: the stack drops it */
	proto = version == 6 ? ETH_P_IPV6 : ETH_P_IP;
	if (get_unaligned_be16(eth + 2 * ETH_ALEN) == proto)
		return false;
	put_unaligned_be16(proto, eth + 2 * ETH_ALEN);
	return true;
}

/*
 * W1-5 O/H 0x05 miss -> CPU exception handler for one inbound steered SA.
 * Always copies into a kernel skb and returns the steer.pool buffer immediately
 * so CPU queues never pin SEC pool buffers. Validates the private 802.1Q SA tag,
 * strips it while preserving both original MACs, attaches an unverified sec_path
 * for full XFRM_POLICY_FWD / local-input verification, and delivers via
 * netif_receive_skb().
 */
static enum qman_cb_dqrr_result fdo_xfrm_in_to_cp(struct qman_portal *portal, struct qman_fq *fq,
						  const struct qm_dqrr_entry *dq, bool sched_napi)
{
	struct fdo_xfrm_sa *sa = container_of(fq, struct fdo_xfrm_sa, to_cp);
	const struct qm_fd *fd = &dq->fd;
	u32 status = be32_to_cpu(fd->status);
	unsigned int off, len, out_len;
	struct xfrm_state *x = NULL;
	struct sec_path *sp;
	struct sk_buff *skb;
	dma_addr_t addr;
	u8 *data;

	if (unlikely(status & STEER_FD_ERR_MASK)) {
		WRITE_ONCE(fdo_steer_errors, READ_ONCE(fdo_steer_errors) + 1);
		pr_warn_ratelimited("fdo: IPsec: inbound to_cp err status 0x%08x\n", status);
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
	fdo_steer_release_fd(fd);

	sp = secpath_set(skb);
	if (unlikely(!sp)) {
		xfrm_state_put(x);
		kfree_skb(skb);
		return qman_cb_dqrr_consume;
	}
	sp->xvec[0] = x;
	sp->len = 1;
	WRITE_ONCE(x->curlft.use_time, ktime_get_real_seconds());

	if (!sa->inner_family && fdo_xfrm_in_fix_proto(skb->data))
		WRITE_ONCE(fdo_ipsec_in_relabelled, READ_ONCE(fdo_ipsec_in_relabelled) + 1);
	skb->protocol = eth_type_trans(skb, sa->dev);
	skb->ip_summed = CHECKSUM_NONE;
	/* Runs in QMan portal hard-IRQ or VDQCR context: netif_rx() defers to backlog NAPI. */
	netif_rx(skb);
	return qman_cb_dqrr_consume;

drop:
	fdo_steer_release_fd(fd);
	return qman_cb_dqrr_consume;
}

#ifdef CONFIG_NET_FDO_DEBUG_FS
/*
 * P0-6 (T-M6-A4) debug-only fault injection: fail every Nth SA or FQ
 * allocation (0 = off). Production builds reject these parameters in
 * kernel/fdo/oot-modules/fdo/ci-build.sh.
 */
static unsigned int fdo_fault_sa_alloc_nth;
module_param_named(fault_sa_alloc_nth, fdo_fault_sa_alloc_nth, uint, 0600);
MODULE_PARM_DESC(fault_sa_alloc_nth,
		 "Debug only: fail every Nth IPsec SA allocation (0=off)");
static atomic_t fdo_fault_sa_alloc_cnt = ATOMIC_INIT(0);

static unsigned int fdo_fault_fq_alloc_nth;
module_param_named(fault_fq_alloc_nth, fdo_fault_fq_alloc_nth, uint, 0600);
MODULE_PARM_DESC(fault_fq_alloc_nth,
		 "Debug only: fail every Nth IPsec steer FQ allocation (0=off)");
static atomic_t fdo_fault_fq_alloc_cnt = ATOMIC_INIT(0);
#endif

static int fdo_steer_fq(struct qman_fq *fq, u32 flags, u16 channel, u64 ctx_a, u32 ctx_b,
			bool use_cgr, u8 cgid)
{
	struct qm_mcc_initfq opts = {};
	int ret;

#ifdef CONFIG_NET_FDO_DEBUG_FS
	{
		unsigned int nth = READ_ONCE(fdo_fault_fq_alloc_nth);

		if (nth && !(atomic_inc_return(&fdo_fault_fq_alloc_cnt) % nth))
			return -ENOMEM;
	}
#endif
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

static int fdo_steer_stop_fq(struct qman_fq *fq, bool drain_sw)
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
static int fdo_steer_start(void)
{
	struct fman *fm = fdo_hw_get_fman();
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
		steer.errors.cb.dqrr = fdo_steer_error;
		ret = fdo_steer_fq(&steer.errors, 0,
				   qman_affine_channel(cpumask_first(qman_affine_cpus())),
				   0, 0, false, 0);
		if (ret)
			return ret;
	}
	{
		/* W1-6a: attach 49B G4 ESP class (HXS 12) on O/H 0x05 while
		 * disabled so outbound ESP frames hit post-SEC fragmentation
		 * (and inbound decrypted frames carrying 802.1Q 0x8100 miss
		 * cleanly to OVFQ -> sa->to_cp). */
		static const u32 oh_esp_gec[8] = {
			0x83FF6E00U,
			0x80FF0B00U,
			0x87FF0B0CU,
			0x8FFF1B08U,
			0x8FFF1B18U,
			0x80FF7200U,
			0x81FF030CU,
			0x80BF0B06U,
		};
		struct fman_pcd_fe_class_cfg oh_esp_cfg = {
			.hxs_slot = 12,
			.key_size = FDO_FE_KEY_SIZE_G4_ESP,
			.hash_mask = 0x3ff,
			.custom_gec = true,
			.patch_word_idx = 0xff,
		};

		memcpy(oh_esp_cfg.gec, oh_esp_gec, sizeof(oh_esp_gec));
		ret = fman_pcd_fe_oh_start_with_class(fm, STEER_OH_PORT,
						      steer.errors.fqid,
						      &oh_esp_cfg,
						      &steer.oh_esp_class_idx,
						      &steer.channel);
	}
	if (ret) {
		steer.channel = 0;
		steer.oh_esp_class_idx = 0;
		return ret;
	}
	fdo_pr_info("IPsec: O/H port 0x%02x checks the SEC's output, ESP row %u, errors to FQ 0x%x, pool %d (%u bufs), to_cp CGR %u (%u frames)\n",
		    STEER_OH_PORT, steer.oh_esp_class_idx, steer.errors.fqid,
		    bman_get_bpid(steer.pool), steer.bufs,
		    steer.to_cp_cgr.cgrid, STEER_TO_CP_CGR_FRAMES);
	return 0;
}

static void fdo_xfrm_build_g4_esp_key(const struct xfrm_state *x,
				      u8 k[FDO_FE_KEY_SIZE_G4_ESP])
{
	bool v6 = x->props.family == AF_INET6;

	memset(k, 0, FDO_FE_KEY_SIZE_G4_ESP);
	memcpy(k + 0, &x->id.spi, 4);
	if (v6) {
		k[4] = 0x00;			/* HT=0x0B invalid -> 0x00 on IPv6 */
		memcpy(k + 13, x->props.saddr.a6, 16);
		memcpy(k + 29, x->id.daddr.a6, 16);
	} else {
		k[4] = 0x45;			/* IPv4 ihl==5 (rejects outer options) */
		memcpy(k + 5, &x->props.saddr.a4, 4);
		memcpy(k + 9, &x->id.daddr.a4, 4);
	}
	k[45] = IPPROTO_ESP;
	put_unaligned_be16(v6 ? ETH_P_IPV6 : ETH_P_IP, k + 46);
	k[48] = 0x00;				/* (byte[6] & 0xBF) == 0; 0x00 on IPv6 */
}

static bool fdo_xfrm_addr_eq(u8 family, const __be32 *a, const __be32 *b)
{
	return family == AF_INET6 ? !memcmp(a, b, 16) : *a == *b;
}

static void fdo_xfrm_addr_copy(u8 family, __be32 *dst, const __be32 *src)
{
	if (family == AF_INET6)
		memcpy(dst, src, 16);
	else
		*dst = *src;
}

static void fdo_xfrm_build_natt_key(u8 table_idx, u8 family,
				    const __be32 *saddr, const __be32 *daddr,
				    __be16 sport, __be16 dport,
				    u8 key_out[FDO_FE_KEY_SIZE_DUAL],
				    u8 *klen_out)
{
	struct fdo_flow_key fk = {};

	if (family == AF_INET6) {
		fk.l3_proto = FDO_FLOW_L3_IPV6;
		memcpy(fk.src_ip, saddr, 16);
		memcpy(fk.dst_ip, daddr, 16);
	} else {
		fk.l3_proto = FDO_FLOW_L3_IPV4;
		memcpy(fk.src_ip, saddr, 4);
		memcpy(fk.dst_ip, daddr, 4);
	}
	fk.l4_proto = IPPROTO_UDP;
	fk.sport = sport;
	fk.dport = dport;
	if (table_idx) {
		fdo_fe_build_key_g4_udp(&fk, key_out);
		*klen_out = FDO_FE_KEY_SIZE_G4_UDP;
	} else {
		fdo_fe_build_key_dual(&fk, key_out);
		*klen_out = FDO_FE_KEY_SIZE_DUAL;
	}
}

static struct fdo_xfrm_in_natt_root *
fdo_xfrm_in_natt_find_locked(u8 wan_port, u8 table_idx, u8 family,
			     const __be32 *saddr, const __be32 *daddr,
			     __be16 sport, __be16 dport)
{
	struct fdo_xfrm_in_natt_root *root;

	list_for_each_entry(root, &fdo_xfrm_in_natt_roots, list) {
		if (root->wan_port == wan_port &&
		    root->table_idx == table_idx &&
		    root->family == family &&
		    fdo_xfrm_addr_eq(family, root->saddr6, saddr) &&
		    fdo_xfrm_addr_eq(family, root->daddr6, daddr) &&
		    root->sport == sport && root->dport == dport)
			return root;
	}
	return NULL;
}

static struct fdo_xfrm_oh_natt_root *
fdo_xfrm_oh_natt_find_locked(u8 wan_port, u8 family,
			     const __be32 *saddr, const __be32 *daddr,
			     __be16 sport, __be16 dport)
{
	struct fdo_xfrm_oh_natt_root *root;

	list_for_each_entry(root, &fdo_xfrm_oh_natt_roots, list) {
		if (root->wan_port == wan_port &&
		    root->family == family &&
		    fdo_xfrm_addr_eq(family, root->saddr6, saddr) &&
		    fdo_xfrm_addr_eq(family, root->daddr6, daddr) &&
		    root->sport == sport && root->dport == dport)
			return root;
	}
	return NULL;
}

/* Give an outbound SA on @dev a queue for FMan. */
static int fdo_steer_params(const struct xfrm_state *x, struct net_device *dev, u8 port,
			    struct fdo_xfrm_sa *sa, struct caam_esp_params *p)
{
	unsigned int wan_mtu = READ_ONCE(dev->mtu);
	u32 tx_fqid;
	int ret;

	/* XFRM does not count steered packets, so it could not keep such a limit. */
	if (x->lft.soft_byte_limit != XFRM_INF || x->lft.hard_byte_limit != XFRM_INF ||
	    x->lft.soft_packet_limit != XFRM_INF || x->lft.hard_packet_limit != XFRM_INF)
		return -EOPNOTSUPP;
	if (wan_mtu < FDO_IPSEC_MIN_MTU || wan_mtu > FDO_IPSEC_MAX_WAN_MTU)
		return -EOPNOTSUPP;
	if (port >= ARRAY_SIZE(steer.egress))
		return -EINVAL;
	ret = fdo_hw_ipsec_tx_fqid(dev, &tx_fqid);
	if (ret)
		return ret;
	mutex_lock(&steer_lock);
	ret = fdo_steer_start();
	if (!ret && !steer.egress[port].fq.fqid) {
		ret = fdo_steer_fq(&steer.egress[port].fq, QMAN_FQ_FLAG_TO_DCPORTAL,
				   steer.channel, STEER_CTX_A, tx_fqid, false, 0);
		steer.egress[port].tx_fqid = tx_fqid;
	}
	if (!ret && steer.egress[port].tx_fqid != tx_fqid)
		ret = -EBUSY;
	if (!ret) {
		p->out_fqid = steer.egress[port].fq.fqid;
		p->bpid = bman_get_bpid(steer.pool);
		p->buf_size = STEER_BUF_SIZE;
		sa->wan_port = port;
		sa->out_steered = true;
		if (!p->natt)
			fdo_xfrm_build_g4_esp_key(x, sa->esp_key);
	}
	mutex_unlock(&steer_lock);
	return ret;
}

/*
 * Check inbound SA eligibility for W1-5 steering (WAN G4 ESP -> SEC -> O/H 0x05 -> to_cp).
 * Refuses VTI (if_id != 0), AF_UNSPEC without ipsec_in_mixed, byte/packet
 * lifetimes, jumbo WAN MTU, ICID mismatch, or ports with bridge L2_DA active.
 */
static int fdo_steer_in_prepare(const struct xfrm_state *x, struct net_device *dev, u8 port,
				struct fdo_xfrm_sa *sa, struct caam_esp_params *p)
{
	bool mixed = x->props.flags & XFRM_STATE_AF_UNSPEC;
	struct fman *fm = fdo_hw_get_fman();
	const cpumask_t *cpus;
	unsigned int cpu_idx;
	int ret, tag, cpu;

	if (!fm)
		return -ENODEV;
	if (x->if_id || (mixed && !fdo_ipsec_in_mixed))
		return -EOPNOTSUPP;
	if (x->lft.soft_byte_limit != XFRM_INF || x->lft.hard_byte_limit != XFRM_INF ||
	    x->lft.soft_packet_limit != XFRM_INF || x->lft.hard_packet_limit != XFRM_INF)
		return -EOPNOTSUPP;
	if (READ_ONCE(dev->mtu) > FDO_IPSEC_MAX_WAN_MTU)
		return -EOPNOTSUPP;

	if (p->natt) {
		struct fdo_xfrm_in_natt_root *root;

		ret = fdo_hw_natt_table_get(port, &sa->natt_in_table_idx);
		if (ret)
			return ret;
		mutex_lock(&fdo_xfrm_esp_lock);
		root = fdo_xfrm_in_natt_find_locked(port, sa->natt_in_table_idx,
						    sa->family,
						    sa->saddr6, sa->daddr6,
						    p->sport, p->dport);
		if (root && root->used_mask == U16_MAX) {
			mutex_unlock(&fdo_xfrm_esp_lock);
			return -ENOSPC;
		}
		mutex_unlock(&fdo_xfrm_esp_lock);
	} else {
		ret = fdo_hw_g4_esp_ensure(port, &sa->esp_class_idx);
		if (ret)
			return ret;
	}

	mutex_lock(&steer_lock);
	ret = fdo_steer_start();
	mutex_unlock(&steer_lock);
	if (ret)
		return ret;

	if (fman_pcd_port_icid(fm, port) != steer.icid)
		return -EXDEV;

	tag = ida_alloc_range(&fdo_xfrm_tag_ida, 1, 4094, GFP_KERNEL);
	if (tag < 0)
		return tag;
	sa->vlan_tag = (u16)tag;

	cpus = qman_affine_cpus();
	cpu_idx = (unsigned int)atomic_inc_return(&steer.to_cp_cpu_rr) % cpumask_weight(cpus);
	cpu = cpumask_nth(cpu_idx, cpus);

	sa->to_cp.cb.dqrr = fdo_xfrm_in_to_cp;
	ret = fdo_steer_fq(&sa->to_cp, 0, qman_affine_channel(cpu), 0, 0,
			   true, steer.to_cp_cgr.cgrid);
	if (ret)
		goto err_tag;

	ret = fdo_steer_fq(&sa->from_sec, QMAN_FQ_FLAG_TO_DCPORTAL, steer.channel,
			   STEER_CTX_A, sa->to_cp.fqid, false, 0);
	if (ret)
		goto err_to_cp;

	p->out_fqid = sa->from_sec.fqid;
	p->bpid = bman_get_bpid(steer.pool);
	p->buf_size = STEER_BUF_SIZE;
	p->vlan_tag = sa->vlan_tag;
	p->inner_any = mixed;
	if (mixed)
		sa->inner_family = 0;	/* flows of either IP version may match */
	sa->wan_port = port;
	sa->in_steered = true;
	if (!p->natt)
		fdo_xfrm_build_g4_esp_key(x, sa->esp_key);
	return 0;

err_to_cp:
	if (fdo_steer_stop_fq(&sa->to_cp, true)) {
		/* Keep sa and vlan_tag permanently so QMan fq_table never UAFs. */
		sa->to_cp_retained = true;
		return ret;
	}
err_tag:
	ida_free(&fdo_xfrm_tag_ida, sa->vlan_tag);
	sa->vlan_tag = 0;
	return ret;
}

static int fdo_xfrm_in_match_sa(const struct flow_offload_tuple *t,
				u64 *in_id, u16 *in_tag, u64 *policy_epoch)
{
	struct flowi fl = {};
	struct fdo_xfrm_sa *sa;
	u64 cand_ids[16];
	u16 cand_tags[16];
	u32 cand_pcpu[16];
	struct xfrm_state *cand_x[16];
	unsigned int n = 0, i, pcpu_matches = 0, non_pcpu_matches = 0;
	u16 family;
	u64 epoch;
	int ret = -EOPNOTSUPP;

	if ((t->l3proto != NFPROTO_IPV4 && t->l3proto != NFPROTO_IPV6) ||
	    (t->l4proto != IPPROTO_TCP && t->l4proto != IPPROTO_UDP))
		return -EOPNOTSUPP;

	if (t->l3proto == NFPROTO_IPV6) {
		family = AF_INET6;
		fl.u.ip6.saddr = t->src_v6;
		fl.u.ip6.daddr = t->dst_v6;
		fl.u.ip6.flowi6_proto = t->l4proto;
		fl.u.ip6.fl6_sport = t->src_port;
		fl.u.ip6.fl6_dport = t->dst_port;
		fl.u.ip6.flowi6_iif = t->iifidx;
	} else {
		family = AF_INET;
		fl.u.ip4.saddr = t->src_v4.s_addr;
		fl.u.ip4.daddr = t->dst_v4.s_addr;
		fl.u.ip4.flowi4_proto = t->l4proto;
		fl.u.ip4.fl4_sport = t->src_port;
		fl.u.ip4.fl4_dport = t->dst_port;
		fl.u.ip4.flowi4_iif = t->iifidx;
	}

	epoch = xfrm_fwd_policy_epoch();

	/* Snapshot candidate live inbound steered SAs on t->iifidx (newest first). */
	spin_lock_bh(&fdo_xfrm_lock);
	list_for_each_entry(sa, &fdo_xfrm_sas, list) {
		struct xfrm_state *x;

		if (n >= ARRAY_SIZE(cand_x))
			break;
		if (!sa->in_steered || !sa->esp_record_live || !sa->dev ||
		    sa->dev->ifindex != t->iifidx ||
		    (sa->inner_family && sa->inner_family != family))
			continue;
		x = rcu_dereference_protected(sa->x, lockdep_is_held(&fdo_xfrm_lock));
		if (!x || x->km.state != XFRM_STATE_VALID ||
		    !refcount_inc_not_zero(&x->refcnt))
			continue;
		cand_ids[n] = sa->id;
		cand_tags[n] = sa->vlan_tag;
		cand_pcpu[n] = sa->pcpu_num;
		cand_x[n] = x;
		n++;
	}
	spin_unlock_bh(&fdo_xfrm_lock);

	for (i = 0; i < n; i++) {
		if (xfrm_flowtable_fwd_check(&init_net, &fl, family, cand_x[i]) ==
		    XFRM_FT_FWD_ALLOW_SA) {
			if (cand_pcpu[i] != U32_MAX)
				pcpu_matches++;
			else
				non_pcpu_matches++;
			if (pcpu_matches > 1 || (pcpu_matches && non_pcpu_matches)) {
				/* Multiple RFC 9611 per-CPU inbound SAs (or a fallback non-pcpu
				 * SA paired with a per-CPU SA) match the same FWD policy with
				 * distinct provenance tags; keep inbound flows on WAN G4 ESP ->
				 * SEC -> to_cp rather than binding a single O/H 0x05 vlan_tag. */
				*in_id = 0;
				*in_tag = 0;
				*policy_epoch = 0;
				ret = -EOPNOTSUPP;
				break;
			}
			if (ret != 0) {
				*in_id = cand_ids[i];
				*in_tag = cand_tags[i];
				*policy_epoch = epoch;
				ret = 0;
			}
		}
	}
	for (i = 0; i < n; i++)
		xfrm_state_put(cand_x[i]);

	return ret;
}

/*
 * The device the replies to an outbound flow come from: the SA's port, or with an
 * if_id the XFRM interface the flow was routed to. RCU read lock held.
 */
static bool fdo_xfrm_out_iif_ok(const struct flow_offload_tuple *t,
				const struct flow_offload_tuple *other,
				const struct xfrm_state *x)
{
	const struct net_device *dev;

	if (!x->if_id)
		return x->xso.dev->ifindex == other->iifidx;
	if (!(x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_IF_FLOW))
		return false;
	dev = dst_dev_rcu(((const struct xfrm_dst *)t->dst_cache)->route);
	return dev != x->xso.dev && dev->ifindex == other->iifidx;
}

/*
 * One direction of a flow the flowtable offers.
 *   - 0 with *id: outbound through that SA.
 *   - 0 with *in_id: inbound through that SA (O/H 0x05 table keyed by *in_tag).
 *   - 0 with both 0: plain non-IPsec flow (verified no XFRM_POLICY_FWD applies).
 *   - negative: must stay in software.
 */
int fdo_xfrm_flow(const struct flow_offload_tuple *t, const struct flow_offload_tuple *other,
		  u64 *id, u64 *in_id, u16 *in_tag, u64 *policy_epoch)
{
	const struct fdo_xfrm_sa *sa;
	const struct xfrm_state *x;
	const struct dst_entry *outer_dst;
	struct flowi fl = {};
	u16 family;
	u64 epoch;
	int ret = -EOPNOTSUPP;

	*id = 0;
	*in_id = 0;
	*in_tag = 0;
	*policy_epoch = 0;

	if (t->l3proto != NFPROTO_IPV4 && t->l3proto != NFPROTO_IPV6)
		return -EOPNOTSUPP;

	epoch = xfrm_fwd_policy_epoch();

	if (t->l3proto == NFPROTO_IPV6) {
		family = AF_INET6;
		fl.u.ip6.saddr = t->src_v6;
		fl.u.ip6.daddr = t->dst_v6;
		fl.u.ip6.flowi6_proto = t->l4proto;
		fl.u.ip6.fl6_sport = t->src_port;
		fl.u.ip6.fl6_dport = t->dst_port;
		fl.u.ip6.flowi6_iif = t->iifidx;
	} else {
		family = AF_INET;
		fl.u.ip4.saddr = t->src_v4.s_addr;
		fl.u.ip4.daddr = t->dst_v4.s_addr;
		fl.u.ip4.flowi4_proto = t->l4proto;
		fl.u.ip4.fl4_sport = t->src_port;
		fl.u.ip4.fl4_dport = t->dst_port;
		fl.u.ip4.flowi4_iif = t->iifidx;
	}

	if (t->xmit_type != FLOW_OFFLOAD_XMIT_XFRM) {
		bool is_nat;

		if (t->l3proto == NFPROTO_IPV6)
			is_nat = !ipv6_addr_equal(&t->src_v6, &other->dst_v6) ||
				 !ipv6_addr_equal(&t->dst_v6, &other->src_v6) ||
				 t->src_port != other->dst_port ||
				 t->dst_port != other->src_port;
		else
			is_nat = t->src_v4.s_addr != other->dst_v4.s_addr ||
				 t->dst_v4.s_addr != other->src_v4.s_addr ||
				 t->src_port != other->dst_port ||
				 t->dst_port != other->src_port;

		/* Post-NAT addresses can match a different XFRM_POLICY_FWD. */
		if (is_nat &&
		    (READ_ONCE(init_net.xfrm.policy_count[XFRM_POLICY_FWD]) ||
		     READ_ONCE(init_net.xfrm.policy_default[XFRM_POLICY_FWD]) ==
		     XFRM_USERPOLICY_BLOCK))
			return -EOPNOTSUPP;

		/* Fast path: no FWD policy and reverse is not XMIT_XFRM. */
		if (other->xmit_type != FLOW_OFFLOAD_XMIT_XFRM &&
		    xfrm_flowtable_fwd_check(&init_net, &fl, family, NULL) ==
		    XFRM_FT_FWD_NONE) {
			*policy_epoch = epoch;
			return 0;
		}
		if (!fdo_ipsec_steer)
			return -EOPNOTSUPP;
		return fdo_xfrm_in_match_sa(t, in_id, in_tag, policy_epoch);
	}

	if (!fdo_ipsec_steer || !t->dst_cache)
		return -EOPNOTSUPP;
	/* W1-6a/W1-6d: TCP and UDP steer via FRAG_DISABLE (LAN->SEC) + O/H 0x05. */
	if (t->l4proto != IPPROTO_TCP && t->l4proto != IPPROTO_UDP)
		return -EOPNOTSUPP;
	/* Reject hub-and-spoke same-WAN-port and FWD-policy-gated outbound flows. */
	if (t->iifidx == other->iifidx)
		return -EOPNOTSUPP;
	if (xfrm_flowtable_fwd_check(&init_net, &fl, family, NULL) != XFRM_FT_FWD_NONE)
		return -EOPNOTSUPP;
	x = dst_xfrm(t->dst_cache);
	if (!x || xfrm_dst_child(t->dst_cache)->xfrm || x->xso.type != XFRM_DEV_OFFLOAD_PACKET ||
	    x->xso.dir != XFRM_DEV_OFFLOAD_OUT)
		return -EOPNOTSUPP;
	outer_dst = xfrm_dst_path(t->dst_cache);
	if (x->props.family == AF_INET &&
	    ((const struct rtable *)outer_dst)->rt_gw_family == AF_INET6)
		return -EOPNOTSUPP;
	rcu_read_lock();
	sa = (void *)READ_ONCE(x->xso.offload_handle);
	if (sa && READ_ONCE(sa->out_esp_record_live) && caam_esp_sa_fqid(sa->sec) &&
	    sa->inner_family == family &&
	    x->xso.dev && x->xso.dev == outer_dst->dev && fdo_xfrm_out_iif_ok(t, other, x) &&
	    (!sa->natt || (x->encap && x->encap->encap_type == UDP_ENCAP_ESPINUDP &&
			   x->encap->encap_sport == sa->sport &&
			   x->encap->encap_dport == sa->dport))) {
		unsigned int wan_mtu = READ_ONCE(x->xso.dev->mtu);

		if (wan_mtu >= FDO_IPSEC_MIN_MTU &&
		    wan_mtu <= FDO_IPSEC_MAX_WAN_MTU &&
		    dst_mtu(outer_dst) >= wan_mtu) {
			*id = sa->id;
			*policy_epoch = epoch;
			ret = 0;
		}
	}
	rcu_read_unlock();
	return ret;
}

/* Caller holds fdo_xfrm_lock. */
static struct fdo_xfrm_sa *fdo_xfrm_find(u64 id)
{
	struct fdo_xfrm_sa *sa;

	list_for_each_entry(sa, &fdo_xfrm_sas, list)
		if (sa->id == id)
			return sa;
	return NULL;
}

bool fdo_xfrm_id_live(u64 id)
{
	struct fdo_xfrm_sa *sa;
	bool live = false;

	spin_lock_bh(&fdo_xfrm_lock);
	sa = fdo_xfrm_find(id);
	if (sa && sa->out_esp_record_live)
		live = true;
	spin_unlock_bh(&fdo_xfrm_lock);
	return live;
}

bool fdo_xfrm_in_id_live(u64 id)
{
	struct fdo_xfrm_sa *sa;
	bool live = false;

	spin_lock_bh(&fdo_xfrm_lock);
	sa = fdo_xfrm_find(id);
	if (sa && sa->in_steered && sa->esp_record_live)
		live = true;
	spin_unlock_bh(&fdo_xfrm_lock);
	return live;
}

bool fdo_xfrm_out_is_v6(u64 id)
{
	struct fdo_xfrm_sa *sa;
	bool v6 = false;

	spin_lock_bh(&fdo_xfrm_lock);
	sa = fdo_xfrm_find(id);
	if (sa && sa->out_esp_record_live)
		v6 = sa->outer_v6;
	spin_unlock_bh(&fdo_xfrm_lock);
	return v6;
}

unsigned int fdo_xfrm_out_max_in_mtu(u64 id)
{
	struct fdo_xfrm_sa *sa;
	unsigned int mtu = 0;

	spin_lock_bh(&fdo_xfrm_lock);
	sa = fdo_xfrm_find(id);
	if (sa && sa->out_esp_record_live) {
		if (sa->esp_oh && sa->esp_oh < FDO_IPSEC_MAX_WAN_MTU)
			mtu = FDO_IPSEC_MAX_WAN_MTU - sa->esp_oh;
		else
			mtu = FDO_IPSEC_MAX_IN_MTU -
			      (sa->outer_v6 ? 20U : 0U) -
			      (sa->natt ? sizeof(struct udphdr) : 0);
	}
	spin_unlock_bh(&fdo_xfrm_lock);
	return mtu;
}

/*
 * The largest packet inbound SA @id can deliver from a port with MTU @mtu: what
 * the MAC admits, less the smallest ESP overhead. esp_oh counts the longest
 * padding, up to 15 bytes more than the shortest. U32_MAX if the SA is gone.
 */
unsigned int fdo_xfrm_in_max_ip(u64 id, unsigned int mtu)
{
	unsigned int max_ip = U32_MAX;
	struct fdo_xfrm_sa *sa;

	spin_lock_bh(&fdo_xfrm_lock);
	sa = fdo_xfrm_find(id);
	if (sa)
		max_ip = fdo_tnl_rx_max_ip(mtu) - (sa->esp_oh - 15U);
	spin_unlock_bh(&fdo_xfrm_lock);
	return max_ip;
}

/* Re-validate inbound SA, tag, and FWD policy epoch under fdo_flow_lifecycle_lock. */
int fdo_xfrm_in_flow_check(u64 id, u16 tag, u64 policy_epoch)
{
	struct fdo_xfrm_sa *sa;
	int ret = -ESTALE;

	if (!id || !tag || policy_epoch != xfrm_fwd_policy_epoch())
		return -ESTALE;
	spin_lock_bh(&fdo_xfrm_lock);
	sa = fdo_xfrm_find(id);
	if (sa && sa->in_steered && sa->esp_record_live && sa->vlan_tag == tag)
		ret = 0;
	spin_unlock_bh(&fdo_xfrm_lock);
	return ret;
}

/*
 * The SA's queue for frames from @in_port. Fails for a deleted SA. The caller holds the
 * flow lifecycle lock until its record is in the table that fdo_flow_xfrm_flush() walks.
 */
int fdo_xfrm_flow_fqid(u64 id, u8 in_port, u32 *fqid)
{
	struct fdo_xfrm_sa *sa;
	int ret = -EOPNOTSUPP;

	/* With another ICID the SEC could send a sequence number twice, see caam_esp.h. */
	if (fman_pcd_port_icid(fdo_hw_get_fman(), in_port) != steer.icid)
		return ret;
	spin_lock_bh(&fdo_xfrm_lock);
	sa = fdo_xfrm_find(id);
	if (sa && sa->out_esp_record_live && caam_esp_sa_fqid(sa->sec)) {
		*fqid = caam_esp_sa_fqid(sa->sec);
		ret = 0;
	}
	spin_unlock_bh(&fdo_xfrm_lock);
	return ret;
}

/* A failed delete is over: drop the retired SAs that were kept for it. */
static void fdo_xfrm_oh_natt_settled_locked(struct fdo_xfrm_oh_natt_root *root)
{
	struct fdo_xfrm_sa *s, *tmp;

	if (!root->del_failed)
		return;
	root->del_failed = false;
	list_for_each_entry_safe(s, tmp, &root->sas, oh_natt_node) {
		bool release = s->oh_release_deferred;

		if (!release && (rcu_access_pointer(s->x) || s->sec || s->dev))
			continue;
		list_del_init(&s->oh_natt_node);
		s->oh_natt_root = NULL;
		s->oh_release_deferred = false;
		root->refcnt--;
		if (release) {
			if (s->dev)
				dev_put(s->dev);
			kfree(s);
		}
	}
}

/* Delete @root's record; @root itself stays.  A delete that fails may already
 * have unlinked the record: del_failed keeps new SAs off it until a later
 * delete succeeds. */
static int fdo_xfrm_oh_natt_unprogram_locked(struct fdo_xfrm_oh_natt_root *root)
{
	struct fman *fm = fdo_hw_get_fman();
	int rc = 0;

	if (root->fe_token)
		rc = fm ? fman_pcd_fe_flow_del_identified(fm, STEER_OH_PORT,
							  root->fe_key,
							  sizeof(root->fe_key),
							  FMAN_PCD_FE_OWNER_FDO,
							  root->fe_token) : -ENODEV;
	if (rc && rc != -ENOENT && rc != -ESTALE) {
		root->del_failed = true;
		return rc;
	}
	root->fe_token = 0;
	root->mtu = 0;
	fdo_xfrm_oh_natt_settled_locked(root);
	return 0;
}

static int fdo_xfrm_oh_natt_program_root_locked(struct fdo_xfrm_oh_natt_root *root,
						unsigned int wan_mtu)
{
	struct fman *fm = fdo_hw_get_fman();
	struct fman_pcd_fe_flow_action act = {};
	unsigned long enq_off = fdo_hw_get_enq_fe_off();
	struct fdo_xfrm_sa *s;
	u32 tx_fqid;
	u64 tok;
	int ret;

	if (!fm || !enq_off || root->wan_port >= ARRAY_SIZE(steer.egress))
		return -ENODEV;
	tx_fqid = steer.egress[root->wan_port].tx_fqid;
	if (!tx_fqid)
		return -ENODEV;
	if (wan_mtu < FDO_IPSEC_MIN_MTU || wan_mtu > FDO_IPSEC_MAX_WAN_MTU)
		return -EMSGSIZE;

	tok = fman_pcd_fe_alloc_token();
	if (!tok)
		return -ENOMEM;
	act.table_idx = 0;
	memcpy(act.key, root->fe_key, sizeof(root->fe_key));
	act.key_size = sizeof(root->fe_key);
	act.enq_off = enq_off;
	act.rx_fqid = tx_fqid;
	if (root->family == AF_INET6) {
		act.egress_mtu = 0;
		act.vlan_flags = 0;
	} else {
		act.egress_mtu = wan_mtu;
		act.vlan_flags = FMAN_PCD_VLANF_OH_FRAG;
	}
	act.flags = FMAN_PCD_FE_OWNER_FDO;
	act.owner_token = tok;
	ret = fman_pcd_fe_flow_add(fm, STEER_OH_PORT, &act);
	if (ret) {
		/* F-219 may have evicted the old record before failing. */
		list_for_each_entry(s, &root->sas, oh_natt_node) {
			spin_lock_bh(&fdo_xfrm_lock);
			WRITE_ONCE(s->out_esp_record_live, false);
			spin_unlock_bh(&fdo_xfrm_lock);
		}
		root->fe_token = 0;
		root->mtu = 0;
		fdo_xfrm_oh_natt_settled_locked(root);
		return ret;
	}
	root->fe_token = tok;
	root->mtu = wan_mtu;
	fdo_xfrm_oh_natt_settled_locked(root);
	return 0;
}

static int fdo_xfrm_oh_natt_add_locked(struct fdo_xfrm_sa *sa,
				       unsigned int wan_mtu)
{
	struct fdo_xfrm_oh_natt_root *root;
	int ret;

	if (wan_mtu < FDO_IPSEC_MIN_MTU || wan_mtu > FDO_IPSEC_MAX_WAN_MTU)
		return -EMSGSIZE;

	root = fdo_xfrm_oh_natt_find_locked(sa->wan_port, sa->family,
					    sa->saddr6, sa->daddr6,
					    sa->sport, sa->dport);
	if (root && root->del_failed) {
		ret = fdo_xfrm_oh_natt_unprogram_locked(root);
		if (ret)
			return ret;
	}
	if (!root) {
		root = kzalloc(sizeof(*root), GFP_KERNEL);
		if (!root)
			return -ENOMEM;
		INIT_LIST_HEAD(&root->sas);
		root->wan_port = sa->wan_port;
		root->family = sa->family;
		fdo_xfrm_addr_copy(sa->family, root->saddr6, sa->saddr6);
		fdo_xfrm_addr_copy(sa->family, root->daddr6, sa->daddr6);
		root->sport = sa->sport;
		root->dport = sa->dport;
		{
			u8 klen = 0;

			fdo_xfrm_build_natt_key(0, sa->family,
						sa->saddr6, sa->daddr6,
						sa->sport, sa->dport,
						root->fe_key, &klen);
		}
		ret = fdo_xfrm_oh_natt_program_root_locked(root, wan_mtu);
		if (ret) {
			kfree(root);
			return ret;
		}
		list_add(&root->list, &fdo_xfrm_oh_natt_roots);
	} else if (!root->fe_token || root->mtu != wan_mtu) {
		if (root->fe_token && wan_mtu < root->mtu) {
			struct fdo_xfrm_sa *s;

			root->refcnt++;		/* pin across unlock */
			list_for_each_entry(s, &root->sas, oh_natt_node) {
				spin_lock_bh(&fdo_xfrm_lock);
				WRITE_ONCE(s->out_esp_record_live, false);
				spin_unlock_bh(&fdo_xfrm_lock);
			}
			mutex_unlock(&fdo_xfrm_esp_lock);
			for (;;) {
				bool need_reflush = false;
				int frc = fdo_flow_xfrm_flush_outbound();

				if (frc) {
					mutex_lock(&fdo_xfrm_esp_lock);
					if (--root->refcnt == 0) {
						int drc = fdo_xfrm_oh_natt_unprogram_locked(root);

						if (drc)
							fdo_pr_warn("IPsec: O/H 0x05 NAT-T unwind delete failed (%d)\n",
								    drc);
						if (!root->fe_token) {
							list_del(&root->list);
							kfree(root);
						}
					}
					return frc;
				}
				msleep(20);
				synchronize_net();
				mutex_lock(&fdo_xfrm_esp_lock);
				list_for_each_entry(s, &root->sas, oh_natt_node) {
					bool raced_live;

					spin_lock_bh(&fdo_xfrm_lock);
					raced_live = READ_ONCE(s->out_esp_record_live);
					if (raced_live)
						WRITE_ONCE(s->out_esp_record_live, false);
					spin_unlock_bh(&fdo_xfrm_lock);
					if (raced_live)
						need_reflush = true;
				}
				if (!need_reflush)
					break;
				mutex_unlock(&fdo_xfrm_esp_lock);
			}
			ret = fdo_xfrm_oh_natt_program_root_locked(root, wan_mtu);
			if (ret) {
				if (--root->refcnt == 0) {
					int drc = fdo_xfrm_oh_natt_unprogram_locked(root);

					if (drc)
						fdo_pr_warn("IPsec: O/H 0x05 NAT-T unwind delete failed (%d)\n",
							    drc);
					if (!root->fe_token) {
						list_del(&root->list);
						kfree(root);
					}
				}
				return ret;
			}
			list_for_each_entry(s, &root->sas, oh_natt_node) {
				if (rcu_access_pointer(s->x)) {
					spin_lock_bh(&fdo_xfrm_lock);
					WRITE_ONCE(s->out_esp_record_live, true);
					spin_unlock_bh(&fdo_xfrm_lock);
				}
			}
			sa->oh_natt_root = root;
			list_add(&sa->oh_natt_node, &root->sas);
			spin_lock_bh(&fdo_xfrm_lock);
			WRITE_ONCE(sa->out_esp_record_live, true);
			spin_unlock_bh(&fdo_xfrm_lock);
			return 0;
		}
		ret = fdo_xfrm_oh_natt_program_root_locked(root, wan_mtu);
		if (ret) {
			if (!root->refcnt && !root->fe_token) {
				list_del(&root->list);
				kfree(root);
			}
			return ret;
		}
		{
			struct fdo_xfrm_sa *s;

			list_for_each_entry(s, &root->sas, oh_natt_node) {
				if (rcu_access_pointer(s->x)) {
					spin_lock_bh(&fdo_xfrm_lock);
					WRITE_ONCE(s->out_esp_record_live, true);
					spin_unlock_bh(&fdo_xfrm_lock);
				}
			}
		}
	}

	sa->oh_natt_root = root;
	root->refcnt++;
	list_add(&sa->oh_natt_node, &root->sas);
	spin_lock_bh(&fdo_xfrm_lock);
	WRITE_ONCE(sa->out_esp_record_live, true);
	spin_unlock_bh(&fdo_xfrm_lock);
	return 0;
}

static int fdo_xfrm_del_oh_esp_record(struct fdo_xfrm_sa *sa)
{
	struct fman *fm = fdo_hw_get_fman();
	int rc = 0;

	mutex_lock(&fdo_xfrm_esp_lock);
	if (sa->natt) {
		struct fdo_xfrm_oh_natt_root *root = sa->oh_natt_root;

		if (root) {
			spin_lock_bh(&fdo_xfrm_lock);
			WRITE_ONCE(sa->out_esp_record_live, false);
			spin_unlock_bh(&fdo_xfrm_lock);
			if (root->refcnt > 1) {
				list_del_init(&sa->oh_natt_node);
				sa->oh_natt_root = NULL;
				root->refcnt--;
			} else {
				rc = fdo_xfrm_oh_natt_unprogram_locked(root);
				if (!rc) {
					list_del_init(&sa->oh_natt_node);
					sa->oh_natt_root = NULL;
					root->refcnt = 0;
					list_del(&root->list);
					kfree(root);
				}
			}
		}
		mutex_unlock(&fdo_xfrm_esp_lock);
		return rc;
	}
	if (sa->oh_esp_fe_token) {
		rc = fm ? fman_pcd_fe_class_flow_del_identified(fm, STEER_OH_PORT,
								sa->oh_esp_class_idx,
								sa->esp_key,
								sizeof(sa->esp_key),
								FMAN_PCD_FE_OWNER_FDO,
								sa->oh_esp_fe_token) : -ENODEV;
		if (rc == 0 || rc == -ENOENT || rc == -ESTALE) {
			list_del_init(&sa->oh_esp_list);
			spin_lock_bh(&fdo_xfrm_lock);
			WRITE_ONCE(sa->out_esp_record_live, false);
			spin_unlock_bh(&fdo_xfrm_lock);
			sa->oh_esp_fe_token = 0;
			sa->oh_esp_mtu = 0;
			rc = 0;
		}
	}
	mutex_unlock(&fdo_xfrm_esp_lock);
	return rc;
}

/* Caller holds fdo_xfrm_esp_lock. Programs or updates O/H 0x05 row-1 outbound
 * ESP fragmentation record. If updating an existing record fails after F-219
 * eviction, clears out_esp_record_live and removes from fdo_xfrm_oh_esp_sas. */
static int fdo_xfrm_oh_esp_program_locked(struct fdo_xfrm_sa *sa,
					  unsigned int wan_mtu, bool update)
{
	struct fman *fm = fdo_hw_get_fman();
	struct fman_pcd_fe_flow_action act = {};
	unsigned long enq_off = fdo_hw_get_enq_fe_off();
	u32 tx_fqid;
	u64 tok;
	int ret;

	if (!fm || !enq_off || !steer.oh_esp_class_idx ||
	    sa->wan_port >= ARRAY_SIZE(steer.egress))
		return -ENODEV;
	tx_fqid = steer.egress[sa->wan_port].tx_fqid;
	if (!tx_fqid)
		return -ENODEV;
	if (wan_mtu < FDO_IPSEC_MIN_MTU || wan_mtu > FDO_IPSEC_MAX_WAN_MTU)
		return -EMSGSIZE;

	if (!update) {
		struct fdo_xfrm_sa *dup;

		list_for_each_entry(dup, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
			if (!memcmp(dup->esp_key, sa->esp_key, sizeof(sa->esp_key)))
				return -EEXIST;
		}
	}

	tok = fman_pcd_fe_alloc_token();
	if (!tok)
		return -ENOMEM;
	act.table_idx = steer.oh_esp_class_idx;
	memcpy(act.key, sa->esp_key, sizeof(sa->esp_key));
	act.key_size = sizeof(sa->esp_key);
	act.enq_off = enq_off;
	act.rx_fqid = tx_fqid;
	if (sa->outer_v6) {
		act.egress_mtu = 0;
		act.vlan_flags = 0;
	} else {
		act.egress_mtu = wan_mtu;
		act.vlan_flags = FMAN_PCD_VLANF_OH_FRAG;
	}
	act.flags = FMAN_PCD_FE_OWNER_FDO;
	act.owner_token = tok;
	ret = fman_pcd_fe_flow_add(fm, STEER_OH_PORT, &act);
	if (ret) {
		if (update) {
			/* F-219 may have evicted the old record before failing. */
			list_del_init(&sa->oh_esp_list);
			spin_lock_bh(&fdo_xfrm_lock);
			WRITE_ONCE(sa->out_esp_record_live, false);
			spin_unlock_bh(&fdo_xfrm_lock);
			sa->oh_esp_fe_token = 0;
			sa->oh_esp_mtu = 0;
		}
		return ret;
	}
	sa->oh_esp_class_idx = steer.oh_esp_class_idx;
	sa->oh_esp_fe_token = tok;
	sa->oh_esp_mtu = wan_mtu;
	if (!update)
		list_add(&sa->oh_esp_list, &fdo_xfrm_oh_esp_sas);
	spin_lock_bh(&fdo_xfrm_lock);
	WRITE_ONCE(sa->out_esp_record_live, true);
	spin_unlock_bh(&fdo_xfrm_lock);
	return 0;
}

static int fdo_xfrm_in_natt_del_locked(struct fdo_xfrm_sa *sa);

/* A failed delete may already have unlinked the FMan record, so a new record
 * would hand out a slot of @root that its old SA still owns.  Complete such
 * deletes first; may free @root. */
static int fdo_xfrm_in_natt_settle_locked(struct fdo_xfrm_in_natt_root *root)
{
	struct fdo_xfrm_sa *old, *tmp;

	list_for_each_entry_safe(old, tmp, &fdo_xfrm_esp_sas, esp_list) {
		int rc;

		if (old->in_natt_root != root || !old->natt_del_failed)
			continue;
		rc = fdo_xfrm_in_natt_del_locked(old);
		if (rc)
			return rc;
	}
	return 0;
}

static int fdo_xfrm_in_natt_add_locked(struct fdo_xfrm_sa *sa)
{
	struct fman *fm = fdo_hw_get_fman();
	struct fdo_xfrm_in_natt_root *root;
	struct fdo_xfrm_sa *dup;
	bool root_new = false;
	u8 slot = 0;
	int ret;

	/* First, or an SA whose delete failed blocks its own SPI. */
	root = fdo_xfrm_in_natt_find_locked(sa->wan_port, sa->natt_in_table_idx,
					    sa->family, sa->saddr6, sa->daddr6,
					    sa->sport, sa->dport);
	if (root) {
		ret = fdo_xfrm_in_natt_settle_locked(root);
		if (ret)
			return ret;
		root = fdo_xfrm_in_natt_find_locked(sa->wan_port,
						    sa->natt_in_table_idx,
						    sa->family, sa->saddr6,
						    sa->daddr6, sa->sport,
						    sa->dport);
	}
	list_for_each_entry(dup, &fdo_xfrm_esp_sas, esp_list) {
		if (dup->wan_port == sa->wan_port && dup->natt &&
		    dup->natt_in_table_idx == sa->natt_in_table_idx &&
		    dup->family == sa->family &&
		    fdo_xfrm_addr_eq(sa->family, dup->saddr6, sa->saddr6) &&
		    fdo_xfrm_addr_eq(sa->family, dup->daddr6, sa->daddr6) &&
		    dup->sport == sa->sport && dup->dport == sa->dport &&
		    dup->spi == sa->spi)
			return -EEXIST;
	}
	if (!sa->dev || READ_ONCE(sa->dev->mtu) > FDO_IPSEC_MAX_WAN_MTU)
		return -EMSGSIZE;
	if (!fm || !caam_esp_sa_fqid(sa->sec))
		return -ENODEV;

	if (!root) {
		u64 tok = fman_pcd_fe_alloc_token();

		if (!tok)
			return -ENOMEM;
		root = kzalloc(sizeof(*root), GFP_KERNEL);
		if (!root)
			return -ENOMEM;
		root->wan_port = sa->wan_port;
		root->table_idx = sa->natt_in_table_idx;
		root->family = sa->family;
		fdo_xfrm_addr_copy(sa->family, root->saddr6, sa->saddr6);
		fdo_xfrm_addr_copy(sa->family, root->daddr6, sa->daddr6);
		root->sport = sa->sport;
		root->dport = sa->dport;
		root->fe_token = tok;
		fdo_xfrm_build_natt_key(root->table_idx, sa->family,
					sa->saddr6, sa->daddr6,
					sa->sport, sa->dport,
					root->fe_key, &root->fe_key_len);
		root_new = true;
	} else if (root->used_mask == U16_MAX) {
		return -ENOSPC;
	}

	ret = fman_pcd_fe_natt_add(fm, sa->wan_port, root->table_idx,
				   root->fe_key, root->fe_key_len,
				   FMAN_PCD_FE_OWNER_FDO, root->fe_token,
				   sa->spi, caam_esp_sa_fqid(sa->sec), &slot);
	if (ret) {
		if (root_new)
			kfree(root);
		return ret;
	}
	if (root_new)
		list_add(&root->list, &fdo_xfrm_in_natt_roots);
	root->used_mask |= BIT(slot);
	sa->in_natt_root = root;
	sa->natt_in_slot = slot;
	sa->esp_fe_token = root->fe_token;
	list_add(&sa->esp_list, &fdo_xfrm_esp_sas);
	spin_lock_bh(&fdo_xfrm_lock);
	sa->esp_record_live = true;
	spin_unlock_bh(&fdo_xfrm_lock);
	return 0;
}

static int fdo_xfrm_in_natt_del_locked(struct fdo_xfrm_sa *sa)
{
	struct fman *fm = fdo_hw_get_fman();
	struct fdo_xfrm_in_natt_root *root = sa->in_natt_root;
	int rc;

	if (!root || !sa->esp_fe_token)
		return 0;
	rc = fm ? fman_pcd_fe_natt_del(fm, sa->wan_port, root->table_idx,
				       root->fe_key, root->fe_key_len,
				       FMAN_PCD_FE_OWNER_FDO, root->fe_token,
				       sa->natt_in_slot) : -ENODEV;
	if (rc == 0 || rc == -ENOENT || rc == -ESTALE) {
		list_del_init(&sa->esp_list);
		spin_lock_bh(&fdo_xfrm_lock);
		sa->esp_record_live = false;
		spin_unlock_bh(&fdo_xfrm_lock);
		sa->esp_fe_token = 0;
		sa->in_natt_root = NULL;
		sa->natt_del_failed = false;
		root->used_mask &= ~BIT(sa->natt_in_slot);
		if (!root->used_mask) {
			list_del(&root->list);
			kfree(root);
		}
		if (sa->in_release_deferred) {
			sa->in_release_deferred = false;
			queue_work(fdo_walk_wq, &sa->work);
		}
		rc = 0;
	} else {
		sa->natt_del_failed = true;
	}
	return rc;
}

static int fdo_xfrm_del_esp_record(struct fdo_xfrm_sa *sa)
{
	struct fman *fm = fdo_hw_get_fman();
	int rc = 0;

	mutex_lock(&fdo_xfrm_esp_lock);
	if (sa->natt) {
		rc = fdo_xfrm_in_natt_del_locked(sa);
		mutex_unlock(&fdo_xfrm_esp_lock);
		return rc;
	}
	if (sa->esp_fe_token) {
		rc = fm ? fman_pcd_fe_class_flow_del_identified(fm, sa->wan_port,
								sa->esp_class_idx,
								sa->esp_key,
								sizeof(sa->esp_key),
								FMAN_PCD_FE_OWNER_FDO,
								sa->esp_fe_token) : -ENODEV;
		if (rc == 0 || rc == -ENOENT || rc == -ESTALE) {
			list_del_init(&sa->esp_list);
			spin_lock_bh(&fdo_xfrm_lock);
			sa->esp_record_live = false;
			spin_unlock_bh(&fdo_xfrm_lock);
			sa->esp_fe_token = 0;
			rc = 0;
		}
	}
	mutex_unlock(&fdo_xfrm_esp_lock);
	return rc;
}

/*
 * Called by fdo_hw_offload_quiesce_port_owners(), fdo_hw_netdev_event(),
 * and (inbound-only) on NETDEV_CHANGEMTU exceeding steer buffer headroom.
 * Withdraws WAN G4 ESP class records on @hw_port_id (including deleting SAs
 * still pending fdo_xfrm_sa_release), optionally withdraws outbound O/H 0x05
 * records, and flushes/drains dependent O/H 0x05 flows.
 */
static int fdo_xfrm_port_quiesce_scope(u8 hw_port_id, bool include_outbound)
{
	struct fman *fm = fdo_hw_get_fman();
	struct fdo_xfrm_sa *sa, *tmp;
	struct fdo_xfrm_oh_natt_root *root, *rtmp;
	unsigned int touched = 0, out_touched = 0;
	int rc = 0;

	mutex_lock(&fdo_xfrm_esp_lock);
	list_for_each_entry_safe(sa, tmp, &fdo_xfrm_esp_sas, esp_list) {
		int drc;

		if (sa->wan_port != hw_port_id || !sa->esp_fe_token)
			continue;
		touched++;
		if (sa->natt)
			drc = fdo_xfrm_in_natt_del_locked(sa);
		else {
			drc = fm ? fman_pcd_fe_class_flow_del_identified(fm, hw_port_id,
									 sa->esp_class_idx,
									 sa->esp_key,
									 sizeof(sa->esp_key),
									 FMAN_PCD_FE_OWNER_FDO,
									 sa->esp_fe_token) : -ENODEV;
			if (drc == 0 || drc == -ENOENT || drc == -ESTALE) {
				list_del_init(&sa->esp_list);
				spin_lock_bh(&fdo_xfrm_lock);
				sa->esp_record_live = false;
				spin_unlock_bh(&fdo_xfrm_lock);
				sa->esp_fe_token = 0;
				drc = 0;
			}
		}
		if (drc && !rc)
			rc = drc;
	}
	if (include_outbound) {
		/* Mark outbound SAs on this WAN port non-live first so LAN flows
		 * flush before we withdraw their O/H 0x05 records. */
		list_for_each_entry(sa, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
			if (sa->wan_port != hw_port_id || !sa->oh_esp_fe_token)
				continue;
			out_touched++;
			spin_lock_bh(&fdo_xfrm_lock);
			WRITE_ONCE(sa->out_esp_record_live, false);
			spin_unlock_bh(&fdo_xfrm_lock);
		}
		list_for_each_entry(root, &fdo_xfrm_oh_natt_roots, list) {
			if (root->wan_port != hw_port_id || !root->fe_token)
				continue;
			out_touched++;
			list_for_each_entry(sa, &root->sas, oh_natt_node) {
				spin_lock_bh(&fdo_xfrm_lock);
				WRITE_ONCE(sa->out_esp_record_live, false);
				spin_unlock_bh(&fdo_xfrm_lock);
			}
		}
	}
	mutex_unlock(&fdo_xfrm_esp_lock);
	if (touched || out_touched) {
		int frc = fdo_flow_xfrm_flush_all(false);

		if (frc) {
			if (!rc)
				rc = frc;
			return rc;
		}
		msleep(20);
		synchronize_net();
	}
	if (include_outbound && (touched || out_touched)) {
		for (;;) {
			bool need_reflush = false;

			mutex_lock(&fdo_xfrm_esp_lock);
			list_for_each_entry(sa, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
				bool raced_live;

				if (sa->wan_port != hw_port_id || !sa->oh_esp_fe_token)
					continue;
				spin_lock_bh(&fdo_xfrm_lock);
				raced_live = READ_ONCE(sa->out_esp_record_live);
				if (raced_live)
					WRITE_ONCE(sa->out_esp_record_live, false);
				spin_unlock_bh(&fdo_xfrm_lock);
				if (raced_live)
					need_reflush = true;
			}
			list_for_each_entry(root, &fdo_xfrm_oh_natt_roots, list) {
				if (root->wan_port != hw_port_id || !root->fe_token)
					continue;
				list_for_each_entry(sa, &root->sas, oh_natt_node) {
					bool raced_live;

					spin_lock_bh(&fdo_xfrm_lock);
					raced_live = READ_ONCE(sa->out_esp_record_live);
					if (raced_live)
						WRITE_ONCE(sa->out_esp_record_live, false);
					spin_unlock_bh(&fdo_xfrm_lock);
					if (raced_live)
						need_reflush = true;
				}
			}
			if (!need_reflush)
				break;
			mutex_unlock(&fdo_xfrm_esp_lock);
			{
				int frc = fdo_flow_xfrm_flush_all(false);

				if (frc)
					return rc ?: frc;
			}
			msleep(20);
			synchronize_net();
		}
		list_for_each_entry_safe(sa, tmp, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
			int drc;

			if (sa->wan_port != hw_port_id || !sa->oh_esp_fe_token)
				continue;
			drc = fm ? fman_pcd_fe_class_flow_del_identified(fm, STEER_OH_PORT,
									 sa->oh_esp_class_idx,
									 sa->esp_key,
									 sizeof(sa->esp_key),
									 FMAN_PCD_FE_OWNER_FDO,
									 sa->oh_esp_fe_token) : -ENODEV;
			if (drc == 0 || drc == -ENOENT || drc == -ESTALE) {
				list_del_init(&sa->oh_esp_list);
				sa->oh_esp_fe_token = 0;
				sa->oh_esp_mtu = 0;
			} else if (!rc) {
				rc = drc;
			}
		}
		list_for_each_entry_safe(root, rtmp, &fdo_xfrm_oh_natt_roots, list) {
			int drc;

			if (root->wan_port != hw_port_id || !root->fe_token)
				continue;
			drc = fdo_xfrm_oh_natt_unprogram_locked(root);
			if (!drc) {
				if (!root->refcnt) {
					list_del(&root->list);
					kfree(root);
				}
			} else if (!rc) {
				rc = drc;
			}
		}
		mutex_unlock(&fdo_xfrm_esp_lock);
	}
	return rc;
}

int fdo_xfrm_port_quiesce(u8 hw_port_id)
{
	return fdo_xfrm_port_quiesce_scope(hw_port_id, true);
}

static void fdo_xfrm_policy_changed_cb(void)
{
	(void)fdo_flow_xfrm_flush_all(true);
	fdo_mc_recheck();
}

static void fdo_xfrm_sa_release(struct work_struct *work)
{
	struct fdo_xfrm_sa *sa = container_of(work, struct fdo_xfrm_sa, work);
	int i, ret = 0;

	synchronize_net();	/* fdo_xfrm_output(), _input(), _flow(), and to_cp RCU */

	if (sa->in_steered) {
		/* Step 1: withdraw WAN G4 ESP class record (stop WAN -> TO_SEC). */
		ret = fdo_xfrm_del_esp_record(sa);
		if (ret) {
			mutex_lock(&fdo_xfrm_esp_lock);
			if (sa->natt && sa->natt_del_failed)
				sa->in_release_deferred = true;
			else if (sa->natt && !sa->esp_fe_token)
				ret = 0;
			mutex_unlock(&fdo_xfrm_esp_lock);
			if (ret) {
				fdo_pr_warn("IPsec: WAN ESP record delete failed (%d), retaining SA/tag %u\n",
					    ret, sa->vlan_tag);
				return;
			}
		}
		/* Step 2: flush all O/H 0x05 flows (including pending & orphan check). */
		for (i = 0; (ret = fdo_flow_xfrm_flush_all(false)) && i < 10; i++)
			msleep(1000);
		if (ret) {
			fdo_pr_warn("IPsec: O/H 0x05 flows/orphans remain (%d), retaining SA/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		/* Step 3: drain TO_SEC queues and wait for SEC idle / watchdog proof. */
		ret = caam_esp_sa_destroy(sa->sec);
		if (ret) {
			fdo_pr_warn("IPsec: SEC teardown failed (%d), retaining FQs/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		/* Step 4a: stop and destroy O/H 0x05 input FQ (from_sec). */
		ret = fdo_steer_stop_fq(&sa->from_sec, false);
		if (ret) {
			fdo_pr_warn("IPsec: from_sec FQ stop failed (%d), retaining to_cp/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		/* Step 4b: allow in-flight O/H 0x05 tasks to finish before stopping to_cp. */
		msleep(20);
		synchronize_net();
		/* Step 4c: retire, volatile-drain, OOS, and destroy CPU to_cp FQ. */
		ret = fdo_steer_stop_fq(&sa->to_cp, true);
		if (ret) {
			fdo_pr_warn("IPsec: to_cp FQ stop failed (%d), retaining SA/tag %u\n",
				    ret, sa->vlan_tag);
			return;
		}
		synchronize_net();
		/* Step 5: all hardware references gone -> safe to release dev & tag. */
		if (sa->dev)
			dev_put(sa->dev);
		ida_free(&fdo_xfrm_tag_ida, sa->vlan_tag);
		kfree(sa);
		return;
	}

	if (caam_esp_sa_fqid(sa->sec)) {
		for (i = 0; (ret = fdo_flow_xfrm_flush_all(false)) && i < 10; i++)
			msleep(1000);
		if (ret) {
			fdo_pr_warn("IPsec: flows of a deleted SA remain (%d), keeping the SA\n", ret);
			return;
		}
	}
	ret = caam_esp_sa_destroy(sa->sec);	/* reports and keeps what it cannot stop */
	if (ret) {
		fdo_pr_warn("IPsec: outbound SEC teardown failed (%d), retaining SA/O/H record\n", ret);
		return;
	}
	sa->sec = NULL;
	if (sa->out_steered) {
		msleep(20);
		synchronize_net();
		ret = fdo_xfrm_del_oh_esp_record(sa);
		if (ret) {
			bool settled = false;

			mutex_lock(&fdo_xfrm_esp_lock);
			if (sa->natt && sa->oh_natt_root) {
				struct fdo_xfrm_oh_natt_root *root = sa->oh_natt_root;

				if (root->del_failed) {
					sa->oh_release_deferred = true;
				} else {
					list_del_init(&sa->oh_natt_node);
					sa->oh_natt_root = NULL;
					if (!--root->refcnt && !root->fe_token) {
						list_del(&root->list);
						kfree(root);
					}
					settled = true;
				}
			}
			mutex_unlock(&fdo_xfrm_esp_lock);
			if (!settled) {
				fdo_pr_warn("IPsec: O/H 0x05 outbound ESP delete failed (%d), retaining SA\n", ret);
				return;
			}
		}
		if (sa->dev)
			dev_put(sa->dev);
	}
	kfree(sa);
}

static u16 fdo_xfrm_esp_overhead(const struct caam_esp_params *p)
{
	u16 iv_len = !strcmp(p->cipher, "cbc(aes)") ? 16U : 8U;
	u16 block_len = (!strcmp(p->cipher, "cbc(aes)") ||
			 !strcmp(p->cipher, "cbc(des3_ede)")) ? iv_len : 4U;

	return (p->outer_v6 ? 40U : 20U) +
	       (p->natt ? sizeof(struct udphdr) : 0U) +
	       sizeof(struct ip_esp_hdr) + iv_len + block_len + 1U + p->icv_len;
}

static int fdo_xfrm_state_add(struct net_device *dev, struct xfrm_state *x,
			      struct netlink_ext_ack *extack)
{
	static atomic64_t last_id;
	struct caam_esp_params p;
	struct fdo_xfrm_sa *sa;
	int ret;
	u8 port, fam_bit;
	bool tunnel_steer;

	/* A placeholder while the key manager negotiates: no keys yet. */
	if (x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_ACQ)
		return 0;
	if (x->props.family != AF_INET && x->props.family != AF_INET6) {
		NL_SET_ERR_MSG(extack, "fdo: unsupported IPsec SA outer family");
		return -EOPNOTSUPP;
	}
	fam_bit = (x->props.family == AF_INET6) ? FDO_FAM_V6 : FDO_FAM_V4;
	if (fdo_hw_dev_port(dev, &port) || !(fdo_hw_port_family_mask(port) & fam_bit)) {
		NL_SET_ERR_MSG(extack, "fdo: IPsec offload family is not enabled on this port");
		return -EOPNOTSUPP;
	}
	ret = fdo_xfrm_params(x, &p);
	if (ret) {
		NL_SET_ERR_MSG(extack, "fdo: the SEC cannot run this kind of SA");
		return ret;
	}
	BUILD_BUG_ON(FDO_IPSEC_MAX_IN_MTU !=
		     STEER_BUF_SIZE - CAAM_ESP_HEADROOM - ETH_HLEN - 128U);
	BUILD_BUG_ON(FDO_IPSEC_MAX_WAN_MTU !=
		     STEER_BUF_SIZE - CAAM_ESP_HEADROOM - ETH_HLEN - VLAN_HLEN);
#ifdef CONFIG_NET_FDO_DEBUG_FS
	{
		unsigned int nth = READ_ONCE(fdo_fault_sa_alloc_nth);

		if (nth && !(atomic_inc_return(&fdo_fault_sa_alloc_cnt) % nth))
			return -ENOMEM;
	}
#endif
	sa = kzalloc(sizeof(*sa), GFP_KERNEL);
	if (!sa)
		return -ENOMEM;
	INIT_LIST_HEAD(&sa->esp_list);
	INIT_LIST_HEAD(&sa->oh_esp_list);
	INIT_LIST_HEAD(&sa->oh_natt_node);
	sa->encap = p.encap;
	sa->outer_v6 = p.outer_v6;
	sa->family = x->props.family;
	sa->inner_family = p.inner_family;
	sa->natt = p.natt;
	sa->esp_oh = fdo_xfrm_esp_overhead(&p);
	sa->sport = p.sport;
	sa->dport = p.dport;
	if (p.outer_v6) {
		memcpy(sa->saddr6, p.saddr6, sizeof(sa->saddr6));
		memcpy(sa->daddr6, p.daddr6, sizeof(sa->daddr6));
	} else {
		sa->saddr = p.saddr;
		sa->daddr = p.daddr;
	}
	sa->spi = p.spi;
	sa->if_id = x->if_id;
	sa->pcpu_num = x->pcpu_num;
	/* Steering builds tunnel frames, and FMan has no per-frame DPOVRD:
	 * transport SAs run on the CPU path only.
	 */
	tunnel_steer = fdo_ipsec_steer && x->props.mode == XFRM_MODE_TUNNEL;
	if (p.encap && tunnel_steer) {
		ret = fdo_steer_params(x, dev, port, sa, &p);
		if (ret)
			fdo_pr_info("IPsec: SA 0x%08x is not steered (%d), CPUs handle its packets\n",
				    be32_to_cpu(x->id.spi), ret);
	} else if (!p.encap && tunnel_steer) {
		ret = fdo_steer_in_prepare(x, dev, port, sa, &p);
		if (ret) {
			if (sa->to_cp_retained) {
				fdo_pr_warn("IPsec: inbound SA 0x%08x unwind retained to_cp; refusing SA\n",
					    be32_to_cpu(x->id.spi));
				NL_SET_ERR_MSG(extack, "fdo: inbound queue cleanup failed");
				return -EIO;
			}
			fdo_pr_info("IPsec: inbound SA 0x%08x is not steered (%d), CPUs handle its packets\n",
				    be32_to_cpu(x->id.spi), ret);
		}
	}
	sa->id = atomic64_inc_return(&last_id);
	sa->sec = caam_esp_sa_create(&p);
	if (IS_ERR(sa->sec)) {
		ret = PTR_ERR(sa->sec);
		if (sa->in_steered) {
			if (!fdo_steer_stop_fq(&sa->from_sec, false) &&
			    !fdo_steer_stop_fq(&sa->to_cp, true)) {
				ida_free(&fdo_xfrm_tag_ida, sa->vlan_tag);
				kfree(sa);
			}
		} else {
			kfree(sa);
		}
		NL_SET_ERR_MSG(extack, "fdo: the SEC refused the SA");
		return ret;
	}
	INIT_WORK(&sa->work, fdo_xfrm_sa_release);
	if (sa->in_steered || sa->out_steered) {
		dev_hold(dev);
		sa->dev = dev;
	}
	RCU_INIT_POINTER(sa->x, x);
	x->xso.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	if (fdo_ipsec_steer && fdo_ipsec_vti && x->if_id &&
	    x->xso.dir == XFRM_DEV_OFFLOAD_OUT)
		x->xso.flags |= XFRM_DEV_OFFLOAD_FLAG_IF_FLOW;
	WRITE_ONCE(x->xso.offload_handle, (unsigned long)sa);
	spin_lock_bh(&fdo_xfrm_lock);
	list_add(&sa->list, &fdo_xfrm_sas);
	spin_unlock_bh(&fdo_xfrm_lock);

	if (sa->out_steered && caam_esp_sa_fqid(sa->sec)) {
		unsigned int wan_mtu;

		mutex_lock(&fdo_xfrm_esp_lock);
		wan_mtu = READ_ONCE(dev->mtu);
		if (sa->natt)
			ret = fdo_xfrm_oh_natt_add_locked(sa, wan_mtu);
		else if (wan_mtu >= FDO_IPSEC_MIN_MTU &&
			 wan_mtu <= FDO_IPSEC_MAX_WAN_MTU)
			ret = fdo_xfrm_oh_esp_program_locked(sa, wan_mtu, false);
		else
			ret = -EMSGSIZE;
		mutex_unlock(&fdo_xfrm_esp_lock);
		if (ret) {
			fdo_pr_warn("IPsec: O/H 0x%02x outbound %s insert failed for SA 0x%08x (%d); CPU path active\n",
				    STEER_OH_PORT, sa->natt ? "NAT-T" : "ESP",
				    be32_to_cpu(x->id.spi), ret);
		} else {
			fdo_pr_info("IPsec: outbound %sSA 0x%08x%s steered -> SEC FQ 0x%x -> O/H 0x%02x row %u (mtu %u -> TX FQ 0x%x)\n",
				    sa->natt ? "NAT-T " : "",
				    be32_to_cpu(x->id.spi),
				    sa->pcpu_num != U32_MAX ? " (pcpu)" : "",
				    caam_esp_sa_fqid(sa->sec),
				    STEER_OH_PORT,
				    sa->natt ? 0 : sa->oh_esp_class_idx, wan_mtu,
				    steer.egress[sa->wan_port].tx_fqid);
		}
	}

	if (sa->in_steered && sa->natt) {
		mutex_lock(&fdo_xfrm_esp_lock);
		ret = fdo_xfrm_in_natt_add_locked(sa);
		mutex_unlock(&fdo_xfrm_esp_lock);
		if (ret) {
			fdo_pr_warn("IPsec: WAN NAT-T 0x06 insert failed for SA 0x%08x (%d); CPU path active\n",
				    be32_to_cpu(x->id.spi), ret);
		} else {
			fdo_pr_info("IPsec: inbound NAT-T SA 0x%08x steered on port 0x%02x table %u slot %u -> SEC FQ 0x%x -> O/H 0x%02x (tag %u, to_cp 0x%x)\n",
				    be32_to_cpu(x->id.spi), sa->wan_port,
				    sa->natt_in_table_idx, sa->natt_in_slot,
				    caam_esp_sa_fqid(sa->sec), STEER_OH_PORT,
				    sa->vlan_tag, sa->to_cp.fqid);
		}
	} else if (sa->in_steered) {
		struct fman *fm = fdo_hw_get_fman();
		struct fman_pcd_fe_flow_action act = {};
		unsigned long enq_off = fdo_hw_get_enq_fe_off();
		struct fdo_xfrm_sa *dup;
		u64 tok = 0;

		mutex_lock(&fdo_xfrm_esp_lock);
		ret = 0;
		/* Duplicate XFRM_MSG_NEWSA arrives before SAD -EEXIST check: never
		 * evict a live SA's WAN G4 ESP silicon record (F-219). */
		list_for_each_entry(dup, &fdo_xfrm_esp_sas, esp_list) {
			if (dup->wan_port == sa->wan_port &&
			    !memcmp(dup->esp_key, sa->esp_key, sizeof(sa->esp_key))) {
				ret = -EEXIST;
				break;
			}
		}
		if (!ret && READ_ONCE(dev->mtu) > FDO_IPSEC_MAX_WAN_MTU)
			ret = -EMSGSIZE;
		if (!ret)
			ret = fdo_hw_g4_esp_ensure(sa->wan_port, &sa->esp_class_idx);
		if (!ret) {
			tok = fman_pcd_fe_alloc_token();
			act.table_idx = sa->esp_class_idx;
			memcpy(act.key, sa->esp_key, sizeof(sa->esp_key));
			act.key_size = sizeof(sa->esp_key);
			act.enq_off = enq_off;
			act.rx_fqid = caam_esp_sa_fqid(sa->sec);
			act.flags = FMAN_PCD_FE_OWNER_FDO;
			act.owner_token = tok;
			ret = (fm && enq_off && tok) ?
				fman_pcd_fe_flow_add(fm, sa->wan_port, &act) : -ENODEV;
		}
		if (ret) {
			fdo_pr_warn("IPsec: WAN G4 ESP insert failed for SA 0x%08x (%d); CPU path active\n",
				    be32_to_cpu(x->id.spi), ret);
		} else {
			sa->esp_fe_token = tok;
			list_add(&sa->esp_list, &fdo_xfrm_esp_sas);
			spin_lock_bh(&fdo_xfrm_lock);
			sa->esp_record_live = true;
			spin_unlock_bh(&fdo_xfrm_lock);
			fdo_pr_info("IPsec: inbound SA 0x%08x steered on port 0x%02x row %u -> SEC FQ 0x%x -> O/H 0x%02x (tag %u, to_cp 0x%x)\n",
				    be32_to_cpu(x->id.spi), sa->wan_port, sa->esp_class_idx,
				    act.rx_fqid, STEER_OH_PORT, sa->vlan_tag, sa->to_cp.fqid);
		}
		mutex_unlock(&fdo_xfrm_esp_lock);
	}
	return 0;
}

/* Must not sleep. */
static void fdo_xfrm_state_delete(struct net_device *dev, struct xfrm_state *x)
{
	struct fdo_xfrm_sa *sa = (void *)x->xso.offload_handle;

	if (!sa)
		return;
	WRITE_ONCE(x->xso.offload_handle, 0);
	RCU_INIT_POINTER(sa->x, NULL);
	spin_lock_bh(&fdo_xfrm_lock);
	list_del(&sa->list);
	spin_unlock_bh(&fdo_xfrm_lock);
	queue_work(fdo_walk_wq, &sa->work);
}

/* Both run under rcu_read_lock(). */
static int fdo_xfrm_output(struct xfrm_state *x, struct sk_buff *skb)
{
	struct fdo_xfrm_sa *sa = (void *)READ_ONCE(x->xso.offload_handle);

	return sa ? caam_esp_output(sa->sec, skb) : -EINVAL;
}

static int fdo_xfrm_input(struct xfrm_state *x, struct sk_buff *skb)
{
	struct fdo_xfrm_sa *sa = (void *)READ_ONCE(x->xso.offload_handle);

	return sa ? caam_esp_input(sa->sec, skb) : -EINVAL;
}

/* Caller holds fdo_xfrm_lock. The fields xfrm_state_find() compares. */
static bool fdo_xfrm_tmpl_offloaded(const struct xfrm_policy *xp, const struct xfrm_tmpl *t)
{
	const struct fdo_xfrm_sa *sa;

	list_for_each_entry(sa, &fdo_xfrm_sas, list) {
		const struct xfrm_state *x =
			rcu_dereference_protected(sa->x, lockdep_is_held(&fdo_xfrm_lock));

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
static int fdo_xfrm_policy_add(struct xfrm_policy *xp, struct netlink_ext_ack *extack)
{
	bool ok = true;
	int i;

	spin_lock_bh(&fdo_xfrm_lock);
	for (i = 0; i < xp->xfrm_nr && xp->xdo.dir == XFRM_DEV_OFFLOAD_OUT; i++)
		if (xp->xfrm_vec[i].id.spi &&
		    !fdo_xfrm_tmpl_offloaded(xp, &xp->xfrm_vec[i]))
			ok = false;
	spin_unlock_bh(&fdo_xfrm_lock);
	if (!ok) {
		NL_SET_ERR_MSG(extack, "fdo: the SA of this policy is not offloaded");
		return -EOPNOTSUPP;
	}
	/* The SEC checks no selectors: XFRM must. */
	xp->xdo.flags |= XFRM_DEV_OFFLOAD_FLAG_CPU;
	return 0;
}

/*
 * SEC maintains the 64-bit ESN counter directly in its PDB on every packet
 * (both FMan-steered and CPU-submitted).
 */
static void fdo_xfrm_advance_esn(struct xfrm_state *x)
{
}

static void fdo_xfrm_state_update_stats(struct xfrm_state *x)
{
	struct fdo_xfrm_sa *sa;
	bool encap, in_steered;
	u64 seq;

	rcu_read_lock();
	sa = (void *)READ_ONCE(x->xso.offload_handle);
	if (!sa || !sa->sec) {
		rcu_read_unlock();
		return;
	}
	encap = sa->encap;
	in_steered = sa->in_steered;
	seq = caam_esp_sa_seq(sa->sec);
	rcu_read_unlock();

	/* CPU-submitted inbound SAs (unsteered tunnel and transport mode) run
	 * xfrm_replay_advance() on completion; writing seq without shifting the
	 * replay bitmap drops valid packets in xfrm_replay_recheck(). */
	if (!encap && !in_steered)
		return;

#if LINUX_VERSION_CODE < KERNEL_VERSION(7, 4, 0)
	if (!spin_trylock_bh(&x->lock))
		return;
	if ((void *)READ_ONCE(x->xso.offload_handle) == sa) {
#endif
		if (x->replay_esn) {
			if (encap) {
				u64 cur = ((u64)x->replay_esn->oseq_hi << 32) |
					  x->replay_esn->oseq;

				if (seq > cur) {
					x->replay_esn->oseq = (u32)seq;
					x->replay_esn->oseq_hi = (u32)(seq >> 32);
				}
			} else {
				u64 cur = ((u64)x->replay_esn->seq_hi << 32) |
					  x->replay_esn->seq;

				if (seq > cur) {
					x->replay_esn->seq = (u32)seq;
					x->replay_esn->seq_hi = (u32)(seq >> 32);
				}
			}
		} else {
			if (encap) {
				if ((u32)seq > x->replay.oseq)
					x->replay.oseq = (u32)seq;
			} else {
				if ((u32)seq > x->replay.seq)
					x->replay.seq = (u32)seq;
			}
		}
#if LINUX_VERSION_CODE < KERNEL_VERSION(7, 4, 0)
	}
	spin_unlock_bh(&x->lock);
#endif
}

static int fdo_xfrm_netdev_event(struct notifier_block *nb, unsigned long event, void *ptr)
{
	struct net_device *dev = netdev_notifier_info_to_dev(ptr);
	struct fdo_xfrm_sa *sa, *tmp;
	struct fdo_xfrm_oh_natt_root *root, *rtmp;
	unsigned int new_mtu;
	bool has_wan_out = false, shrink = false, any_out = false, oob;
	u8 port;

	if (event != NETDEV_CHANGEMTU)
		return NOTIFY_DONE;

	new_mtu = READ_ONCE(dev->mtu);
	oob = new_mtu < FDO_IPSEC_MIN_MTU || new_mtu > FDO_IPSEC_MAX_WAN_MTU;

	if (!fdo_hw_dev_port(dev, &port)) {
		if (new_mtu > FDO_IPSEC_MAX_WAN_MTU) {
			int qrc = fdo_xfrm_port_quiesce_scope(port, false);

			if (qrc)
				fdo_pr_warn("IPsec: inbound MTU quiesce on %s (port 0x%02x) returned %d\n",
					    netdev_name(dev), port, qrc);
		}
		mutex_lock(&fdo_xfrm_esp_lock);
		list_for_each_entry(sa, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
			any_out = true;
			if (sa->wan_port != port || !sa->oh_esp_fe_token)
				continue;
			has_wan_out = true;
			if (new_mtu < sa->oh_esp_mtu || oob)
				shrink = true;
		}
		list_for_each_entry(root, &fdo_xfrm_oh_natt_roots, list) {
			any_out = true;
			if (root->wan_port != port || !root->fe_token)
				continue;
			has_wan_out = true;
			if (new_mtu < root->mtu || oob)
				shrink = true;
		}
		if (has_wan_out && shrink) {
			/* WAN MTU shrink or out-of-bounds: clear live flag and
			 * flush/drain LAN flows BEFORE shrinking O/H 0x05 MTU so
			 * in-flight DF=1 frames never hit O/H DF_ACTION_ERROR. */
			list_for_each_entry(sa, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
				if (sa->wan_port != port || !sa->oh_esp_fe_token)
					continue;
				spin_lock_bh(&fdo_xfrm_lock);
				WRITE_ONCE(sa->out_esp_record_live, false);
				spin_unlock_bh(&fdo_xfrm_lock);
			}
			list_for_each_entry(root, &fdo_xfrm_oh_natt_roots, list) {
				if (root->wan_port != port || !root->fe_token)
					continue;
				list_for_each_entry(sa, &root->sas, oh_natt_node) {
					spin_lock_bh(&fdo_xfrm_lock);
					WRITE_ONCE(sa->out_esp_record_live, false);
					spin_unlock_bh(&fdo_xfrm_lock);
				}
			}
			mutex_unlock(&fdo_xfrm_esp_lock);
			for (;;) {
				bool need_reflush = false;
				int frc = fdo_flow_xfrm_flush_outbound();

				if (frc) {
					fdo_pr_warn("IPsec: outbound flush failed (%d) on %s MTU change; keeping O/H 0x05 intact\n",
						    frc, netdev_name(dev));
					return NOTIFY_DONE;
				}
				msleep(20);
				synchronize_net();

				mutex_lock(&fdo_xfrm_esp_lock);
				list_for_each_entry(sa, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
					bool raced_live;

					if (sa->wan_port != port || !sa->oh_esp_fe_token)
						continue;
					spin_lock_bh(&fdo_xfrm_lock);
					raced_live = READ_ONCE(sa->out_esp_record_live);
					if (raced_live)
						WRITE_ONCE(sa->out_esp_record_live, false);
					spin_unlock_bh(&fdo_xfrm_lock);
					if (raced_live)
						need_reflush = true;
				}
				list_for_each_entry(root, &fdo_xfrm_oh_natt_roots, list) {
					if (root->wan_port != port || !root->fe_token)
						continue;
					list_for_each_entry(sa, &root->sas, oh_natt_node) {
						bool raced_live;

						spin_lock_bh(&fdo_xfrm_lock);
						raced_live = READ_ONCE(sa->out_esp_record_live);
						if (raced_live)
							WRITE_ONCE(sa->out_esp_record_live, false);
						spin_unlock_bh(&fdo_xfrm_lock);
						if (raced_live)
							need_reflush = true;
					}
				}
				if (!need_reflush)
					break;
				mutex_unlock(&fdo_xfrm_esp_lock);
			}
			list_for_each_entry_safe(sa, tmp, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
				struct fman *fm = fdo_hw_get_fman();

				if (sa->wan_port != port || !sa->oh_esp_fe_token ||
				    !rcu_access_pointer(sa->x))
					continue;
				if (oob) {
					int drc = fm ? fman_pcd_fe_class_flow_del_identified(
							fm, STEER_OH_PORT, sa->oh_esp_class_idx,
							sa->esp_key, sizeof(sa->esp_key),
							FMAN_PCD_FE_OWNER_FDO,
							sa->oh_esp_fe_token) : -ENODEV;
					if (drc == 0 || drc == -ENOENT || drc == -ESTALE) {
						list_del_init(&sa->oh_esp_list);
						sa->oh_esp_fe_token = 0;
						sa->oh_esp_mtu = 0;
					}
				} else {
					int urc = fdo_xfrm_oh_esp_program_locked(sa, new_mtu, true);

					if (urc)
						fdo_pr_warn("IPsec: O/H 0x05 MTU update to %u failed (%d); CPU path active\n",
							    new_mtu, urc);
				}
			}
			list_for_each_entry_safe(root, rtmp, &fdo_xfrm_oh_natt_roots, list) {
				if (root->wan_port != port || !root->fe_token)
					continue;
				if ((oob || root->del_failed) &&
				    fdo_xfrm_oh_natt_unprogram_locked(root))
					continue;
				if (!root->refcnt) {
					list_del(&root->list);
					kfree(root);
				} else if (!oob) {
					int urc = fdo_xfrm_oh_natt_program_root_locked(root, new_mtu);

					if (urc) {
						fdo_pr_warn("IPsec: O/H 0x05 NAT-T MTU update to %u failed (%d); CPU path active\n",
							    new_mtu, urc);
					} else {
						list_for_each_entry(sa, &root->sas, oh_natt_node) {
							if (!rcu_access_pointer(sa->x))
								continue;
							spin_lock_bh(&fdo_xfrm_lock);
							WRITE_ONCE(sa->out_esp_record_live, true);
							spin_unlock_bh(&fdo_xfrm_lock);
						}
					}
				}
			}
			mutex_unlock(&fdo_xfrm_esp_lock);
			return NOTIFY_DONE;
		}
		if (has_wan_out) {
			/* WAN MTU grow within bounds: widen O/H 0x05 first,
			 * then flush LAN flows so they re-learn the larger emtu. */
			list_for_each_entry_safe(sa, tmp, &fdo_xfrm_oh_esp_sas, oh_esp_list) {
				int urc;

				if (sa->wan_port != port || !sa->oh_esp_fe_token ||
				    !rcu_access_pointer(sa->x))
					continue;
				urc = fdo_xfrm_oh_esp_program_locked(sa, new_mtu, true);
				if (urc)
					fdo_pr_warn("IPsec: O/H 0x05 MTU update to %u failed (%d); CPU path active\n",
						    new_mtu, urc);
			}
			list_for_each_entry_safe(root, rtmp, &fdo_xfrm_oh_natt_roots, list) {
				int urc;

				if (root->wan_port != port || !root->fe_token)
					continue;
				if (root->del_failed &&
				    fdo_xfrm_oh_natt_unprogram_locked(root))
					continue;
				if (!root->refcnt) {
					list_del(&root->list);
					kfree(root);
					continue;
				}
				urc = fdo_xfrm_oh_natt_program_root_locked(root, new_mtu);
				if (urc) {
					fdo_pr_warn("IPsec: O/H 0x05 NAT-T MTU update to %u failed (%d); CPU path active\n",
						    new_mtu, urc);
				} else {
					list_for_each_entry(sa, &root->sas, oh_natt_node) {
						if (!rcu_access_pointer(sa->x))
							continue;
						spin_lock_bh(&fdo_xfrm_lock);
						WRITE_ONCE(sa->out_esp_record_live, true);
						spin_unlock_bh(&fdo_xfrm_lock);
					}
				}
			}
			mutex_unlock(&fdo_xfrm_esp_lock);
			(void)fdo_flow_xfrm_flush_outbound();
			return NOTIFY_DONE;
		}
		mutex_unlock(&fdo_xfrm_esp_lock);
	} else {
		mutex_lock(&fdo_xfrm_esp_lock);
		any_out = !list_empty(&fdo_xfrm_oh_esp_sas) ||
			  !list_empty(&fdo_xfrm_oh_natt_roots);
		mutex_unlock(&fdo_xfrm_esp_lock);
	}

	/* LAN / VLAN / bridge MTU change: synchronously flush outbound flows
	 * and drop pending entries so physical LAN MTU <= FDO_IPSEC_MAX_IN_MTU
	 * and emtu are re-checked immediately. */
	if (any_out)
		(void)fdo_flow_xfrm_flush_outbound();
	return NOTIFY_DONE;
}

static struct notifier_block fdo_xfrm_netdev_nb = {
	.notifier_call = fdo_xfrm_netdev_event,
};

static const struct xfrmdev_ops fdo_xfrmdev_ops = {
	.xdo_dev_state_add	= fdo_xfrm_state_add,
	.xdo_dev_state_delete	= fdo_xfrm_state_delete,
	.xdo_dev_state_update_stats = fdo_xfrm_state_update_stats,
	.xdo_dev_state_advance_esn = fdo_xfrm_advance_esn,
	.xdo_dev_policy_add	= fdo_xfrm_policy_add,
	.xdo_dev_packet_output	= fdo_xfrm_output,
	.xdo_dev_packet_input	= fdo_xfrm_input,
};

void fdo_xfrm_attach(void)
{
	struct net_device *dev;
	u8 port;

	if (!fdo_ipsec)
		return;
	if (fdo_ipsec_transport && !FDO_CAAM_ESP_TRANSPORT)
		fdo_pr_warn("IPsec: ipsec_transport=1 ignored, this kernel's CAAM ESP runs tunnel mode only\n");
	rtnl_lock();
	for_each_netdev(&init_net, dev) {
		if (dev->xfrmdev_ops || fdo_hw_dev_port(dev, &port) ||
		    !fdo_xfrm_port_offered(fdo_ipsec_ports, port))
			continue;
		dev->xfrmdev_ops = &fdo_xfrmdev_ops;
		/* All three, or the next feature update clears the bit. */
		dev->hw_features |= NETIF_F_HW_ESP;
		dev->wanted_features |= NETIF_F_HW_ESP;
		dev->features |= NETIF_F_HW_ESP;
		netdev_features_change(dev);
	}
	rtnl_unlock();
	register_netdevice_notifier(&fdo_xfrm_netdev_nb);
	xfrm_fwd_policy_notify_register(fdo_xfrm_policy_changed_cb);
	/* XFRM calls the ops without a module reference: never unload again. */
	__module_get(THIS_MODULE);
	fdo_pr_info("IPsec packet offload is offered\n");
}
