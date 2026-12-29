// SPDX-License-Identifier: GPL-2.0
/* Host harness for P3 admission: only an exact outer tuple observed on the
 * stack, on that ingress port, may install a receive record. */
#include <arpa/inet.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <linux/udp.h>
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef struct { uint64_t counter; } atomic64_t;
typedef struct { int counter; } atomic_t;

#define ATOMIC64_INIT(v) { (v) }
#define ATOMIC_INIT(v) { (v) }
#define atomic64_read(a) ((a)->counter)
#define atomic64_inc_return(a) (++(a)->counter)
#define atomic_read(a) ((a)->counter)
#define NOISE_PUBLIC_KEY_LEN 32
#define HZ 250UL
#define time_after(a, b) ((long)((b) - (a)) < 0)
#define DPAA_WGFP_MAX_CONTIG_MTU 3300
#define ETH_P_IP 0x0800
#define ETH_P_IPV6 0x86dd
#define GFP_ATOMIC 0
#define WGFP_FLOW_MAX 16
#define WGFP_PENDING 1
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define smp_wmb() do { } while (0)
#define smp_rmb() do { } while (0)
#define pr_info_once(...) (++notices)
#define hash_add_rcu(table, ...) ((void)(table))
#define DEFINE_PER_CPU(type, name) type name
#define this_cpu_ptr(p) (p)
#define per_cpu_ptr(p, cpu) ((void)(cpu), (p))
#define for_each_possible_cpu(cpu) for ((cpu) = 0; (cpu) < 1; (cpu)++)
#define module_param(...)
#define MODULE_PARM_DESC(...)

#define skb_transport_header(skb) ((skb)->data + 20)
#define skb_tail_pointer(skb) ((skb)->tail)
#define udp_hdr(skb) ((struct udphdr *)skb_transport_header(skb))
#define ip_hdr(skb) ((struct iphdr *)(skb)->data)
#define ipv6_hdr(skb) ((struct ipv6hdr *)(skb)->data)
#define ip_is_fragment(iph) ((iph)->frag_off & htons(0x3fff))

#define IFF_LOOPBACK 0x8
struct sk_buff {
	struct net_device *dev;
	u8 *head, *data, *tail;
	__be16 protocol;
	int skb_iif;
};

struct net_device {
	int ifindex;
	unsigned int mtu, flags;
	bool down;
};
#define netif_running(dev) (!(dev)->down)
#define dev_net(dev) ((void)(dev), (struct net *)&init_net)

struct wg_device {
	struct net_device *dev;
	uint16_t incoming_port;
};

struct dpaa_wgfp_tuple {
	union { u32 saddr; struct in6_addr saddr6; };
	union { u32 daddr; struct in6_addr daddr6; };
	u16 sport, dport;
	u8 proto, family, pad[2];
	u16 vlan_vid, pppoe_sid;
};

#define ETH_ALEN 6
#define VLAN_VID_MASK 0x0fff
#define max(a, b) ((a) > (b) ? (a) : (b))
#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)
static inline void ether_addr_copy(u8 *dst, const u8 *src) { memcpy(dst, src, ETH_ALEN); }
static inline bool ether_addr_equal(const u8 *a, const u8 *b) { return !memcmp(a, b, ETH_ALEN); }

struct wgfp_l2_path {
	int phys_ifindex;
	u8 peer_mac[6];
	u8 src_mac[6];
	u16 vlan_vid;
	u16 pppoe_sid;
	bool has_vlan;
	bool has_pppoe;
	bool vlan_stacked;
};
static bool vlan_stacked;

static bool wgfp_resolve_l2_path(struct net_device *dev,
				 struct wgfp_l2_path *out)
{
	memset(out, 0, sizeof(*out));
	if (!dev)
		return false;
	out->phys_ifindex = dev->ifindex;
	out->vlan_stacked = vlan_stacked;
	return true;
}

struct endpoint {
	union {
		struct sockaddr addr;
		struct sockaddr_in addr4;
		struct sockaddr_in6 addr6;
	};
};

