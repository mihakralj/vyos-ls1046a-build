// SPDX-License-Identifier: GPL-2.0
/*
 * ESP tunnel and transport SAs run by the SEC's IPsec protocol engines, see
 * soc/fsl/caam_esp.h.
 * RM: LS1046A SEC Reference Manual, Rev. 0.
 */

#include "compat.h"
#include "regs.h"
#include "intern.h"
#include "desc.h"
#include "desc_constr.h"
#include "jr.h"
#include "key_gen.h"
#include "pdb.h"
#include "qi.h"
#include "sg_sw_qm.h"
#include <linux/dma-mapping.h>
#include <linux/if_ether.h>
#include <linux/if_vlan.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <linux/udp.h>
#include <net/esp.h>
#include <net/ip.h>
#include <net/xfrm.h>
#include <soc/fsl/caam_esp.h>

#define ESP_PCLID_TUNNEL	(0x11 << OP_PCLID_SHIFT)	/* PROTID 11h */
#define ESP_PCLID_TRANSPORT	OP_PCLID_IPSEC			/* PROTID 01h, legacy */
#define ESP_TRS_NH_OFFSET	1	/* RM 9.1.4, 9.1.6.1: IPv4 byte 9, IPv6 byte 6 */
#define ESP_OIHI_FROM_PDB	0x0c				/* RM table 9-17 */
#define ESP_DPOVRD		BIT(31)				/* RM table 9-26 */
#define ESP_MATH0_BYTES		(LDST_CLASS_DECO | 0x38 << LDST_SRCDST_SHIFT)	/* RM table 7-18 */
#define ESP_MATH1_BYTES		(LDST_CLASS_DECO | 0x39 << LDST_SRCDST_SHIFT)
#define ESP_MATH2_BYTES		(LDST_CLASS_DECO | 0x3a << LDST_SRCDST_SHIFT)
#define ESP_PDBOPTS_TECN	0x20				/* RM table 9-19: RFC 6040 ECN decap */
#define ESP_PDBOPTS_ETU		0x01				/* RM table 9-22: write the EtherType */
#define ESP_ETU_AOIPHO		2	/* bytes ahead of the outer IP header: the EtherType */
#define ESP_CSTA_IDLE		BIT(1)
#define ESP_TAILDROP		(512 * 1024)	/* bytes waiting for one SA */

#define ESP_SPLIT_KEY_MAX	128		/* SHA-384 and SHA-512 */

/* RM table 6-2 */
#define PREHDR_OFFSET_SHIFT	26	/* in 64-byte units */
#define PREHDR_ABS		BIT(25)	/* with ADDBUF: exactly one output buffer */
#define PREHDR_ADDBUF		BIT(24)
#define PREHDR_BPID_SHIFT	16

struct esp_hwdesc {
	u32 prehdr[2];
	u32 desc[MAX_SDLEN];
	u8 auth_key[ESP_SPLIT_KEY_MAX] __aligned(16);
} __aligned(64);

struct caam_esp_sa {
	struct qman_fq fq;		/* from CPUs */
	struct qman_fq fman_fq;
	bool eth;			/* has fman_fq: all its frames start with Ethernet */
	u16 vlan_tag;			/* decap with fman_fq: private 802.1Q SA tag */
	struct device *jrdev;
	struct esp_hwdesc *hw;		/* coherent; holds the key */
	dma_addr_t hw_dma;
	bool encap;
	bool transport;			/* legacy protocol; outer_v6 is the SA's IP version */
	bool outer_v6;
	u8 inner_family;
	bool esn;
	bool natt;
	u8 iv_len, block_len, icv_len;
	struct caam_drv_ctx qi;		/* for caam_qi_enqueue(): counts jobs from CPUs */
};

/* One packet from a CPU. The QI driver finds it by its address. */
struct esp_job {
	struct caam_drv_req req;
	struct sk_buff *skb;
	dma_addr_t dma;
	unsigned int dma_len, out_len;
	u8 iv_len;
	u8 hdr_len;			/* outer L3 (+ optional NAT-T UDP) bytes */
	bool has_mac;			/* decap with vlan_tag: in/out start at nh - 14 / nh - 18 */
	bool outer_v6;			/* outer header is IPv6 */
	u8 mac[ETH_HLEN + VLAN_HLEN];	/* original L2 bytes [nh-18..nh-1] restored on CPU decap */
	union {
		struct iphdr ip4;
		struct ipv6hdr ip6;
	};				/* encap: outer header; decap w/ tag: saved outer hdr */
	struct qm_sg_entry sgt[2];	/* transport encap: IP header, then the payload */
	dma_addr_t sgt_dma;
};

/* esp_build_begin: tests/ipsec_substrate.py compiles the code up to esp_build_end */
#define ESP_PDBOPTS_NAT			0x02	/* RM table 9-17 / 9-19 */
#define ESP_PDBOPTS_NAT_UDP_CHECKSM	0x01

static const struct esp_cipher {
	const char *name;
	u32 proto;		/* for GCM and CCM: with an 8-byte ICV */
	u32 opt;		/* PDB word behind the salt */
	u8 salt_len;		/* 0: CBC, which has none */
	bool aead;
} esp_ciphers[] = {
	{ "rfc4106(gcm(aes))", OP_PCL_IPSEC_AES_GCM8, 0, 4, true },
	{ "rfc4309(ccm(aes))", OP_PCL_IPSEC_AES_CCM8, 0x5b030000, 3, true },
	{ "rfc3686(ctr(aes))", OP_PCL_IPSEC_AES_CTR, 1, 4 },
	{ "cbc(aes)", OP_PCL_IPSEC_AES_CBC },
	{ "cbc(des3_ede)", OP_PCL_IPSEC_3DES },
};

