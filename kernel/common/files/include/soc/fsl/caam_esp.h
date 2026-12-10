/* SPDX-License-Identifier: GPL-2.0 */
/*
 * ESP tunnel SAs that the SEC runs on its own: FMan (or a CPU) enqueues whole
 * packets to the SA's frame queue, and the SEC enqueues the result to out_fqid.
 * Only IPv4 in IPv4 with 32-bit sequence numbers. Ciphers: see esp_sa.c.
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
	__be32 saddr, daddr;	/* encap: outer header */
	bool copy_df;		/* encap: the outer DF bit follows the inner one */
	u32 last_seq;		/* encap: last number sent, 0 for a new SA */
	unsigned int replay_window;	/* decap: 0, 32, 64 or 128 */
	/* For frames FMan sends to the SA. 0: only caam_esp_output() and _input(). */
	u32 out_fqid;		/* results, failed ones too: check fd->status */
	u8 bpid;		/* output buffers; input buffers return to theirs */
	u16 buf_size;
	qman_cb_mr ern;		/* only for a caller that enqueues from a CPU */
};

/*
 * Input frames start at the IP header, without Ethernet, in BMan buffers. Output
 * starts CAAM_ESP_HEADROOM bytes into one buffer of bpid, at the IP header.
 * All frames of one SA must reach the SEC with the same ICID, or it does not
 * keep them in order and can send a sequence number twice.
 */
#define CAAM_ESP_HEADROOM	128

struct caam_esp_sa *caam_esp_sa_create(const struct caam_esp_params *p);
struct qman_fq *caam_esp_sa_fq(struct caam_esp_sa *sa);
/* Last sequence number sent or highest one received. */
u32 caam_esp_sa_seq(const struct caam_esp_sa *sa);
/*
 * Sleeps, normally for milliseconds, at worst for about 35 s. The caller has
 * stopped all producers first. An error means the SEC may still use the SA:
 * it is then kept for good, and out_fqid and the pool must be kept as well.
 */
int caam_esp_sa_destroy(struct caam_esp_sa *sa);

/*
 * The input and output functions of an XFRM type, for an SA without out_fqid.
 * -EINPROGRESS: the skb comes back through xfrm_output_resume() or
 * xfrm_input_resume() in softirq context. Otherwise the caller still owns it.
 */
int caam_esp_output(struct caam_esp_sa *sa, struct sk_buff *skb);
int caam_esp_input(struct caam_esp_sa *sa, struct sk_buff *skb);

#endif
