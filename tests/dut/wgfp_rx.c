// SPDX-License-Identifier: GPL-2.0
/* Host harness for the actual wgfp_rx_frame() body, supplied at build time. */
#include <arpa/inet.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <linux/udp.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint32_t __wsum;
typedef uint16_t __sum16;

#define ETH_HLEN 14
#define IFF_UP 1
#define PACKET_HOST 0
#define MESSAGE_HANDSHAKE_INITIATION 1
#define MESSAGE_HANDSHAKE_RESPONSE 2
#define MESSAGE_HANDSHAKE_COOKIE 3
#define MESSAGE_DATA 4
#define MESSAGE_HANDSHAKE_RETRY_FLAG 0x80000000U
#define unlikely(x) (x)
#define dpaa_wgfp_stat_inc(p) (++*(p))

static inline u32 get_unaligned_le32(const void *p)
{
	const u8 *b = p;

	return (u32)b[0] | ((u32)b[1] << 8) |
	       ((u32)b[2] << 16) | ((u32)b[3] << 24);
}

struct message_handshake_initiation_hybrid { u8 raw[1348]; };
struct message_handshake_response_hybrid { u8 raw[1196]; };

struct net_device {
	unsigned int flags;
	int ifindex;
	bool running;
};
struct net { int unused; };
static struct net init_net;
static bool rx_path_blocked;
static bool xfrm_policy_allowed = true;
static bool netif_running(const struct net_device *d) { return d->running; }
static struct net *dev_net(const struct net_device *d)
{
	(void)d;
	return &init_net;
}
static bool wgfp_rx_path_blocked(struct net *net, const struct net_device *dev)
{
	(void)net;
	(void)dev;
	return rx_path_blocked;
}
static bool wgfp_rx_xfrm_policy_allows(struct net *net)
{
	(void)net;
	return xfrm_policy_allowed;
}

struct sk_buff {
	u8 storage[2048];
	u8 *data;
	u32 len;
	unsigned short protocol;
	int pkt_type, skb_iif;
};

struct dpaa_wgfp_frame {
	u8 *buf;
	u32 off, len;
};

struct peer { void *device; };
struct pst { struct peer *peer; struct net_device *wgdev; bool stopping; uint64_t rx_seen_epoch; };
static uint64_t wgfp_obs_epoch = 1;
static struct net_device wgdev = { .running = true };
struct wgfp_flow { bool del; int ifindex; struct { int family; uint16_t vlan_vid, pppoe_sid; } t; struct pst *pst; };

static int wgfp_rx_frames, wgfp_rx_stack, fast, stack, delivered_len;
static struct net_device dev = { .flags = IFF_UP, .ifindex = 3 };

static struct net_device *dev_get_by_index_rcu(struct net *net, int index)
{
	(void)net;
	return index == dev.ifindex ? &dev : NULL;
}

static struct sk_buff *netdev_alloc_skb_ip_align(struct net_device *d, u32 len)
{
	struct sk_buff *skb = calloc(1, sizeof(*skb));

	(void)d;
	if (!skb || len > sizeof(skb->storage))
		exit(2);
	skb->data = skb->storage;
	return skb;
}

static void skb_put_data(struct sk_buff *skb, const void *data, u32 len)
{
	memcpy(skb->data, data, len);
	skb->len = len;
}

static void dpaa_wgfp_drop(struct dpaa_wgfp_frame *f)
{
	memset(f->buf + f->off, 0xa5, f->len);
}

static int orp_settles;
static void dpaa_wgfp_orp_settle(void)
{
	orp_settles++;
}

static unsigned short eth_type_trans(struct sk_buff *skb, struct net_device *d)
{
	(void)d;
	skb->data += ETH_HLEN;
	skb->len -= ETH_HLEN;
	return 0;
}

static bool ip_is_fragment(const struct iphdr *ip)
{
	return (ntohs(ip->frag_off) & 0x3fff) != 0;
}

static int ip_fast_csum(const u8 *ip, int words)
{
	(void)ip;
	(void)words;
	return 0;
}

static __wsum csum_partial(const void *data, int len, __wsum sum)
{
	const u8 *p = data;

	while (len >= 2) {
		sum += ((u32)p[0] << 8) | p[1];
		p += 2;
		len -= 2;
	}
	if (len)
		sum += (u32)*p << 8;
	return sum;
}

static __sum16 finish_checksum(__wsum sum)
{
	while (sum >> 16)
		sum = (sum & 0xffff) + (sum >> 16);
	return (uint16_t)~sum;
}

static __sum16 csum_tcpudp_magic(__be32 src, __be32 dst, u32 len,
				u8 proto, __wsum sum)
{
	sum = csum_partial(&src, sizeof(src), sum);
	sum = csum_partial(&dst, sizeof(dst), sum);
	return finish_checksum(sum + len + proto);
}