/* The SEC has no other ICV lengths, such as SHA-256 with 12 bytes. */
static const struct esp_auth {
	const char *name;
	u32 proto;
	u32 algsel;
	u8 icv_len;
	u8 block_len;
} esp_auths[] = {
	{ "hmac(md5)", OP_PCL_IPSEC_HMAC_MD5_96, OP_ALG_ALGSEL_MD5, 12, 64 },
	{ "hmac(md5)", OP_PCL_IPSEC_HMAC_MD5_128, OP_ALG_ALGSEL_MD5, 16, 64 },
	{ "hmac(sha1)", OP_PCL_IPSEC_HMAC_SHA1_96, OP_ALG_ALGSEL_SHA1, 12, 64 },
	{ "hmac(sha1)", OP_PCL_IPSEC_HMAC_SHA1_160, OP_ALG_ALGSEL_SHA1, 20, 64 },
	{ "hmac(sha256)", OP_PCL_IPSEC_HMAC_SHA2_256_128, OP_ALG_ALGSEL_SHA256, 16, 64 },
	{ "hmac(sha384)", OP_PCL_IPSEC_HMAC_SHA2_384_192, OP_ALG_ALGSEL_SHA384, 24, 128 },
	{ "hmac(sha512)", OP_PCL_IPSEC_HMAC_SHA2_512_256, OP_ALG_ALGSEL_SHA512, 32, 128 },
};

struct esp_suite {
	const struct esp_cipher *cipher;
	const struct esp_auth *auth;	/* NULL for GCM and CCM */
	unsigned int key_len;		/* without the salt */
	u32 icv_step;			/* GCM and CCM: 0, 1, 2 for 8, 12, 16 bytes */
	dma_addr_t auth_key;		/* split key */
	u32 auth_key_len;
};

static int esp_find_suite(const struct caam_esp_params *p, struct esp_suite *s)
{
	const struct esp_cipher *c = NULL;
	int i;

	memset(s, 0, sizeof(*s));
	for (i = 0; i < ARRAY_SIZE(esp_ciphers); i++)
		if (!strcmp(p->cipher, esp_ciphers[i].name))
			c = &esp_ciphers[i];
	if (!c || p->key_len < c->salt_len)
		return -EOPNOTSUPP;
	s->cipher = c;
	s->key_len = p->key_len - c->salt_len;
	if (s->key_len != 24 &&		/* AES-192 and 3DES */
	    (c->proto == OP_PCL_IPSEC_3DES || (s->key_len != 16 && s->key_len != 32)))
		return -EOPNOTSUPP;
	if (c->aead) {
		if (p->auth || (p->icv_len != 8 && p->icv_len != 12 && p->icv_len != 16))
			return -EOPNOTSUPP;
		s->icv_step = p->icv_len / 4 - 2;
		return 0;
	}
	for (i = 0; p->auth && i < ARRAY_SIZE(esp_auths); i++)
		if (!strcmp(p->auth, esp_auths[i].name) && p->icv_len == esp_auths[i].icv_len)
			s->auth = &esp_auths[i];
	/* HMAC hashes a longer key first. No key manager sends one. */
	if (!s->auth || !p->auth_key_len || p->auth_key_len > s->auth->block_len)
		return -EOPNOTSUPP;
	return 0;
}

/*
 * The SA's jobs share this descriptor one after another (SERIAL). Without
 * SAVECTX, which would carry one packet's GCM state into the next, and with a
 * store of the PDB by every job: that store is what makes the SEC order the next
 * fetch of the sequence number and replay window behind this one (RM 7.3.1).
 */
static void esp_build_tail(u32 *desc, const struct caam_esp_params *p, const struct esp_suite *s,
			   u32 optype, size_t pdb_len)
{
	u32 proto = s->cipher->proto + (s->icv_step << 8);
	u32 *skip;

	skip = append_jump(desc, JUMP_JSL | JUMP_TEST_ALL | JUMP_COND_SHRD);
	if (s->auth) {
		proto |= s->auth->proto;
		/* By address: with SHA-512 it is too long for the descriptor. */
		append_key(desc, s->auth_key, s->auth_key_len, CLASS_2 | KEY_DEST_MDHA_SPLIT | KEY_ENC);
	}
	append_key_as_imm(desc, p->key, s->key_len, s->key_len, CLASS_1 | KEY_DEST_CLASS_REG);
	set_jump_tgt_here(desc, skip);
	if (p->out_fqid) {	/* copy the Ethernet header, the protocol starts behind it */
		if (p->vlan_tag) {
			/* Decap for O/H port: assemble DMAC+SMAC (12B), private 802.1Q tag
			 * (4B), and EtherType (2B) contiguously in Math0..2 (RM 7.7.6).
			 */
			u8 vlan[4] = { 0x81, 0x00, p->vlan_tag >> 8, p->vlan_tag & 0xff };
			/* The protocol replaces the EtherType itself (RM 9.1.9.1). */
			u32 l2_len = 2 * ETH_ALEN + VLAN_HLEN + (p->inner_any ? 0 : 2);

			append_seq_load(desc, 2 * ETH_ALEN, ESP_MATH0_BYTES);
			if (!p->inner_any)
				append_seq_load(desc, 2, ESP_MATH2_BYTES);
			/* Wait for async SEQ LOADs (RM 7.10) before patching MATH1/MATH2. */
			append_jump(desc, JUMP_COND_CALM | (1 << JUMP_OFFSET_SHIFT));
			append_load_as_imm(desc, vlan, sizeof(vlan),
					   ESP_MATH1_BYTES | (4 << LDST_OFFSET_SHIFT));
			if (!p->inner_any && p->inner_family &&
			    p->outer_v6 != (p->inner_family == AF_INET6)) {
				__be16 eth = htons(p->inner_family == AF_INET6 ?
						   ETH_P_IPV6 : ETH_P_IP);

				append_load_as_imm(desc, &eth, sizeof(eth),
						   ESP_MATH2_BYTES);
			}
			append_move(desc, MOVE_SRC_MATH0 | MOVE_DEST_OUTFIFO | MOVE_WAITCOMP | l2_len);
			append_seq_fifo_store(desc, FIFOST_TYPE_MESSAGE_DATA, l2_len);
		} else {
			append_seq_load(desc, ETH_HLEN, ESP_MATH0_BYTES);
			/*
			 * A load only starts a transfer (RM 7.10). If the protocol starts before
			 * it ends, the outer header can get a wrong length, and the SEC reports
			 * no error.
			 */
			append_jump(desc, JUMP_COND_CALM | (1 << JUMP_OFFSET_SHIFT));
			if (p->encap && p->inner_family &&
			    p->outer_v6 != (p->inner_family == AF_INET6)) {
				__be16 eth = htons(p->outer_v6 ? ETH_P_IPV6 : ETH_P_IP);

				append_load_as_imm(desc, &eth, sizeof(eth),
						   ESP_MATH1_BYTES | (4 << LDST_OFFSET_SHIFT));
			}
			append_move(desc, MOVE_SRC_MATH0 | MOVE_DEST_OUTFIFO | MOVE_WAITCOMP |
				    ETH_HLEN);
			append_seq_fifo_store(desc, FIFOST_TYPE_MESSAGE_DATA, ETH_HLEN);
		}
	}
	append_operation(desc, optype | (p->transport ? ESP_PCLID_TRANSPORT : ESP_PCLID_TUNNEL) | proto);
	append_jump(desc, JUMP_COND_CALM | (1 << JUMP_OFFSET_SHIFT));
	append_store(desc, 0, pdb_len / CAAM_CMD_SZ,
		     LDST_CLASS_DECO | (1 << LDST_OFFSET_SHIFT) | LDST_SRCDST_WORD_DESCBUF_SHARED);
	append_jump(desc, JUMP_COND_CALM | (1 << JUMP_OFFSET_SHIFT));
}

