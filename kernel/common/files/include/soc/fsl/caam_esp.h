/* SPDX-License-Identifier: GPL-2.0 */
/*
 * ESP tunnel SAs run by the SEC's protocol engine. CPUs use caam_esp_output()
 * and caam_esp_input(). An outbound SA can also have a queue for FMan, whose
 * results the SEC enqueues to out_fqid: both share the SA's sequence numbers.
 * IPv4 and IPv6 outer headers. Ciphers: see esp_sa.c.
 *
 * A transport SA (CAAM_ESP_TRANSPORT) runs the SEC's legacy IPsec protocol on
 * frames from CPUs only: no NAT-T, no out_fqid, and only IP headers without
 * IPv4 options or IPv6 extension headers.
 */
#ifndef __SOC_FSL_CAAM_ESP_H
#define __SOC_FSL_CAAM_ESP_H

#include <linux/types.h>
#include <soc/fsl/qman.h>

struct caam_esp_sa;
struct sk_buff;

struct caam_esp_params {
	bool encap;
	const char *cipher;	/* crypto API name, as in struct xfrm_state */
	const u8 *key;		/* with the salt or nonce at its end; not kept */
	unsigned int key_len;	/* both together, in bytes */
	const char *auth;	/* "hmac(...)", NULL for GCM and CCM */
	const u8 *auth_key;	/* not kept */
	unsigned int auth_key_len;
	unsigned int icv_len;	/* in bytes */
	__be32 spi;		/* encap */
	bool transport;		/* ESP transport mode; saddr*, daddr*, copy_df unused */
	bool outer_v6;		/* outer header is IPv6 (saddr6/daddr6); transport: the SA's IP version */
	u8 inner_family;	/* AF_INET or AF_INET6; 0 treats PDB default as IPv4 */
	__be32 saddr, daddr;	/* encap: outer IPv4 header */
	__be32 saddr6[4], daddr6[4];	/* encap: outer IPv6 header */
	bool copy_df;		/* encap: the outer DF bit follows the inner one (IPv4) */
	bool esn;		/* Extended Sequence Numbers (RFC 4303 / 4304) */
	bool natt;		/* RFC 3948 UDP encapsulation (IPPROTO_UDP) */
	__be16 sport, dport;	/* natt: outer UDP source & destination ports */
	u64 last_seq;		/* encap: last number sent, 0 for a new SA */
	unsigned int replay_window;	/* decap: 0, 32, 64 or 128; transport: 0, 32 or 64 */
	/* A queue for frames from FMan. 0: none. */
	u32 out_fqid;		/* results, failed ones too: check fd->status */
	u8 bpid;		/* output buffers; input buffers return to theirs */
	u16 buf_size;
	u16 vlan_tag;		/* decap with out_fqid: private 802.1Q SA tag (1..4094) */
	bool inner_any;		/* decap with vlan_tag: the SEC writes each packet's EtherType */
};

/*
 * FMan's frames are IPv4 packets behind the Ethernet header (no VLAN tag) that the
 * ESP packet is to have; the SEC copies it. Output starts CAAM_ESP_HEADROOM bytes
 * into one buffer of bpid, at the Ethernet header. All frames of one SA must reach
 * the SEC with the same ICID, those from CPUs too, or it does not keep them in
 * order and can send a sequence number twice.
 */
#define CAAM_ESP_HEADROOM	128

/* struct caam_esp_params has transport. */
#define CAAM_ESP_TRANSPORT

struct caam_esp_sa *caam_esp_sa_create(const struct caam_esp_params *p);
/* FMan's queue, 0 without one. */
u32 caam_esp_sa_fqid(const struct caam_esp_sa *sa);
/* Last sequence number sent or highest one received. */
u64 caam_esp_sa_seq(const struct caam_esp_sa *sa);
/*
 * Sleeps, normally for milliseconds, at worst for about 35 s. The caller has
 * stopped all producers first. An error means the SEC may still use the SA:
 * it is then kept for good, and out_fqid and the pool must be kept as well.
 */
int caam_esp_sa_destroy(struct caam_esp_sa *sa);

/*
 * The input and output functions of an XFRM type.
 * -EINPROGRESS: the skb comes back through xfrm_output_resume() or
 * xfrm_input_resume() in softirq context. Otherwise the caller still owns it.
 */
int caam_esp_output(struct caam_esp_sa *sa, struct sk_buff *skb);
int caam_esp_input(struct caam_esp_sa *sa, struct sk_buff *skb);

#endif
