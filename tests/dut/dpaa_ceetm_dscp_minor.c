// SPDX-License-Identifier: GPL-2.0
/* Host harness for dpaa_ceetm_dscp_sw_minor_lookup(), extracted into minor.h. */
#include <arpa/inet.h>
#include <assert.h>
#include <linux/if_ether.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;

#define VLAN_HLEN 4
#define DPAA_DSCP_ON 1
#define DPAA_CEETM_DSCP_SHIFT 2
#define DPAA_CEETM_DSCP_COUNT 64
#define smp_load_acquire(p) (*(p))
#define READ_ONCE(x) (x)

struct vlan_hdr { __be16 h_vlan_TCI, h_vlan_encapsulated_proto; };
struct net_device { int unused; };
struct sk_buff { __be16 protocol; int nh; unsigned int headlen, len; u8 *data; };

static struct net_device dev;
static int dpaa_ceetm_dscp_state = DPAA_DSCP_ON;
static struct net_device *dpaa_ceetm_dscp_owner = &dev;
static u32 dpaa_ceetm_dscp_sw_minor[DPAA_CEETM_DSCP_COUNT];

static bool eth_type_vlan(__be16 p) { return p == htons(ETH_P_8021Q) || p == htons(ETH_P_8021AD); }
static int skb_network_offset(const struct sk_buff *skb) { return skb->nh; }
static const void *skb_header_pointer(const struct sk_buff *skb, int off, int len, void *buf)
{
	if (off + len > (int)skb->len)
		return NULL;
	if (off + len <= (int)skb->headlen)
		return skb->data + off;
	memcpy(buf, skb->data + off, len);
	return buf;
}
static u8 ipv4_get_dsfield(const struct iphdr *h) { return h->tos; }
static u8 ipv6_get_dsfield(const struct ipv6hdr *h)
{ return ntohs(*(const __be16 *)h) >> 4; }

#include "minor.h"

static u8 frame[128];

/* DSCP 46 behind @tags in-frame tags; the rest of the frame reads as DSCP 21. */
static u32 lookup(int tags, bool v6, int nh, unsigned int headlen, unsigned int len)
{
	int off = 12, i;
	__be16 first;

	memset(frame, 0x55, sizeof(frame));
	for (i = 0; i < tags; i++, off += 4)
		*(__be16 *)(frame + off) = htons(i || tags == 1 ? ETH_P_8021Q : ETH_P_8021AD);
	*(__be16 *)(frame + off) = htons(v6 ? ETH_P_IPV6 : ETH_P_IP);
	off += 2;
	if (v6)
		*(__be16 *)(frame + off) = htons(0x6000 | (46 << 2) << 4);
	else
		frame[off + 1] = 46 << 2;
	memcpy(&first, frame + 12, 2);
	struct sk_buff skb = { .protocol = first, .nh = nh, .headlen = headlen,
			       .len = len, .data = frame };
	return dpaa_ceetm_dscp_sw_minor_lookup(&dev, &skb);
}

int main(void)
{
	dpaa_ceetm_dscp_sw_minor[46] = 7;
	dpaa_ceetm_dscp_sw_minor[21] = 99;

	for (int v6 = 0; v6 < 2; v6++) {
		assert(lookup(0, v6, 14, 128, 128) == 7);
		/* Tagged: the network header may name the tag or the IP header. */
		assert(lookup(1, v6, 14, 128, 128) == 7);
		assert(lookup(1, v6, 18, 128, 128) == 7);
		assert(lookup(2, v6, 14, 128, 128) == 7);
		assert(lookup(2, v6, 22, 128, 128) == 7);
		/* Only the Ethernet header is linear. */
		assert(lookup(1, v6, 14, 14, 128) == 7);
		/* Truncated. */
		assert(lookup(1, v6, 14, 20, 20) == 0);
	}
	assert(lookup(3, false, 14, 128, 128) == 0);
	puts("dpaa_ceetm_dscp_minor: OK");
	return 0;
}