/* The salt and the word behind it: the same in both PDBs and for GCM, CCM and CTR. */
static void esp_build_salt(u8 *salt, u32 *opt, const struct caam_esp_params *p,
			   const struct esp_suite *s)
{
	unsigned int len = s->cipher->salt_len;
	u32 word = s->cipher->opt;

	memcpy(salt + 4 - len, p->key + s->key_len, len);
	if (s->cipher->proto == OP_PCL_IPSEC_AES_CCM8)
		word += s->icv_step << 28;	/* B0 flags: 5b, 6b, 7b (RFC 3610) */
	*opt = cpu_to_caam32(word);
}

/*
 * @iv: where the IVs of a counter mode start. The SEC counts them up in the PDB;
 * its own random ones are 64 bits and would repeat under one key after about
 * 2^32 packets. CBC needs unpredictable IVs and gets 128 (3DES: 64) random bits
 * per packet: its IV from the PDB would be the last packet's final block.
 */
static void esp_build_encap(u32 *desc, const struct caam_esp_params *p, const struct esp_suite *s,
			    u64 iv)
{
	const size_t l3_len = p->outer_v6 ? sizeof(struct ipv6hdr) : sizeof(struct iphdr);
	const size_t outer_len = l3_len + (p->natt ? sizeof(struct udphdr) : 0);
	const size_t pdb_len = sizeof(struct ipsec_encap_pdb) + (p->transport ? 0 : outer_len);
	struct ipsec_encap_pdb *pdb = (void *)(desc + 1);
	u8 nh = p->inner_family == AF_INET6 ? IPPROTO_IPV6 : IPPROTO_IPIP;
	u32 options = (nh << PDBNH_ESP_ENCAP_SHIFT) | ESP_OIHI_FROM_PDB;
	u64 next = p->last_seq + 1;
	struct udphdr *uh;

	/*
	 * Transport (RM table 9-3): the header comes from the frame (IPHdrSrc 0),
	 * the SEC writes ESP into its NH byte and moves that byte to the trailer.
	 */
	if (p->transport)
		options = IPPROTO_ESP << PDBNH_ESP_ENCAP_SHIFT | ESP_TRS_NH_OFFSET << PDB_NH_OFFSET_SHIFT |
			  PDBOPTS_ESP_INCIPHDR | (p->outer_v6 ? PDBOPTS_ESP_IPVSN : PDBOPTS_ESP_UPDATE_CSUM);
	init_sh_desc_pdb(desc, HDR_SHARE_SERIAL, pdb_len);
	memset(pdb, 0, pdb_len);
	/* DFC is a PDB error in transport mode (RM table 9-6). */
	if (p->copy_df && !p->outer_v6 && !p->transport)
		options |= PDBHMO_ESP_DFBIT;
	if (p->esn)
		options |= PDBOPTS_ESP_ESN;
	if (p->natt)
		options |= ESP_PDBOPTS_NAT | ESP_PDBOPTS_NAT_UDP_CHECKSM;
	if (s->cipher->salt_len) {
		esp_build_salt(pdb->gcm.salt, &pdb->gcm.rsvd1, p, s);
		pdb->gcm.iv = cpu_to_caam64(iv);
	} else {
		options |= PDBOPTS_ESP_IVSRC;
	}
	pdb->options = cpu_to_caam32(options);
	pdb->seq_num_ext_hi = cpu_to_caam32((u32)(next >> 32));
	pdb->seq_num = cpu_to_caam32((u32)next);
	pdb->spi = cpu_to_caam32(be32_to_cpu(p->spi));
	pdb->ip_hdr_len = cpu_to_caam32(outer_len);
	if (p->transport) {	/* the frame's header length without options or extensions */
		esp_build_tail(desc, p, s, OP_TYPE_ENCAP_PROTOCOL, pdb_len);
		return;
	}
	if (p->outer_v6) {
		struct ipv6hdr *ip6 = (void *)pdb->ip_hdr;

		ip6->version = 6;
		ip6->hop_limit = IPDEFTTL;
		ip6->nexthdr = p->natt ? IPPROTO_UDP : IPPROTO_ESP;
		memcpy(&ip6->saddr, p->saddr6, sizeof(ip6->saddr));
		memcpy(&ip6->daddr, p->daddr6, sizeof(ip6->daddr));
		uh = (void *)(ip6 + 1);
	} else {
		struct iphdr *ip = (void *)pdb->ip_hdr;

		/* The SEC adds length, ID and TOS and updates the checksum from this one. */
		ip->version = 4;
		ip->ihl = sizeof(*ip) / 4;
		ip->ttl = IPDEFTTL;
		ip->protocol = p->natt ? IPPROTO_UDP : IPPROTO_ESP;
		ip->tot_len = htons(outer_len);
		ip->saddr = p->saddr;
		ip->daddr = p->daddr;
		ip->check = ip_fast_csum(ip, ip->ihl);
		uh = (void *)(ip + 1);
	}
	if (p->natt) {
		uh->source = p->sport;
		uh->dest = p->dport;
		uh->len = 0;
		uh->check = 0;
	}
	esp_build_tail(desc, p, s, OP_TYPE_ENCAP_PROTOCOL, pdb_len);
}

