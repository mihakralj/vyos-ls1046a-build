// SPDX-License-Identifier: GPL-2.0
/* Run the driver's NAPI setup and poll against a model of the core NAPI state
 * and the portal interrupt mask. Every port shares the QMan portal, so a
 * frame that arrives for a stopped port must still be polled and the portal
 * unmasked.
 */
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>

#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define rcu_read_lock() do { } while (0)
#define rcu_read_unlock() do { } while (0)
#define rcu_dereference(x) (x)
#define for_each_online_cpu(i) for ((i) = 0; (i) < 1; (i)++)
#define for_each_possible_cpu(i) for_each_online_cpu(i)
#define per_cpu_ptr(p, i) ((p) + (i))
#define QM_PIRQ_DQRI 1

struct napi_struct { bool sched, disabled; };
struct qman_portal { bool masked; int backlog; };
struct net_device { void *priv; };
struct dpaa_priv;
struct dpaa_napi_portal {
	struct napi_struct napi;
	struct qman_portal *p;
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
static inline void napi_disable(struct napi_struct *n)
{
	n->sched = false;
	n->disabled = true;
}

static inline void napi_enable(struct napi_struct *n) { n->disabled = false; }

static int dpaa_eth_poll(struct napi_struct *napi, int budget);
static void netif_napi_add(struct net_device *d, struct napi_struct *n,
			   int (*poll)(struct napi_struct *, int))
{
	(void)d; (void)poll;
	n->disabled = true;
}

static inline int smp_call_function_single(int cpu, void (*fn)(void *),
					   void *info, int wait)
{
	(void)cpu; (void)wait;
	fn(info);
	return 0;
}

#include "driver.h"

static struct qman_portal portal;
static struct net_device dev;
static struct dpaa_percpu_priv pcpu = { .net_dev = &dev };
static struct dpaa_priv priv = { .percpu_priv = &pcpu };

static void port_open(void)
{
#ifdef OPEN_ENABLES_NAPI
	dpaa_eth_napi_enable(&priv);
#endif
}

static void port_stop(void)
{
#ifdef OPEN_ENABLES_NAPI
	dpaa_eth_napi_disable(&priv);
#endif
}

/* The portal interrupt with an entry of this port at the head, then softirqs. */
static void portal_run(void)
{
	while (portal.backlog && !portal.masked) {
		portal.masked = true;
		pcpu.np.p = &portal;
		napi_schedule_irqoff(&pcpu.np.napi);
		while (pcpu.np.napi.sched)
			dpaa_eth_poll(&pcpu.np.napi, 64);
	}
}

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "FAIL: %s\n", #c); return 1; } } while (0)

int main(void)
{
	dev.priv = &priv;
	assert(!dpaa_napi_add(&dev));

	port_open();
	portal.backlog = 100;
	portal_run();
	CHECK(!portal.masked && !portal.backlog);

	/* Stopped with a full-budget poll behind it and entries left. */
	portal.backlog = 100;
	portal.masked = true;
	pcpu.np.p = &portal;
	napi_schedule_irqoff(&pcpu.np.napi);
	dpaa_eth_poll(&pcpu.np.napi, 64);
	port_stop();
	while (pcpu.np.napi.sched)
		dpaa_eth_poll(&pcpu.np.napi, 64);
	portal_run();
	CHECK(!portal.masked && !portal.backlog && !pcpu.np.p);

	/* A late frame of the stopped port. */
	portal.backlog = 1;
	portal_run();
	CHECK(!portal.masked && !portal.backlog);
	return 0;
}