struct wg_peer {
	struct endpoint endpoint;
	struct wg_device *device;
	struct { u8 remote_static[NOISE_PUBLIC_KEY_LEN]; } handshake;
	bool is_dead;
};

struct wgfp_flow;
struct wgfp_pst {
	struct wg_peer *peer;
	struct net_device *wgdev;
	struct wgfp_flow *rxfl;
	struct dpaa_wgfp_tuple rx_seen;
	int rx_seen_ifindex;
	u64 rx_seen_epoch;
	u64 rx_min_obs_seq;
	unsigned int nflows;
	bool stopping;
};
struct wgfp_flow {
	struct dpaa_wgfp_tuple t;
	struct wgfp_pst *pst;
	int ifindex, node, state;
	u32 hash;
	u8 dst_mac[ETH_ALEN];
	unsigned long since;
	bool rx, del;
};

static int wgfp_flows_lock, wgfp_flow_work, ctrl_wq;
static int *wgfp_wq(void) { return &ctrl_wq; }
struct net;
static bool outer_natted;
static bool wgfp_outer_ct_natted(struct net *net, u8 family, const void *saddr, const void *daddr,
				 __be16 sport, __be16 dport)
{
	(void)net; (void)family; (void)saddr; (void)daddr; (void)sport; (void)dport;
	return outer_natted;
}
static int wgfp_flows;
static unsigned int wgfp_nflows, work_queued, notices;
static unsigned long jiffies;

static void spin_lock_bh(int *lock) { (void)lock; }
static void spin_unlock_bh(int *lock) { (void)lock; }
static bool wgfp_tuple_eq(const struct dpaa_wgfp_tuple *a,
			  const struct dpaa_wgfp_tuple *b)
{
	return memcmp(a, b, sizeof(*a)) == 0;
}
static u32 wgfp_tuple_hash(const struct dpaa_wgfp_tuple *tuple)
{
	(void)tuple;
	return 1;
}
static struct wgfp_flow *wgfp_flow_find_tuple(
	const struct dpaa_wgfp_tuple *tuple, int ifindex, u32 hash)
{
	(void)tuple;
	(void)ifindex;
	(void)hash;
	return NULL;
}
/* Linux 7.x typed allocators (kzalloc_obj & co.) over the mock kzalloc. */
#ifndef kzalloc_obj
#define kzalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#define kzalloc_objs(x, n, ...) kzalloc(sizeof(x) * (n), 0)
#define kmalloc_obj(x, ...) kzalloc(sizeof(x), 0)
#endif
static void *kzalloc(size_t size, int flags)
{
	(void)flags;
	return calloc(1, size);
}
static struct net { struct { unsigned int base_seq, commits; u8 gencursor; } nft; } init_net;
#define CONFIG_NF_TABLES 1
#define IS_ENABLED(x) (x)
static unsigned int grace_periods;
#define atomic64_set(a, v) ((a)->counter = (v))
#define DEFINE_MUTEX(n) int n
static void mutex_lock(int *lock) { assert(!*lock); *lock = 1; }
static void mutex_unlock(int *lock) { assert(*lock); *lock = 0; }
#define smp_load_acquire(p) (*(p))
#define smp_store_release(p, v) (*(p) = (v))
/* a packet judged by the old rules that is observed within the grace period */
static void (*late_packet)(void);
static void synchronize_rcu(void)
{
	grace_periods++;
	if (late_packet)
		late_packet();
}
#define atomic64_inc(a) ((a)->counter++)
static struct net_device fake_dev = { .mtu = 1500 };
static struct net_device *dev_get_by_index(void *net, int ifindex)
{
	(void)net;
	fake_dev.ifindex = ifindex;
	return ifindex ? &fake_dev : NULL;
}
#define dev_put(dev) ((void)(dev))
#define dpaa_wgfp_family_ok(dev, family) ((void)(dev), (void)(family), true)
static void queue_work(int *queue, int *work)
{
	assert(queue == &ctrl_wq);
	(void)work;
	work_queued++;
}

#include "wgfp_rx_admission_body.h"