static void esp_build_decap(u32 *desc, const struct caam_esp_params *p, const struct esp_suite *s)
{
	const size_t l3_len = p->outer_v6 ? sizeof(struct ipv6hdr) : sizeof(struct iphdr);
	const size_t outer_len = l3_len + (p->natt ? sizeof(struct udphdr) : 0);
	struct ipsec_decap_pdb *pdb = (void *)(desc + 1);
	u32 options = (outer_len << PDBHDRLEN_ESP_DECAP_SHIFT) | ESP_PDBOPTS_TECN;

	/*
	 * Transport (RM tables 9-8 to 9-10): the IP header and the payload come
	 * back in place of the packet, without padding and trailer (OUT_FMT, AOFL).
	 * Bit 5 is CKSM here, not TECN.
	 */
	if (p->transport)
		options = outer_len << PDBHDRLEN_ESP_DECAP_SHIFT | ESP_TRS_NH_OFFSET << PDB_NH_OFFSET_SHIFT |
			  PDBOPTS_ESP_OUTFMT | PDBOPTS_ESP_AOFL |
			  (p->outer_v6 ? PDBOPTS_ESP_IPVSN : PDBOPTS_ESP_VERIFY_CSUM);
	/* The length counts the bytes ahead of the outer header too (RM 9.1.8.2). */
	if (p->inner_any)
		options = (outer_len + ESP_ETU_AOIPHO) << PDBHDRLEN_ESP_DECAP_SHIFT |
			  ESP_ETU_AOIPHO << PDB_NH_OFFSET_SHIFT |
			  ESP_PDBOPTS_TECN | ESP_PDBOPTS_ETU;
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
	if (p->esn)
		options |= PDBOPTS_ESP_ESN;
	init_sh_desc_pdb(desc, HDR_SHARE_SERIAL, sizeof(*pdb));
	memset(pdb, 0, sizeof(*pdb));
	pdb->options = cpu_to_caam32(options);
	pdb->seq_num_ext_hi = cpu_to_caam32((u32)(p->last_seq >> 32));
	pdb->seq_num = cpu_to_caam32((u32)p->last_seq);
	if (s->cipher->salt_len)
		esp_build_salt(pdb->gcm.salt, &pdb->gcm.resvd, p, s);
	esp_build_tail(desc, p, s, OP_TYPE_DECAP_PROTOCOL, sizeof(*pdb));
}

