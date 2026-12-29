/* Host ASan/UBSan behavioral harness for wireguard/fastpath.c audit fixes. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <arpa/inet.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint16_t __be16;
typedef uint32_t __be32;
typedef struct { int64_t counter; } atomic64_t;

#define WGFP_OBS_PER_CPU 8
#define WGFP_OBS_TTL 3000UL
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define smp_rmb() __sync_synchronize()
#define time_after(a, b) ((long)((b) - (a)) < 0)

static unsigned long mock_jiffies = 10000;
#define jiffies mock_jiffies

static atomic64_t wgfp_obs_epoch = { 1 };
static inline u64 atomic64_read(const atomic64_t *v) { return (u64)v->counter; }

struct endpoint {
	union {
		struct sockaddr addr;
		struct sockaddr_in addr4;
		struct sockaddr_in6 addr6;
	};
};

struct net_device { int ifindex; };
struct wg_device { u16 incoming_port; struct net_device *dev; };
struct wg_peer { struct wg_device *device; struct endpoint endpoint; };

struct dpaa_wgfp_tuple {
	u8 family;
	u8 proto;
	__be16 sport;
	__be16 dport;
	__be32 saddr;
	__be32 daddr;
	struct in6_addr saddr6;
	struct in6_addr daddr6;
};

struct wgfp_pst {
	struct wg_peer *peer;
	struct net_device *wgdev;
	u64 rx_min_obs_seq;
};

struct wgfp_tmpl {
	u8 family;
	u16 l2_hlen;
	u16 hlen;
	u8 hdr[128];
};

struct iphdr {
	u8 ihl_ver;
	u8 tos;
	__be16 tot_len;
	__be16 id;
	__be16 frag_off;
	u8 ttl;
	u8 protocol;
	__be16 check;
	__be32 saddr;
	__be32 daddr;
};

struct ipv6hdr {
	u32 vtc_flow;
	__be16 payload_len;
	u8 nexthdr;
	u8 hop_limit;
	struct in6_addr saddr;
	struct in6_addr daddr;
};

struct udphdr {
	__be16 source;
	__be16 dest;
	__be16 len;
	__be16 check;
};

struct wgfp_obs {
	struct dpaa_wgfp_tuple t;
	int wg_ifindex;
	int ifindex;
	unsigned long jiffies;
	u64 epoch;
	u64 obs_seq;
};

struct wgfp_obs_ring {
	u32 seq;
	struct wgfp_obs e[WGFP_OBS_PER_CPU];
	u32 next;
};

#define NR_MOCK_CPUS 4
static struct wgfp_obs_ring mock_rings[NR_MOCK_CPUS];
#define for_each_possible_cpu(cpu) for ((cpu) = 0; (cpu) < NR_MOCK_CPUS; (cpu)++)
#define per_cpu_ptr(sym, cpu) (&mock_rings[(cpu)])

static bool wgfp_endpoint_is(const struct wg_peer *peer,
			     const struct dpaa_wgfp_tuple *t)
{
	if (peer->endpoint.addr.sa_family != t->family)
		return false;
	if (t->family == AF_INET)
		return peer->endpoint.addr4.sin_addr.s_addr == t->saddr &&
		       peer->endpoint.addr4.sin_port == t->sport;
	return peer->endpoint.addr6.sin6_port == t->sport &&
	       !memcmp(&peer->endpoint.addr6.sin6_addr, &t->saddr6, 16);
}

#include "wgfp_audit_body.h"

int main(void)
{
	struct net_device wgdev = { .ifindex = 7 };
	struct wg_device wg = { .incoming_port = 51820, .dev = &wgdev };
	struct wg_peer peer = { .device = &wg };
	struct wgfp_pst pst = { .peer = &peer, .wgdev = &wgdev };
	struct dpaa_wgfp_tuple rt = {};
	int ifindex = 0;
	u64 epoch = 0;

	peer.endpoint.addr.sa_family = AF_INET;
	peer.endpoint.addr4.sin_addr.s_addr = htonl(0x0a000002);
	peer.endpoint.addr4.sin_port = htons(51820);

	/* 1. Stale listen-port observation on CPU0 must be ignored when port changes. */
	memset(mock_rings, 0, sizeof(mock_rings));
	mock_rings[0].e[0] = (struct wgfp_obs) {
		.t = {
			.family = AF_INET,
			.saddr = htonl(0x0a000002),
			.daddr = htonl(0x0a000001),
			.sport = htons(51820),
			.dport = htons(51820),
		},
		.wg_ifindex = 7,
		.ifindex = 3,
		.jiffies = 9500,
		.epoch = 1,
	};
	wg.incoming_port = 51821; /* listen-port changed */
	assert(!wgfp_rx_observed(&pst, &rt, &ifindex, &epoch));

	/* 2. Newest jiffies across CPUs must win over older CPU0 observation. */
	wg.incoming_port = 51820;
	mock_rings[1].e[2] = (struct wgfp_obs) {
		.t = {
			.family = AF_INET,
			.saddr = htonl(0x0a000002),
			.daddr = htonl(0x0a000009),
			.sport = htons(51820),
			.dport = htons(51820),
		},
		.wg_ifindex = 7,
		.ifindex = 4, /* peer roamed to port 4 */
		.jiffies = 9900,
		.epoch = 1,
	};
	assert(wgfp_rx_observed(&pst, &rt, &ifindex, &epoch));
	assert(ifindex == 4 && rt.daddr == htonl(0x0a000009));

	/* 2b. Scoped rx_min_obs_seq rejects pre-revoke observations without touching epoch. */
	mock_rings[1].e[2].obs_seq = 5;
	pst.rx_min_obs_seq = 6;
	assert(!wgfp_rx_observed(&pst, &rt, &ifindex, &epoch));
	mock_rings[1].e[2].obs_seq = 6;
	assert(wgfp_rx_observed(&pst, &rt, &ifindex, &epoch));
	pst.rx_min_obs_seq = 0;

	/* 3. wgfp_endpoint_matches() must reject stale udp->source after listen-port change. */
	struct wgfp_tmpl tmpl = { .family = AF_INET, .l2_hlen = 14, .hlen = 14 + sizeof(struct iphdr) + sizeof(struct udphdr) };
	struct iphdr *ip = (struct iphdr *)(tmpl.hdr + tmpl.l2_hlen);
	struct udphdr *udp = (struct udphdr *)(tmpl.hdr + tmpl.hlen - sizeof(*udp));
	ip->daddr = htonl(0x0a000002);
	udp->source = htons(51820);
	udp->dest = htons(51820);
	assert(wgfp_endpoint_matches(&peer, &tmpl));
	wg.incoming_port = 51821;
	assert(!wgfp_endpoint_matches(&peer, &tmpl));

	puts("wgfp_rx_observed: ALL PASS");
	return 0;
}