static void obs_put(struct net_device *dev, struct dpaa_wgfp_tuple *t,
		    int ifindex)
{
	struct wgfp_obs_ring *ring = &wgfp_obs;
	struct wgfp_obs *o = &ring->e[0];

	ring->seq++;
	o->t = *t;
	o->wg_ifindex = dev->ifindex;
	o->ifindex = ifindex;
	o->jiffies = jiffies;
	o->epoch = atomic64_read(&wgfp_obs_epoch);
	ring->seq++;
}

static struct net_device *late_dev;
static struct dpaa_wgfp_tuple *late_tuple;
static void late_obs(void) { obs_put(late_dev, late_tuple, late_dev->ifindex); }

static void obs_clear(void)
{
	memset(&wgfp_obs, 0, sizeof(wgfp_obs));
}

/* A packet of @t through the real per-packet hook. */
static void rx_packet(struct wg_device *wg, struct net_device *in,
		      const struct dpaa_wgfp_tuple *t)
{
	u8 buf[60] = {};
	struct iphdr *ip = (struct iphdr *)buf;
	struct udphdr *udp = (struct udphdr *)(buf + 20);
	struct sk_buff skb = { .dev = in, .head = buf, .data = buf,
			       .tail = buf + sizeof(buf), .protocol = htons(ETH_P_IP),
			       .skb_iif = in->ifindex };

	ip->version = 4;
	ip->ihl = 5;
	ip->protocol = IPPROTO_UDP;
	ip->saddr = t->saddr;
	ip->daddr = t->daddr;
	udp->source = t->sport;
	udp->dest = t->dport;
	wg_fastpath_rx_observe(wg, &skb);
}

/*
 * A record that works hides its own packets from the observer. It must live
 * on through silence, and end for every reason that is not silence.
 */
static int test_held_record(struct wgfp_pst *pst, struct wg_device *wg,
			    struct net_device *eth, struct dpaa_wgfp_tuple *t)
{
	struct wgfp_flow *fl;
	int i;

	obs_put(eth, t, eth->ifindex);
	wgfp_pst_rx_sync(pst);
	fl = pst->rxfl;
	if (!fl)
		return 20;
	for (i = 0; i < 600; i++) {
		jiffies += HZ;
		if (i == 5)
			obs_clear();	/* other peers took every slot */
		wgfp_pst_rx_sync(pst);
		if (pst->rxfl != fl || fl->del)
			return 21;
	}
	/* a VLAN stacked on the ingress makes the key ambiguous */
	vlan_stacked = true;
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl || !fl->del)
		return 22;
	vlan_stacked = false;
	/* and once gone, silence does not bring it back */
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl)
		return 23;