static int esp_check(const struct caam_esp_params *p)
{
	if (p->transport) {
		if (p->natt || p->out_fqid)
			return -EOPNOTSUPP;
		if (p->inner_family != (p->outer_v6 ? AF_INET6 : AF_INET))
			return -EINVAL;
		/* T4: ARS 128 on the legacy protocol is unproven (K3). */
		if (!p->encap && p->replay_window == 128)
			return -EOPNOTSUPP;
	}
	if (p->inner_family && p->inner_family != AF_INET &&
	    p->inner_family != AF_INET6)
		return -EINVAL;
	if (p->natt && (!p->sport || !p->dport))
		return -EINVAL;
	if (p->inner_any && (p->encap || p->transport || !p->vlan_tag))
		return -EINVAL;
	if (p->out_fqid) {
		if (p->buf_size <= CAAM_ESP_HEADROOM || p->buf_size & 1)
			return -EINVAL;
		if (p->encap ? p->vlan_tag : (!p->vlan_tag || p->vlan_tag > 4094))
			return -EINVAL;
	} else if (p->vlan_tag) {
		return -EINVAL;
	}
	/* The SEC never sends the all-ones number (RM table 9-2). */
	if (p->encap)
		return p->last_seq >= (p->esn ? U64_MAX - 1 : U32_MAX - 1) ? -EOVERFLOW : 0;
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

/* The SEC takes an HMAC key only as the hash state after its two pads. */
static int esp_split_key(struct caam_esp_sa *sa, const struct caam_esp_params *p,
			 struct esp_suite *s)
{
	struct alginfo adata = { .algtype = s->auth->algsel };
	u8 *key;
	int ret;

	key = kmalloc(ESP_SPLIT_KEY_MAX, GFP_KERNEL);	/* streaming DMA, unlike sa->hw */
	if (!key)
		return -ENOMEM;
	ret = gen_split_key(sa->jrdev, key, &adata, p->auth_key, p->auth_key_len, ESP_SPLIT_KEY_MAX);
	if (!ret) {
		memcpy(sa->hw->auth_key, key, adata.keylen_pad);
		s->auth_key = sa->hw_dma + offsetof(struct esp_hwdesc, auth_key);
		s->auth_key_len = adata.keylen;
	}
	kfree_sensitive(key);
	return ret;
}

static int esp_create_fq(struct caam_esp_sa *sa, struct qman_fq *fq, u32 flags, u32 out_fqid)
{
	struct qm_mcc_initfq opts = {};
	int ret;

	ret = qman_create_fq(0, QMAN_FQ_FLAG_DYNAMIC_FQID | QMAN_FQ_FLAG_TO_DCPORTAL | flags, fq);
	if (ret)
		return ret;
	opts.we_mask = cpu_to_be16(QM_INITFQ_WE_FQCTRL | QM_INITFQ_WE_DESTWQ | QM_INITFQ_WE_TDTHRESH |
				   QM_INITFQ_WE_CONTEXTA | QM_INITFQ_WE_CONTEXTB);
	opts.fqd.fq_ctrl = cpu_to_be16(QM_FQCTRL_CPCSTASH | QM_FQCTRL_TDE);
	qm_fqd_set_destwq(&opts.fqd, qm_channel_caam, 2);
	qm_fqd_set_taildrop(&opts.fqd, ESP_TAILDROP, 1);
	qm_fqd_context_a_set64(&opts.fqd, sa->hw_dma);
	opts.fqd.context_b = cpu_to_be32(out_fqid);
	ret = qman_init_fq(fq, QMAN_INITFQ_FLAG_SCHED, &opts);
	if (ret)
		qman_destroy_fq(fq);
	return ret;
}

static int esp_stop_fq(struct qman_fq *fq);

struct caam_esp_sa *caam_esp_sa_create(const struct caam_esp_params *p)
{
	struct caam_drv_private *ctrlpriv;
	struct caam_esp_sa *sa;
	struct esp_suite suite;
	u32 rsp_fqid;
	int ret;

	BUILD_BUG_ON(sizeof(struct esp_job) > CAAM_QI_MEMCACHE_SIZE);
	ret = esp_check(p) ?: esp_find_suite(p, &suite);
	if (ret)
		return ERR_PTR(ret);
	sa = kzalloc(sizeof(*sa), GFP_KERNEL);
	if (!sa)
		return ERR_PTR(-ENOMEM);
	/* For an HMAC key. It also leads to the controller and pins it. */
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
	sa->transport = p->transport;
	sa->outer_v6 = p->outer_v6;
	sa->inner_family = p->inner_family;
	sa->esn = p->esn;
	sa->natt = p->natt;
	sa->eth = p->out_fqid;
	sa->vlan_tag = p->vlan_tag;
	sa->icv_len = p->icv_len;
	sa->iv_len = suite.cipher->proto == OP_PCL_IPSEC_AES_CBC ? 16 : 8;
	sa->block_len = suite.cipher->salt_len ? 4 : sa->iv_len;
	sa->qi.req_fq = &sa->fq;
	sa->qi.qidev = sa->jrdev->parent;
	refcount_set(&sa->qi.refcnt, 1);
	sa->hw = dma_alloc_coherent(sa->jrdev->parent, sizeof(*sa->hw), &sa->hw_dma, GFP_KERNEL);
	if (!sa->hw) {
		ret = -ENOMEM;
		goto err;
	}
	if (suite.auth) {
		ret = esp_split_key(sa, p, &suite);
		if (ret)
			goto err;
	}
	if (p->encap)
		esp_build_encap(sa->hw->desc, p, &suite, get_random_u64());
	else
		esp_build_decap(sa->hw->desc, p, &suite);
	sa->hw->prehdr[0] = cpu_to_caam32(desc_len(sa->hw->desc));
	if (p->out_fqid)	/* not used for a CPU's frames, which bring both buffers */
		sa->hw->prehdr[1] = cpu_to_caam32((CAAM_ESP_HEADROOM / 64) << PREHDR_OFFSET_SHIFT |
						  PREHDR_ABS | PREHDR_ADDBUF |
						  p->bpid << PREHDR_BPID_SHIFT | p->buf_size);
	else
		sa->hw->prehdr[1] = cpu_to_caam32(PREHDR_ABS);	/* no buffers from BMan */
	dma_wmb();	/* the descriptor before the queue that points at it */

	rsp_fqid = caam_qi_rsp_fqid(&sa->fq.cb.ern);
	ret = esp_create_fq(sa, &sa->fq, 0, rsp_fqid);
	if (ret)
		goto err;
	if (sa->eth) {
		ret = esp_create_fq(sa, &sa->fman_fq, QMAN_FQ_FLAG_NO_ENQUEUE, p->out_fqid);
		if (ret) {
			if (esp_stop_fq(&sa->fq))	/* unused, but then QMan still has it */
				return ERR_PTR(ret);
			qman_destroy_fq(&sa->fq);
			goto err;
		}
	}
	return sa;

err:
	esp_free(sa);
	return ERR_PTR(ret);
}
EXPORT_SYMBOL_GPL(caam_esp_sa_create);

u32 caam_esp_sa_fqid(const struct caam_esp_sa *sa)
{
	return sa->eth ? sa->fman_fq.fqid : 0;
}
EXPORT_SYMBOL_GPL(caam_esp_sa_fqid);

u64 caam_esp_sa_seq(const struct caam_esp_sa *sa)
{
	const void *pdb = sa->hw->desc + 1;
	u64 raw;

#define CAAM_ESP_READ_SEQ(t, field) \
	caam32_to_cpu(READ_ONCE(((const struct t *)pdb)->field))

	if (sa->esn) {
		u32 hi1, lo, hi2;

		do {
			if (sa->encap) {
				hi1 = CAAM_ESP_READ_SEQ(ipsec_encap_pdb, seq_num_ext_hi);
				dma_rmb();
				lo = CAAM_ESP_READ_SEQ(ipsec_encap_pdb, seq_num);
				dma_rmb();
				hi2 = CAAM_ESP_READ_SEQ(ipsec_encap_pdb, seq_num_ext_hi);
			} else {
				hi1 = CAAM_ESP_READ_SEQ(ipsec_decap_pdb, seq_num_ext_hi);
				dma_rmb();
				lo = CAAM_ESP_READ_SEQ(ipsec_decap_pdb, seq_num);
				dma_rmb();
				hi2 = CAAM_ESP_READ_SEQ(ipsec_decap_pdb, seq_num_ext_hi);
			}
		} while (hi1 != hi2);
		raw = ((u64)hi1 << 32) | lo;
	} else {
		raw = sa->encap ? CAAM_ESP_READ_SEQ(ipsec_encap_pdb, seq_num)
				: CAAM_ESP_READ_SEQ(ipsec_decap_pdb, seq_num);
	}
#undef CAAM_ESP_READ_SEQ

	if (sa->encap)
		return raw ? raw - 1 : 0;
	return raw;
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

/* Every job from a CPU comes back once, rejected ones too. */
static int esp_wait_jobs(struct caam_esp_sa *sa)
{
	int i;

	for (i = 0; refcount_read(&sa->qi.refcnt) > 1; i++) {
		if (i == 1000)
			return -ETIMEDOUT;
		usleep_range(1000, 2000);
	}
	synchronize_net();	/* the QI driver drops the count before its last use */
	return 0;
}

int caam_esp_sa_destroy(struct caam_esp_sa *sa)
{
	int ret;

	ret = esp_wait_jobs(sa) ?: esp_stop_fq(&sa->fq);
	if (!ret && sa->eth)
		ret = esp_stop_fq(&sa->fman_fq);
	if (!ret)
		ret = esp_wait_sec_done(sa->jrdev->parent);
	if (ret) {
		dev_err(sa->jrdev, "ESP SA on FQ 0x%x did not stop (%d), keeping its memory\n",
			qman_fq_fqid(&sa->fq), ret);
		return ret;
	}
	qman_destroy_fq(&sa->fq);
	if (sa->eth)
		qman_destroy_fq(&sa->fman_fq);
	esp_free(sa);
	return 0;
}
EXPORT_SYMBOL_GPL(caam_esp_sa_destroy);

static struct sk_buff *esp_job_done(struct caam_drv_req *req, struct esp_job *copy)
{
	struct esp_job *job = container_of(req, struct esp_job, req);

	*copy = *job;
	dma_unmap_single(req->drv_ctx->qidev, job->dma, job->dma_len, DMA_BIDIRECTIONAL);
	qi_cache_free(job);
	return copy->skb;
}

/* ESP trailer and ICV behind @len bytes of payload. */
static unsigned int esp_tail_len(const struct caam_esp_sa *sa, unsigned int len)
{
	return ALIGN(len + 2, sa->block_len) - len + sa->icv_len;
}

static int esp_input_error(u32 status)
{
	if ((status & JRSTA_SSRC_MASK) == JRSTA_SSRC_CCB_ERROR &&
	    (status & JRSTA_CCBERR_ERRID_MASK) == JRSTA_CCBERR_ERRID_ICVCHK)
		return -EBADMSG;
	return -EINVAL;
}

static void esp_output_job_done(struct caam_drv_req *req, u32 status)
{
	struct esp_job job;
	struct sk_buff *skb = esp_job_done(req, &job);
	int hlen = -skb_network_offset(skb);

	if (!status) {
		if (job.outer_v6) {
			if (sizeof(struct ipv6hdr) +
			    ntohs(ipv6_hdr(skb)->payload_len) == job.out_len) {
				*ipv6_hdr(skb) = job.ip6;
				ipv6_hdr(skb)->payload_len =
					htons(job.out_len - sizeof(struct ipv6hdr));
				__skb_put(skb, job.out_len - hlen - skb->len);
				__skb_push(skb, hlen);
			} else {
				status = 1;
			}
		} else if (ntohs(ip_hdr(skb)->tot_len) == job.out_len) {
			*ip_hdr(skb) = job.ip4;
			__skb_put(skb, job.out_len - hlen - skb->len);
			__skb_push(skb, hlen);
		} else {
			status = 1;
		}
	} else {
		status = status ?: 1;
	}
	local_bh_disable();	/* a rejected job comes from a work item */
	xfrm_output_resume(skb_to_full_sk(skb), skb, status ? -EIO : 0);
	local_bh_enable();
}

/* The length of the IP packet at @data and its ESP next header, 0 if it is none. */
static unsigned int esp_inner_len(const u8 *data, unsigned int room, u8 *nexthdr)
{
	const struct iphdr *ip = (const void *)data;
	unsigned int len;

	if (room < sizeof(*ip))
		return 0;
	if (ip->version == 6) {
		*nexthdr = IPPROTO_IPV6;
		len = sizeof(struct ipv6hdr);
		if (room < len)
			return 0;
		len += ntohs(((const struct ipv6hdr *)data)->payload_len);
		return len > room ? 0 : len;
	}
	if (ip->version != 4 || ip->ihl < 5)
		return 0;
	*nexthdr = IPPROTO_IPIP;
	len = ntohs(ip->tot_len);
	return len < ip->ihl * 4 || len > room ? 0 : len;
}

static void esp_input_job_done(struct caam_drv_req *req, u32 status)
{
	struct esp_job job;
	struct sk_buff *skb = esp_job_done(req, &job);
	unsigned int len;
	int nexthdr;
	u8 inner;

	if (!status) {
		if (job.has_mac) {
			/* SEC wrote 18B L2+VLAN at [nh - 18 .. nh - 1] and inner IP at nh. */
			memcpy(skb_network_header(skb) - (ETH_HLEN + VLAN_HLEN),
			       job.mac, ETH_HLEN + VLAN_HLEN);
			__skb_push(skb, job.hdr_len);
		} else {
			__skb_pull(skb, sizeof(struct ip_esp_hdr) + job.iv_len);
		}
		len = esp_inner_len(skb->data, job.out_len, &inner);
		if (len) {
			nexthdr = inner;
			__skb_trim(skb, len);
			skb_reset_transport_header(skb);
			skb->ip_summed = CHECKSUM_NONE;
		} else {
			nexthdr = -EINVAL;
		}
	} else {
		if (job.has_mac) {
			/* Restore outer L2/IP clobbered by SEC so XFRM audit sees intact hdr. */
			memcpy(skb_network_header(skb) - (ETH_HLEN + VLAN_HLEN),
			       job.mac, ETH_HLEN + VLAN_HLEN);
			if (job.outer_v6)
				*ipv6_hdr(skb) = job.ip6;
			else
				*ip_hdr(skb) = job.ip4;
		}
		nexthdr = esp_input_error(status);
	}
	local_bh_disable();
	xfrm_input_resume(skb, nexthdr);
	local_bh_enable();
}

/*
 * In place: the output starts before the input or at its ciphertext, so the SEC
 * writes only where it has already read. A compound frame with both buffers
 * comes back as it is, for failed jobs too. The Ethernet header an SA with a
 * queue for FMan expects is headroom here, whatever it contains.
 */
static int esp_submit(struct caam_esp_sa *sa, struct esp_job *job, u8 *in, unsigned int in_len,
		      u8 *out, u32 cmd)
{
	unsigned int in_eth = sa->eth ? ETH_HLEN : 0;
	unsigned int out_eth = sa->eth ? (sa->vlan_tag ? ETH_HLEN + VLAN_HLEN : ETH_HLEN) : 0;
	unsigned int out_len = job->out_len + out_eth;
	u8 *start, *end;
	int ret;

	in -= in_eth;
	in_len += in_eth;
	out -= out_eth;
	start = min(in, out);
	end = max(in + in_len, out + out_len);

	job->dma_len = end - start;
	job->dma = dma_map_single(sa->qi.qidev, start, job->dma_len, DMA_BIDIRECTIONAL);
	if (dma_mapping_error(sa->qi.qidev, job->dma)) {
		ret = -ENOMEM;
		goto err;
	}
	dma_to_qm_sg_one(&job->req.fd_sgt[0], job->dma + (out - start), out_len, 0);
	dma_to_qm_sg_one_last(&job->req.fd_sgt[1], job->dma + (in - start), in_len, 0);
	job->req.drv_ctx = &sa->qi;
	ret = caam_qi_enqueue_cmd(sa->qi.qidev, &job->req, cmd);
	if (!ret)
		return -EINPROGRESS;
	dma_unmap_single(sa->qi.qidev, job->dma, job->dma_len, DMA_BIDIRECTIONAL);
err:
	qi_cache_free(job);
	return ret;
}

/*
 * Transport mode (specs/w1-8-esp-transport-spec.md). The PDB holds the offsets
 * of an IPv4 header without options and an IPv6 header without extension
 * headers. Others would need a DPOVRD whose NH-offset unit is not yet proven on
 * silicon (K2): they are refused, and XFRM counts and drops them.
 */
static unsigned int esp_trs_ihl(const struct caam_esp_sa *sa)
{
	return sa->outer_v6 ? sizeof(struct ipv6hdr) : sizeof(struct iphdr);
}

static void esp_trs_output_job_done(struct caam_drv_req *req, u32 status)
{
	struct esp_job job, *j = container_of(req, struct esp_job, req);
	struct sk_buff *skb;
	unsigned int len;
	int off;

	dma_unmap_single(req->drv_ctx->qidev, j->sgt_dma, sizeof(j->sgt), DMA_TO_DEVICE);
	skb = esp_job_done(req, &job);
	off = -skb_network_offset(skb);
	if (!status) {
		len = job.outer_v6 ? sizeof(struct ipv6hdr) + ntohs(ipv6_hdr(skb)->payload_len)
				   : ntohs(ip_hdr(skb)->tot_len);
		if (len == job.out_len) {
			__skb_put(skb, job.out_len - off - skb->len);
			__skb_push(skb, off);
		} else {
			status = 1;
		}
	}
	local_bh_disable();
	xfrm_output_resume(skb_to_full_sk(skb), skb, status ? -EIO : 0);
	local_bh_enable();
}

/*
 * XFRM left a gap for ESP header and IV between the IP header and the payload.
 * The SEC gathers both and writes the packet from the IP header on: the
 * ciphertext lands on the payload, so it only writes where it has read.
 */
static int esp_trs_submit(struct caam_esp_sa *sa, struct esp_job *job, u8 *nh,
			  unsigned int ihl, u8 *data, unsigned int len)
{
	struct device *dev = sa->qi.qidev;
	int ret = -ENOMEM;

	job->dma_len = job->out_len;
	job->dma = dma_map_single(dev, nh, job->dma_len, DMA_BIDIRECTIONAL);
	if (dma_mapping_error(dev, job->dma))
		goto err;
	dma_to_qm_sg_one(&job->sgt[0], job->dma, ihl, 0);
	dma_to_qm_sg_one_last(&job->sgt[1], job->dma + (data - nh), len, 0);
	job->sgt_dma = dma_map_single(dev, job->sgt, sizeof(job->sgt), DMA_TO_DEVICE);
	if (dma_mapping_error(dev, job->sgt_dma))
		goto unmap;
	dma_to_qm_sg_one(&job->req.fd_sgt[0], job->dma, job->out_len, 0);
	dma_to_qm_sg_one_last_ext(&job->req.fd_sgt[1], job->sgt_dma, ihl + len, 0);
	job->req.drv_ctx = &sa->qi;
	ret = caam_qi_enqueue_cmd(dev, &job->req, 0);
	if (!ret)
		return -EINPROGRESS;
	dma_unmap_single(dev, job->sgt_dma, sizeof(job->sgt), DMA_TO_DEVICE);
unmap:
	dma_unmap_single(dev, job->dma, job->dma_len, DMA_BIDIRECTIONAL);
err:
	qi_cache_free(job);
	return ret;
}

static int esp_trs_output(struct caam_esp_sa *sa, struct sk_buff *skb)
{
	unsigned int ihl = esp_trs_ihl(sa);
	unsigned int hlen = sizeof(struct ip_esp_hdr) + sa->iv_len;
	unsigned int tail = esp_tail_len(sa, skb->len);
	int off = -skb_network_offset(skb);
	const struct iphdr *ip;
	struct esp_job *job;

	if (off != (int)(ihl + hlen))
		return off > (int)(ihl + hlen) ? -EOPNOTSUPP : -EINVAL;
	ip = ip_hdr(skb);
	/* XFRM points the MAC header at the protocol byte, which the SEC reads. */
	if (ip->version != (sa->outer_v6 ? 6 : 4) || (!sa->outer_v6 && ip->ihl != 5) ||
	    skb_mac_header(skb) != skb_network_header(skb) +
	    (sa->outer_v6 ? offsetof(struct ipv6hdr, nexthdr) : offsetof(struct iphdr, protocol)))
		return -EINVAL;
	if (skb_linearize_cow(skb) ||
	    (skb_tailroom(skb) < tail && pskb_expand_head(skb, 0, tail, GFP_ATOMIC)))
		return -ENOMEM;
	job = qi_cache_alloc(GFP_ATOMIC);
	if (!job)
		return -ENOMEM;
	job->skb = skb;
	job->outer_v6 = sa->outer_v6;
	job->out_len = off + skb->len + tail;
	job->req.cbk = esp_trs_output_job_done;
	return esp_trs_submit(sa, job, skb_network_header(skb), ihl, skb->data, skb->len);
}

/* The SEC returned the IP header with N in its NH byte and the length fixed. */
static void esp_trs_input_job_done(struct caam_drv_req *req, u32 status)
{
	struct esp_job job;
	struct sk_buff *skb = esp_job_done(req, &job);
	unsigned int len;
	int nexthdr;

	if (!status) {
		if (job.outer_v6) {
			len = sizeof(struct ipv6hdr) + ntohs(ipv6_hdr(skb)->payload_len);
			nexthdr = ipv6_hdr(skb)->nexthdr;
		} else {
			len = ntohs(ip_hdr(skb)->tot_len);
			nexthdr = ip_hdr(skb)->protocol;
		}
		if (len >= job.hdr_len && len <= job.out_len) {
			struct xfrm_offload *xo = xfrm_offload(skb);

			/* transport == network: xfrm{4,6}_transport_input() moves nothing */
			if (xo)
				xo->orig_mac_len = skb_mac_header_was_set(skb) ?
						   skb_mac_header_len(skb) : 0;
			__skb_trim(skb, len - job.hdr_len);
			skb_set_transport_header(skb, -(int)job.hdr_len);
			skb->ip_summed = CHECKSUM_NONE;
		} else {
			nexthdr = -EINVAL;
		}
	} else {
		nexthdr = esp_input_error(status);
	}
	local_bh_disable();
	xfrm_input_resume(skb, nexthdr);
	local_bh_enable();
}

/* In place: the header stays, the payload moves down over ESP header and IV. */
static int esp_trs_input(struct caam_esp_sa *sa, struct sk_buff *skb)
{
	unsigned int ihl = esp_trs_ihl(sa);
	unsigned int hlen = sizeof(struct ip_esp_hdr) + sa->iv_len;
	int off = -skb_network_offset(skb);
	struct esp_job *job;

	if (off != (int)ihl)
		return off > (int)ihl ? -EOPNOTSUPP : -EINVAL;
	if (skb->len < hlen + 2 + sa->icv_len ||
	    ip_hdr(skb)->version != (sa->outer_v6 ? 6 : 4))
		return -EINVAL;
	if (skb_linearize_cow(skb))
		return -ENOMEM;
	job = qi_cache_alloc(GFP_ATOMIC);
	if (!job)
		return -ENOMEM;
	job->skb = skb;
	job->iv_len = sa->iv_len;
	job->hdr_len = ihl;
	job->outer_v6 = sa->outer_v6;
	job->has_mac = false;
	job->out_len = ihl + skb->len - hlen - sa->icv_len;
	job->req.cbk = esp_trs_input_job_done;
	return esp_submit(sa, job, skb_network_header(skb), ihl + skb->len,
			  skb_network_header(skb), 0);
}

int caam_esp_output(struct caam_esp_sa *sa, struct sk_buff *skb)
{
	unsigned int l3_len = sa->outer_v6 ? sizeof(struct ipv6hdr) : sizeof(struct iphdr);
	unsigned int hdr_len = l3_len + (sa->natt ? sizeof(struct udphdr) : 0);
	unsigned int hlen = hdr_len + sizeof(struct ip_esp_hdr) + sa->iv_len;
	unsigned int tail = esp_tail_len(sa, skb->len);
	unsigned int head = hlen + (sa->eth ? ETH_HLEN : 0);
	u8 pdb_inner = (sa->inner_family == AF_INET6) ? IPPROTO_IPV6 : IPPROTO_IPIP;
	struct esp_job *job;
	unsigned int inner_len;
	u32 cmd = 0;
	u8 inner;

	if (sa->transport)
		return esp_trs_output(sa, skb);
	if (skb_network_offset(skb) != -(int)hlen)
		return -EINVAL;
	if (skb_linearize_cow(skb) ||
	    ((skb_headroom(skb) < head || skb_tailroom(skb) < tail) &&
	     pskb_expand_head(skb, SKB_DATA_ALIGN(ETH_HLEN), tail, GFP_ATOMIC)))
		return -ENOMEM;
	inner_len = esp_inner_len(skb->data, skb->len, &inner);
	if (!inner_len || inner_len != skb->len)
		return -EINVAL;
	/* Override PDB inner next-header when runtime family differs (AF_UNSPEC).
	 * With OIHI_FROM_PDB, DPOVRD OIM_LEN (bits 27:16) must stay 0; nonzero
	 * OIM_LEN underflows CAAM DECO SEQ length (0x4000xx10). */
	if (inner != pdb_inner)
		cmd = ESP_DPOVRD | inner;
	job = qi_cache_alloc(GFP_ATOMIC);
	if (!job)
		return -ENOMEM;
	*skb_mac_header(skb) = sa->natt ? IPPROTO_UDP : IPPROTO_ESP;	/* XFRM points it at the protocol field */
	job->skb = skb;
	job->outer_v6 = sa->outer_v6;
	if (sa->outer_v6)
		job->ip6 = *ipv6_hdr(skb);
	else
		job->ip4 = *ip_hdr(skb);
	job->out_len = hlen + skb->len + tail;
	job->req.cbk = esp_output_job_done;
	return esp_submit(sa, job, skb->data, skb->len, skb->data - hlen, cmd);
}
EXPORT_SYMBOL_GPL(caam_esp_output);

int caam_esp_input(struct caam_esp_sa *sa, struct sk_buff *skb)
{
	unsigned int l3_len = sa->outer_v6 ? sizeof(struct ipv6hdr) : sizeof(struct iphdr);
	unsigned int hdr_len = l3_len + (sa->natt ? sizeof(struct udphdr) : 0);
	unsigned int hlen = sizeof(struct ip_esp_hdr) + sa->iv_len;
	unsigned int head = hdr_len +
			    (sa->eth ? ETH_HLEN + (sa->vlan_tag ? VLAN_HLEN : 0) : 0);
	struct esp_job *job;
	u8 *out;

	if (sa->transport)
		return esp_trs_input(sa, skb);
	/* The SA's descriptor skips an outer header without options. */
	if (skb_network_offset(skb) != -(int)hdr_len ||
	    skb->len < hlen + sizeof(struct iphdr) + 2 + sa->icv_len)
		return -EINVAL;
	if (skb_linearize_cow(skb) ||
	    (sa->eth && skb_headroom(skb) < head &&
	     pskb_expand_head(skb, SKB_DATA_ALIGN(ETH_HLEN + VLAN_HLEN), 0, GFP_ATOMIC)))
		return -ENOMEM;
	job = qi_cache_alloc(GFP_ATOMIC);
	if (!job)
		return -ENOMEM;
	job->skb = skb;
	job->iv_len = sa->iv_len;
	job->hdr_len = hdr_len;
	job->out_len = skb->len - hlen - sa->icv_len;
	job->outer_v6 = sa->outer_v6;
	job->has_mac = sa->eth && sa->vlan_tag;
	if (job->has_mac) {
		memcpy(job->mac, skb_network_header(skb) - (ETH_HLEN + VLAN_HLEN),
		       ETH_HLEN + VLAN_HLEN);
		if (sa->outer_v6)
			job->ip6 = *ipv6_hdr(skb);
		else
			job->ip4 = *ip_hdr(skb);
		out = skb_network_header(skb);
	} else {
		out = skb->data + hlen;
	}
	job->req.cbk = esp_input_job_done;
	return esp_submit(sa, job, skb_network_header(skb), skb->len + hdr_len,
			  out, 0);
}
EXPORT_SYMBOL_GPL(caam_esp_input);
