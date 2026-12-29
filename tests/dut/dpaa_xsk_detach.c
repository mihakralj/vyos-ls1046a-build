// SPDX-License-Identifier: GPL-2.0
/*
 * Host harness for af_xdp_pool_xsk_pool_detach(), extracted from the driver
 * into detach.h. The XSK core (F-275) keeps the pool and calls again after
 * -EAGAIN, so a detach that cannot finish must leave everything published and
 * the module pinned, and the retry must complete it.
 */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define AFX_SETTLE_TRIES 200
#define DPAA1_XSK_MAX_QBANDS 4
#define DPAA_MAX_XSK DPAA1_XSK_MAX_QBANDS
#define DMA_ATTR_SKIP_CPU_SYNC 0
#define THIS_MODULE 0
#define __rcu
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define smp_load_acquire(p) (*(p))
#define smp_store_release(p, v) (*(p) = (v))
#define rcu_assign_pointer(p, v) ((p) = (v))
#define ASSERT_RTNL() ((void)0)
#define dev_warn_ratelimited(d, ...) ((void)(d))
#define spin_lock_bh(l) ((void)(l))
#define spin_unlock_bh(l) ((void)(l))
#define atomic_read(a) ((a)->v)

typedef struct { int v; } atomic_t;
struct device { int unused; };
struct net_device { struct { struct device *parent; } dev; bool running; };
struct qman_fq { u32 fqid; };
struct bman_pool { bool freed; };
struct xdp_rxq_info { bool reg; };
struct xdp_umem { atomic_t users; };
struct xsk_buff_pool { struct xdp_umem *umem; };
struct afx_txconf { struct qman_fq fq; bool dying; };
struct afx_map { void *slot; u32 live; };
struct af_xdp_port {
	struct xsk_buff_pool *pool;
	struct bman_pool *bpool;
	struct afx_map map;
	struct afx_txconf txc;
	int lock;
	u16 qid;
	u8 bpid;
	bool quiesced, allmulti, rx_on;
};
struct dpaa_bp { u16 bpid, size; };
struct qmap { void *napi; };
struct dpaa_priv {
	struct net_device *net_dev;
	struct dpaa_bp *dpaa_bp;
	struct af_xdp_port *xsk_port;
	struct xsk_buff_pool *xsk_pool[DPAA_MAX_XSK];
	struct bman_pool *xsk_bpool[DPAA_MAX_XSK];
	struct xdp_rxq_info xsk_zc_rxq[DPAA_MAX_XSK];
	atomic_t xsk_tx_inflight[DPAA_MAX_XSK];
	struct qmap qmap[DPAA_MAX_XSK];
	u8 xsk_bpid[DPAA_MAX_XSK];
	u32 xsk_max_frm;
	u16 xsk_max_qbands;
	u64 xsk_pool_detach_timeout, xsk_pool_detach_ok;
};
struct fman_port { bool enabled; u8 bpid; };

static struct fman_port rx_port;
static struct dpaa_priv *the_priv;
static bool txc_stuck;
static int module_refs, disable_rc, bpool_rc, drain_rc, port_frees, map_frees;
static int late_live, late_tx;	/* settle after this many passes */

static struct fman_port *afx_rx_port(struct dpaa_priv *p) { (void)p; return &rx_port; }
static bool fman_port_rx_enabled(struct fman_port *p) { return p->enabled; }
static int fman_port_disable(struct fman_port *p)
{ p->enabled = false; return disable_rc; }	/* EN clears before the drain */
static int fman_port_enable(struct fman_port *p) { p->enabled = true; return 0; }
static int fman_port_set_rx_bpool(struct fman_port *p, u8 from, u8 to, u16 size)
{
	(void)from; (void)size;
	assert(!p->enabled);
	if (!bpool_rc)
		p->bpid = to;
	return bpool_rc;
}
static bool netif_running(struct net_device *d) { return d->running; }
static void msleep(int ms)
{
	(void)ms;
	if (late_live && !--late_live)
		the_priv->xsk_port->map.live = 0;
	if (late_tx && !--late_tx)
		the_priv->xsk_tx_inflight[0].v = 0;
}
static void synchronize_net(void) { }
static void afx_drain_release(void *ctx, u64 addr) { (void)ctx; (void)addr; }
static int af_xdp_pool_drain_bman(struct bman_pool *b, void (*rel)(void *, u64), void *ctx)
{ (void)rel; (void)ctx; assert(!b->freed); return drain_rc; }
static void dev_set_allmulti(struct net_device *d, int n) { (void)d; (void)n; }
static bool afx_txconf_destroy(struct dpaa_priv *p, struct afx_txconf *c)
{ assert(!p->xsk_tx_inflight[0].v); c->dying = true; return !txc_stuck; }
static bool xdp_rxq_info_is_reg(struct xdp_rxq_info *i) { return i->reg; }
static void xdp_rxq_info_unreg(struct xdp_rxq_info *i) { i->reg = false; }
static void xsk_pool_dma_unmap(struct xsk_buff_pool *p, int a) { assert(p); (void)a; }
static void bman_free_pool(struct bman_pool *b) { b->freed = true; }
static void kvfree(void *p) { (void)p; map_frees++; }
static void kfree(void *p) { (void)p; port_frees++; }
static void module_put(int m) { (void)m; module_refs--; }