#define READMIT() do { obs_put(eth, t, eth->ifindex); wgfp_pst_rx_sync(pst); \
		       obs_clear(); wgfp_pst_rx_sync(pst); \
		       if (!pst->rxfl) return 24; } while (0)
	READMIT();
	wgfp_obs_epoch.counter++;	/* firewall change */
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl)
		return 25;
	/* A commit moves base_seq and gencursor first; until its sets are
	 * published a packet may still pass.  Neither the record nor such a
	 * packet, nor one within the grace period, survives the commit. */
	READMIT();
	init_net.nft.base_seq++;
	init_net.nft.gencursor ^= 1;
	wgfp_pst_rx_sync(pst);
	obs_put(eth, t, eth->ifindex);
	init_net.nft.commits++;
	grace_periods = 0;
	late_dev = eth;
	late_tuple = t;
	late_packet = late_obs;
	wgfp_pst_rx_sync(pst);
	late_packet = NULL;
	if (pst->rxfl || grace_periods != 1)
		return 28;
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl || grace_periods != 1)
		return 29;
	READMIT();
	wg->incoming_port++;
	wgfp_pst_rx_sync(pst);
	wg->incoming_port--;
	if (pst->rxfl)
		return 26;
	READMIT();
	pst->peer->endpoint.addr4.sin_addr.s_addr ^= htonl(1);	/* roamed */
	wgfp_pst_rx_sync(pst);
	pst->peer->endpoint.addr4.sin_addr.s_addr ^= htonl(1);
	if (pst->rxfl)
		return 27;

	/* Scoped per-device/peer revocation invalidates prior stack observations
	 * without touching wgfp_obs_epoch, and blocks re-admission while fenced. */
	rx_packet(wg, eth, t);
	wgfp_pst_rx_sync(pst);
	if (!pst->rxfl)
		return 32;
	wgfp_fenced_wg_ifindex = pst->wgdev->ifindex;
	pst->rx_min_obs_seq = atomic64_inc_return(&wgfp_obs_seq) + 1;
	pst->rx_seen_epoch = 0;
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl)
		return 33;
	/* even a fresh packet arriving while fenced must not re-admit */
	rx_packet(wg, eth, t);
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl)
		return 34;
	/* post-drain fence bump rejects packets observed before fence clear,
	 * and wgfp_dev_floors preserves the floor across wgfp_peer rebinds & pst reap */
	struct wg_peer *saved_peer = pst->peer;
	struct net_device *saved_wgdev = pst->wgdev;
	u64 bind_floor = atomic64_inc_return(&wgfp_obs_seq) + 1;
	wgfp_bind_raise_min_obs_locked(saved_wgdev, bind_floor);
	pst->rx_min_obs_seq = bind_floor;
	wgfp_fenced_wg_ifindex = 0;
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl)
		return 35;
	/* even if wgfp_peer unbound/rebound and zero-flow pst was reaped and
	 * recreated from wgfp_bind_min_obs_locked, pre-revoke RX observations
	 * cannot re-admit */
	memset(pst, 0, sizeof(*pst));
	pst->peer = saved_peer;
	pst->wgdev = saved_wgdev;
	pst->rx_min_obs_seq = wgfp_bind_min_obs_locked(saved_wgdev);
	wgfp_pst_rx_sync(pst);
	if (pst->rxfl)
		return 37;
	/* clearing the floor on NETDEV_UNREGISTER cleans up the device slot */
	wgfp_bind_clear_min_obs_locked(saved_wgdev->ifindex);
	if (wgfp_bind_min_obs_locked(saved_wgdev) != 0)
		return 38;
	/* fresh packet after fence clear re-admits cleanly */
	rx_packet(wg, eth, t);
	wgfp_pst_rx_sync(pst);
	if (!pst->rxfl)
		return 36;
	return 0;
}

static int test_ring_per_tuple(void)
{
	struct net_device wgdev = { .ifindex = 9 }, in = { .ifindex = 3 };
	struct net_device lo = { .ifindex = 1, .flags = IFF_LOOPBACK };
	struct wg_device wg = { .dev = &wgdev, .incoming_port = 51820 };
	struct dpaa_wgfp_tuple a = { .family = AF_INET, .proto = IPPROTO_UDP,
		.saddr = htonl(0x0a000001), .daddr = htonl(0x0a0000fe),
		.sport = htons(1000), .dport = htons(51820) }, b = a;
	unsigned int i, n = 0, found_a = 0;

	b.saddr = htonl(0x0a000002);
	obs_clear();
	rx_packet(&wg, &in, &a);
	for (i = 0; i < 100; i++)
		rx_packet(&wg, &in, &b);
	rx_packet(&wg, &lo, &a);
	for (i = 0; i < WGFP_OBS_PER_CPU; i++) {
		n += wgfp_obs.e[i].t.family != 0;
		found_a += !memcmp(&wgfp_obs.e[i].t, &a, sizeof(a));
		if (wgfp_obs.e[i].ifindex == lo.ifindex)
			return 31;
	}
	return n == 2 && found_a == 1 ? 0 : 30;
}