static __sum16 csum_ipv6_magic(const struct in6_addr *src,
			       const struct in6_addr *dst, u32 len,
			       u8 proto, __wsum sum)
{
	sum = csum_partial(src, sizeof(*src), sum);
	sum = csum_partial(dst, sizeof(*dst), sum);
	return finish_checksum(sum + len + proto);
}

static int pskb_trim(struct sk_buff *skb, u32 len)
{
	if (len > skb->len)
		return -1;
	skb->len = len;
	return 0;
}

static void skb_reset_network_header(struct sk_buff *skb) { (void)skb; }
static void skb_set_transport_header(struct sk_buff *skb, u32 off)
{
	(void)skb;
	(void)off;
}

static void netif_receive_skb(struct sk_buff *skb)
{
	stack++;
	free(skb);
}

static void wg_packet_receive(void *device, struct sk_buff *skb)
{
	(void)device;
	fast++;
	delivered_len = skb->len;
	free(skb);
}

/* P6 (wgfp_rx_fast) declines every frame here: the P3 path is under test. */
#define READ_ONCE(x) (x)
#define atomic64_inc(p) (++*(p))
static unsigned int wgfp_rx_fast = 1;
static int wgfp_p6_punt;
static int p6_attempts;
static int wgfp_rx_fast_frame(struct dpaa_wgfp_frame *f, struct wgfp_flow *fl,
			      struct net_device *d)
{
	(void)f;
	(void)fl;
	(void)d;
	p6_attempts++;
	return 0;
}

#define atomic64_read(p) (*(p))
static int punted;
static __attribute__((unused)) int wgfp_punt(struct dpaa_wgfp_frame *f, struct wgfp_flow *fl,
					     bool withdraw)
{
	(void)f;
	(void)fl;
	punted += !withdraw;
	return 1;
}

#include "wgfp_rx_body.h"

enum packet_kind {
	VALID_DATA,
	VALID_INIT,
	VALID_RESP,
	VALID_COOKIE,
	VALID_HYBRID_RETRY_INIT,
	VALID_HYBRID_RETRY_RESP,
	SHORT_3BYTE,
	DISCO_PAYLOAD,
	STUN_PAYLOAD,
	GENEVE_DISCO_PAYLOAD,
	GENEVE_WG_PAYLOAD,
	BOGUS_RETRY_LEN,
	BOGUS_RETRY_RESP_LEN,
	BOGUS_RETRY_DATA,
	ZERO_WG_TYPE,
	UNKNOWN_WG_TYPE,
	ZERO_CHECKSUM,
	BAD_CHECKSUM,
	UDP_TOO_SHORT,
	UDP_TOO_LONG,
	TRUNCATED_UDP,
};

static u32 fill_udp_payload(enum packet_kind kind, u8 *dst)
{
	static const u8 disco_magic[6] = { 0x54, 0x53, 0xf0, 0x9f, 0x92, 0xac };
	static const u8 stun_hdr[8] = { 0x00, 0x01, 0x00, 0x00, 0x21, 0x12, 0xa4, 0x42 };
	u32 type = 0, len = 32;

	switch (kind) {
	case SHORT_3BYTE:
		memcpy(dst, "wg!", 3);
		return 3;
	case DISCO_PAYLOAD:
		memcpy(dst, disco_magic, sizeof(disco_magic));
		return 38;
	case STUN_PAYLOAD:
		memcpy(dst, stun_hdr, sizeof(stun_hdr));
		return 20;
	case GENEVE_DISCO_PAYLOAD:
		memset(dst, 0, 16);
		dst[2] = 0x7a;
		dst[3] = 0x12;
		return 16;
	case GENEVE_WG_PAYLOAD:
		memset(dst, 0, 40);
		dst[2] = 0x7a;
		dst[3] = 0x11;
		dst[8] = MESSAGE_DATA;
		return 40;
	case VALID_INIT:
		type = MESSAGE_HANDSHAKE_INITIATION;
		len = 148;
		break;
	case VALID_RESP:
		type = MESSAGE_HANDSHAKE_RESPONSE;
		len = 92;
		break;
	case VALID_COOKIE:
		type = MESSAGE_HANDSHAKE_COOKIE;
		len = 64;
		break;
	case VALID_HYBRID_RETRY_INIT:
		type = MESSAGE_HANDSHAKE_INITIATION | MESSAGE_HANDSHAKE_RETRY_FLAG;
		len = sizeof(struct message_handshake_initiation_hybrid);
		break;
	case VALID_HYBRID_RETRY_RESP:
		type = MESSAGE_HANDSHAKE_RESPONSE | MESSAGE_HANDSHAKE_RETRY_FLAG;
		len = sizeof(struct message_handshake_response_hybrid);
		break;
	case BOGUS_RETRY_LEN:
		type = MESSAGE_HANDSHAKE_INITIATION | MESSAGE_HANDSHAKE_RETRY_FLAG;
		len = 148;
		break;
	case BOGUS_RETRY_RESP_LEN:
		type = MESSAGE_HANDSHAKE_RESPONSE | MESSAGE_HANDSHAKE_RETRY_FLAG;
		len = 92;
		break;
	case BOGUS_RETRY_DATA:
		type = MESSAGE_DATA | MESSAGE_HANDSHAKE_RETRY_FLAG;
		len = 32;
		break;
	case ZERO_WG_TYPE:
		type = 0;
		len = 32;
		break;
	case UNKNOWN_WG_TYPE:
		type = 5;
		len = 32;
		break;
	default:
		type = MESSAGE_DATA;
		len = 32;
		break;
	}
	dst[0] = (u8)type;
	dst[1] = (u8)(type >> 8);
	dst[2] = (u8)(type >> 16);
	dst[3] = (u8)(type >> 24);
	return len;
}