#include "detach.h"

static struct device parent;
static struct net_device ndev;
static struct dpaa_bp kbp = { .bpid = 7, .size = 4096 };
static struct dpaa_priv priv;
static struct af_xdp_port port;
static struct bman_pool bpool;
static struct xdp_umem umem;
static struct xsk_buff_pool pool;

static void setup(void)
{
	memset(&priv, 0, sizeof(priv));
	memset(&port, 0, sizeof(port));
	bpool.freed = false;
	umem.users.v = 1;
	pool.umem = &umem;
	ndev.dev.parent = &parent;
	ndev.running = true;
	port.pool = &pool;
	port.bpool = &bpool;
	port.bpid = 40;
	port.map.slot = &port;
	port.txc.fq.fqid = 0x1234;
	priv.net_dev = &ndev;
	priv.dpaa_bp = &kbp;
	priv.xsk_port = &port;
	priv.xsk_pool[0] = &pool;
	priv.xsk_bpool[0] = &bpool;
	priv.xsk_zc_rxq[0].reg = true;
	priv.xsk_max_qbands = DPAA_MAX_XSK;
	the_priv = &priv;
	rx_port = (struct fman_port){ .enabled = true, .bpid = 40 };
	txc_stuck = false;
	disable_rc = bpool_rc = drain_rc = 0;
	port_frees = map_frees = late_live = late_tx = 0;
	module_refs = 1;	/* taken by attach */
}

static void detach_done(void)
{
	assert(af_xdp_pool_xsk_pool_detach(&priv, 0) == 0);
	assert(!priv.xsk_port && !priv.xsk_pool[0] && !priv.xsk_bpool[0]);
	assert(bpool.freed && map_frees == 1);
}

static void detach_deferred(void)
{
	assert(af_xdp_pool_xsk_pool_detach(&priv, 0) == -EAGAIN);
	assert(priv.xsk_port == &port && priv.xsk_pool[0] == &pool);
	assert(!bpool.freed && !map_frees && !port_frees && module_refs == 1);
}

int main(void)
{
	/* Clean detach releases everything and restarts reception. */
	setup();
	detach_done();
	assert(port_frees == 1 && !module_refs);
	assert(rx_port.enabled && rx_port.bpid == kbp.bpid);

	/* Buffers and Tx that settle late are waited for. */
	setup();
	port.map.live = 3;
	priv.xsk_tx_inflight[0].v = 2;
	late_live = 50;
	late_tx = 120;
	detach_done();

	/* The port was stopped, or the interface is down: leave it stopped. */
	setup();
	rx_port.enabled = false;
	detach_done();
	assert(!rx_port.enabled);
	setup();
	ndev.running = false;
	detach_done();
	assert(!rx_port.enabled);

	/* Every deferral keeps the pool; the retry finishes and receives again,
	 * although it finds the port already stopped by the first attempt. */
	setup();
	disable_rc = -EBUSY;
	detach_deferred();
	assert(!rx_port.enabled);
	disable_rc = 0;
	detach_done();
	assert(rx_port.enabled);
	setup();
	bpool_rc = -EIO;
	detach_deferred();
	bpool_rc = 0;
	detach_done();
	assert(rx_port.enabled);
	setup();
	drain_rc = -EAGAIN;
	detach_deferred();
	drain_rc = 0;
	detach_done();
	assert(rx_port.enabled);
	setup();
	port.map.live = 1;
	detach_deferred();
	port.map.live = 0;
	detach_done();
	setup();
	priv.xsk_tx_inflight[0].v = 1;
	detach_deferred();
	priv.xsk_tx_inflight[0].v = 0;
	detach_done();
	assert(rx_port.enabled && !module_refs);

	/* An FQ that cannot be retired keeps its struct and its code. */
	setup();
	txc_stuck = true;
	detach_done();
	assert(!port_frees && module_refs == 1);

	puts("dpaa_xsk_detach: OK");
	return 0;
}