int main(void)
{
	int rc;
	struct net_device eth4 = { .ifindex = 4 };
	struct wg_device wg = { .dev = &eth4, .incoming_port = 51999 };
	struct wg_peer peer = { .device = &wg };
	struct wgfp_pst pst = { .peer = &peer, .wgdev = &eth4 };
	struct dpaa_wgfp_tuple t = { 0 };

	wgfp_rx = true;

	peer.endpoint.addr4.sin_family = AF_INET;
	peer.endpoint.addr4.sin_port = htons(40001);
	peer.endpoint.addr4.sin_addr.s_addr = htonl(0x0a630171);
	t.family = AF_INET;
	t.sport = htons(40001);
	t.saddr = htonl(0x0a630171);
	t.daddr = htonl(0x0a630271);
	t.dport = htons(51999);
	t.proto = IPPROTO_UDP;

	/* no observation: nothing admitted */
	wgfp_pst_rx_sync(&pst);
	if (pst.rxfl || wgfp_nflows || work_queued || notices) {
		fprintf(stderr, "unobserved tuple admitted\n");
		return 1;
	}

	/* 63f84dd2: a tuple not addressed to the device's listen port is not admitted */
	wg.incoming_port = 51998;
	obs_put(&eth4, &t, eth4.ifindex);
	wgfp_pst_rx_sync(&pst);
	if (pst.rxfl || wgfp_nflows || work_queued) {
		fprintf(stderr, "tuple to another UDP port admitted\n");
		return 10;
	}
	wg.incoming_port = 51999;

	/* exact tuple on eth4: admitted, carries that ingress port */
	obs_put(&eth4, &t, eth4.ifindex);
	wgfp_pst_rx_sync(&pst);
	if (!pst.rxfl || wgfp_nflows != 1 || !work_queued ||
	    pst.rxfl->ifindex != eth4.ifindex || !pst.rxfl->rx ||
	    pst.rxfl->state != WGFP_PENDING || !notices) {
		fprintf(stderr, "observed tuple not admitted with provenance\n");
		return 2;
	}

	/* same tuple observed on another port moves the record there */
	obs_put(&eth4, &t, 6);
	wgfp_pst_rx_sync(&pst);
	if (!pst.rxfl || pst.rxfl->ifindex != 6) {
		fprintf(stderr, "ingress change did not move the record\n");
		return 3;
	}

	/* endpoint moved: the stale observation no longer matches */
	peer.endpoint.addr4.sin_port = htons(40002);
	wgfp_pst_rx_sync(&pst);
	if (pst.rxfl) {
		fprintf(stderr, "endpoint change kept the record\n");
		return 4;
	}

	/* and the receive switch is still the outer gate */
	peer.endpoint.addr4.sin_port = htons(40001);
	t.sport = htons(40001);
	wgfp_rx = false;
	obs_put(&eth4, &t, eth4.ifindex);
	wgfp_pst_rx_sync(&pst);
	if (pst.rxfl) {
		fprintf(stderr, "disabled receive offload admitted a flow\n");
		return 5;
	}

	/* jumbo ingress MTU (> DPAA_WGFP_MAX_CONTIG_MTU) must stay in software
	 * because WGFP sinks drop multi-buffer scatter/gather RX FDs (J0). */
	wgfp_rx = true;
	fake_dev.mtu = 9000;
	obs_put(&eth4, &t, eth4.ifindex);
	wgfp_pst_rx_sync(&pst);
	if (pst.rxfl) {
		fprintf(stderr, "jumbo-MTU port admitted a WGFP RX record\n");
		return 6;
	}
	fake_dev.mtu = 1500;

	/* 63f84dd2: an admitted record is withdrawn when the outer UDP is NAT'd
	 * or the WireGuard device goes down */
	wgfp_pst_rx_sync(&pst);
	if (!pst.rxfl) {
		fprintf(stderr, "observed tuple not re-admitted\n");
		return 7;
	}
	outer_natted = true;
	wgfp_pst_rx_sync(&pst);
	if (pst.rxfl) {
		fprintf(stderr, "NAT'd outer UDP kept the record\n");
		return 8;
	}
	outer_natted = false;
	wgfp_pst_rx_sync(&pst);
	eth4.down = true;
	wgfp_pst_rx_sync(&pst);
	if (pst.rxfl) {
		fprintf(stderr, "downed WireGuard device kept the record\n");
		return 9;
	}
	eth4.down = false;
	rc = test_held_record(&pst, &wg, &eth4, &t);
	if (!rc)
		rc = test_ring_per_tuple();
	if (rc)
		fprintf(stderr, "held record / ring case %d failed\n", rc);
	return rc;
}