static int test_packet(int family, enum packet_kind kind, bool expect_fast,
		       bool blocked, bool policy_allowed)
{
	u8 frame[1600] = { 0 };
	u32 hl = family == AF_INET ? sizeof(struct iphdr) : sizeof(struct ipv6hdr);
	struct udphdr *udp = (struct udphdr *)(frame + ETH_HLEN + hl);
	u32 pay_len = fill_udp_payload(kind, (u8 *)(udp + 1));
	u32 udp_len = sizeof(struct udphdr) + pay_len;
	u32 ip_len = hl + (kind == TRUNCATED_UDP ? 4 : udp_len);
	struct dpaa_wgfp_frame f = { .buf = frame, .len = ETH_HLEN + ip_len };
	struct peer peer = { 0 };
	struct pst pst = { .peer = &peer, .wgdev = &wgdev, .rx_seen_epoch = wgfp_obs_epoch };
	struct wgfp_flow flow = { .ifindex = 3, .t.family = family, .pst = &pst };
	struct iphdr *ip = (struct iphdr *)(frame + ETH_HLEN);
	struct ipv6hdr *ip6 = (struct ipv6hdr *)(frame + ETH_HLEN);
	__sum16 checksum;

	if (family == AF_INET) {
		ip->version = 4;
		ip->ihl = 5;
		ip->tot_len = htons(ip_len);
		ip->protocol = IPPROTO_UDP;
		ip->saddr = htonl(0x0a000001);
		ip->daddr = htonl(0x0a000002);
	} else {
		ip6->version = 6;
		ip6->payload_len = htons(ip_len - hl);
		ip6->nexthdr = IPPROTO_UDP;
		ip6->saddr.s6_addr[15] = 1;
		ip6->daddr.s6_addr[15] = 2;
	}
	udp->source = htons(10000);
	udp->dest = htons(51820);
	udp->len = htons(udp_len);
	if (family == AF_INET)
		checksum = csum_tcpudp_magic(ip->saddr, ip->daddr, udp_len,
					     IPPROTO_UDP, csum_partial(udp, udp_len, 0));
	else
		checksum = csum_ipv6_magic(&ip6->saddr, &ip6->daddr, udp_len,
					   IPPROTO_UDP, csum_partial(udp, udp_len, 0));
	udp->check = htons(checksum ? checksum : 0xffff);
	if (kind == ZERO_CHECKSUM)
		udp->check = 0;
	else if (kind == BAD_CHECKSUM)
		udp->check ^= htons(1);
	else if (kind == UDP_TOO_SHORT)
		udp->len = htons(sizeof(*udp) - 1);
	else if (kind == UDP_TOO_LONG)
		udp->len = htons(udp_len + 1);

	fast = stack = delivered_len = wgfp_rx_frames = wgfp_rx_stack = 0;
	wgfp_p6_punt = p6_attempts = orp_settles = 0;
	rx_path_blocked = blocked;
	xfrm_policy_allowed = policy_allowed;
	if (wgfp_rx_frame(&f, &flow) != 1 ||
	    orp_settles != 1 ||
	    wgfp_p6_punt != (int)(wgfp_rx_fast != 0) ||
	    p6_attempts != (wgfp_rx_fast && !blocked && policy_allowed) ||
	    fast != expect_fast || stack != !expect_fast ||
	    wgfp_rx_frames != expect_fast || wgfp_rx_stack != !expect_fast ||
	    (expect_fast && delivered_len != (int)ip_len)) {
		fprintf(stderr, "p6=%u family=%d kind=%d fast=%d stack=%d len=%d\n",
			wgfp_rx_fast, family, kind, fast, stack, delivered_len);
		return 1;
	}
	return 0;
}

