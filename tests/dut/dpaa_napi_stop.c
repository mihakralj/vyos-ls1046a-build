// SPDX-License-Identifier: GPL-2.0
/* Run the driver's NAPI poll/enable/disable against a model of the core NAPI
 * state and the portal interrupt mask: shutting a port down must never leave
 * the QMan portal, which every port shares, masked.
 */
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>

#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define unlikely(x) (x)
#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)
#define rcu_dereference(x) (x)
#define xdp_do_flush() do { } while (0)
#define for_each_online_cpu(i) for ((i) = 0; (i) < 1; (i)++)
#define per_cpu_ptr(p, i) ((p) + (i))
#define XDP_REDIRECT 4
#define QM_PIRQ_DQRI 1

struct napi_struct { bool sched, disabled; };
struct qman_portal { bool masked; int backlog; };
struct net_device { void *priv; };
struct dpaa_priv;
struct dpaa_napi_portal {
	struct napi_struct napi;
	struct qman_portal *p;
	bool down;
	int xdp_act;
};
struct dpaa_percpu_priv { struct net_device *net_dev; struct dpaa_napi_portal np; };
struct dpaa_qmgmt_ops {
	void (*napi_tx_zc)(struct dpaa_priv *);
	void (*xsk_set_rx_need_wakeup)(struct dpaa_priv *, struct dpaa_napi_portal *);
	void (*xsk_set_tx_need_wakeup)(struct dpaa_priv *, struct dpaa_napi_portal *);
	void (*napi_refill)(struct dpaa_priv *);
};
struct dpaa_priv {
	struct dpaa_percpu_priv *percpu_priv;
	const struct dpaa_qmgmt_ops *qmgmt_ops;
};

static void *netdev_priv(struct net_device *d) { return d->priv; }

static int qman_p_poll_dqrr(struct qman_portal *p, int budget)
{
	int n = p->backlog < budget ? p->backlog : budget;

	assert(p->masked);
	p->backlog -= n;
	return n;
}

static void qman_p_irqsource_add(struct qman_portal *p, int bits)
{
	(void)bits;
	p->masked = false;
}

static void napi_complete_done(struct napi_struct *n, int work)
{
	(void)work;
	n->sched = false;
}

static bool napi_schedule_irqoff(struct napi_struct *n)
{
	if (n->disabled || n->sched)
		return false;
	return n->sched = true;
}

/* The core completes a NAPI that used its whole budget when a disable is
 * pending (__napi_poll), without calling the driver again.
 */
static void napi_disable(struct napi_struct *n)
{
	n->sched = false;
	n->disabled = true;
}

static void napi_enable(struct napi_struct *n) { n->disabled = false; }

static inline int smp_call_function_single(int cpu, void (*fn)(void *),
					   void *info, int wait)
{
	(void)cpu;
	assert(wait);
	fn(info);
	return 0;
}

#include "driver.h"

static struct qman_portal portal;
static struct net_device dev;
static struct dpaa_percpu_priv pcpu = { .net_dev = &dev };
static struct dpaa_priv priv = { .percpu_priv = &pcpu };

/* dpaa_eth_napi_schedule() from the portal interrupt */
static void portal_irq(void)
{
	assert(!portal.masked);
	portal.masked = true;
	pcpu.np.p = &portal;
	napi_schedule_irqoff(&pcpu.np.napi);
}

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "FAIL: %s\n", #c); return 1; } } while (0)

int main(void)
{
	dev.priv = &priv;

	/* Budget used up, then the port goes down before the core's check. The
	 * entries left belong to other ports, whose NAPIs take them after the
	 * unmask; the model does not raise that interrupt.
	 */
	dpaa_eth_napi_enable(&priv);
	portal.backlog = 100;
	portal_irq();
	CHECK(dpaa_eth_poll(&pcpu.np.napi, 64) == 64);
	dpaa_eth_napi_disable(&priv);
	CHECK(!portal.masked);
	CHECK(!pcpu.np.p);

	/* A late frame of the stopped port masks the portal until the next up.
	 * Known gap (plans/VPP-AFXDP-ZC-FULLSPEED.md, P3): this only checks that
	 * the next up recovers it.
	 */
	portal_irq();
	CHECK(!pcpu.np.napi.sched);
	dpaa_eth_napi_enable(&priv);
	CHECK(pcpu.np.napi.sched);
	CHECK(dpaa_eth_poll(&pcpu.np.napi, 64) == 36);
	CHECK(!portal.masked && !pcpu.np.p);

	/* Another port's NAPI owns the portal: leave its mask alone. */
	portal.masked = true;
	dpaa_eth_napi_disable(&priv);
	CHECK(portal.masked);
	dpaa_eth_napi_enable(&priv);
	CHECK(portal.masked && !pcpu.np.napi.sched);
	return 0;
}