int main(void)
{
	int failures = 0;

	for (unsigned int p6 = 0; p6 <= 1; p6++) {
		wgfp_rx_fast = p6;
		failures += test_packet(AF_INET, VALID_DATA, true, false, true);
		failures += test_packet(AF_INET6, VALID_DATA, true, false, true);
		failures += test_packet(AF_INET, VALID_INIT, true, false, true);
		failures += test_packet(AF_INET, VALID_RESP, true, false, true);
		failures += test_packet(AF_INET, VALID_COOKIE, true, false, true);
		failures += test_packet(AF_INET, VALID_HYBRID_RETRY_INIT, true, false, true);
		failures += test_packet(AF_INET6, VALID_HYBRID_RETRY_RESP, true, false, true);
		failures += test_packet(AF_INET, SHORT_3BYTE, false, false, true);
		failures += test_packet(AF_INET6, SHORT_3BYTE, false, false, true);
		failures += test_packet(AF_INET, DISCO_PAYLOAD, false, false, true);
		failures += test_packet(AF_INET6, DISCO_PAYLOAD, false, false, true);
		failures += test_packet(AF_INET, STUN_PAYLOAD, false, false, true);
		failures += test_packet(AF_INET6, STUN_PAYLOAD, false, false, true);
		failures += test_packet(AF_INET, GENEVE_DISCO_PAYLOAD, false, false, true);
		failures += test_packet(AF_INET6, GENEVE_WG_PAYLOAD, false, false, true);
		failures += test_packet(AF_INET, BOGUS_RETRY_LEN, false, false, true);
		failures += test_packet(AF_INET6, BOGUS_RETRY_RESP_LEN, false, false, true);
		failures += test_packet(AF_INET, BOGUS_RETRY_DATA, false, false, true);
		failures += test_packet(AF_INET, ZERO_WG_TYPE, false, false, true);
		failures += test_packet(AF_INET, UNKNOWN_WG_TYPE, false, false, true);
	}
	wgfp_rx_fast = 1;
	failures += test_packet(AF_INET, ZERO_CHECKSUM, true, false, true);
	failures += test_packet(AF_INET, BAD_CHECKSUM, false, false, true);
	failures += test_packet(AF_INET6, ZERO_CHECKSUM, false, false, true);
	failures += test_packet(AF_INET6, BAD_CHECKSUM, false, false, true);
	failures += test_packet(AF_INET, UDP_TOO_SHORT, false, false, true);
	failures += test_packet(AF_INET6, UDP_TOO_LONG, false, false, true);
	failures += test_packet(AF_INET, TRUNCATED_UDP, false, false, true);
	failures += test_packet(AF_INET, VALID_DATA, false, true, true);
	failures += test_packet(AF_INET, VALID_DATA, false, false, false);

	/* 63f84dd2: a frame for a downed WireGuard device, or a flow without its peer state, is
	 * declined before anything is consumed (the caller keeps the frame) */
	{
		u8 frame[64] = { 0 };
		struct dpaa_wgfp_frame f = { .buf = frame, .len = sizeof(frame) };
		struct peer peer = { 0 };
		struct pst pst = { .peer = &peer, .wgdev = &wgdev, .rx_seen_epoch = wgfp_obs_epoch };
		struct wgfp_flow flow = { .ifindex = 3, .t.family = AF_INET, .pst = &pst };

		fast = stack = 0;
		wgdev.running = false;
		failures += wgfp_rx_frame(&f, &flow) != 0 || fast || stack;
		wgdev.running = true;
		flow.pst = NULL;
		failures += wgfp_rx_frame(&f, &flow) != 0 || fast || stack;
	}

	/* A record that outlives its admission (withdrawn, policy changed, teardown)
	 * still delivers frames: all of them go to the stack, none to WireGuard. */
	for (int i = 0; i < 4; i++) {
		u8 frame[64] = { 0 };
		struct dpaa_wgfp_frame f = { .buf = frame, .len = sizeof(frame) };
		struct peer peer = { 0 };
		struct pst pst = { .peer = &peer, .wgdev = &wgdev,
				   .rx_seen_epoch = wgfp_obs_epoch - (i == 2),
				   .stopping = i == 3 };
		struct wgfp_flow flow = { .ifindex = 3, .t.family = AF_INET, .pst = &pst,
					  .del = i == 1 };

		fast = p6_attempts = punted = 0;
		rx_path_blocked = false;
		xfrm_policy_allowed = true;
		wgfp_rx_frame(&f, &flow);
		if (punted != !!i || p6_attempts != !i || fast) {
			fprintf(stderr, "ended admission %d: punted=%d p6=%d fast=%d\n",
				i, punted, p6_attempts, fast);
			failures++;
		}
	}
	return failures ? 1 : 0;
}
