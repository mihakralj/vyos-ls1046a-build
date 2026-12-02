/* Host ASan/UBSan behavioral test for af_xdp_pool afx_txconf_destroy() safety. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;

#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define unlikely(x) (x)
#define container_of(ptr, type, member) \
	((type *)((char *)(ptr) - __builtin_offsetof(type, member)))
#define dev_warn(d, ...) ((void)(d))
#define dev_err(d, ...) ((void)(d))
#define msecs_to_jiffies(ms) (ms)
#define THIS_MODULE ((void *)0)
static bool try_module_get(void *m) { (void)m; return true; }

enum qman_fq_state {
	qman_fq_state_oos = 0,
	qman_fq_state_parked = 1,
	qman_fq_state_sched = 2,
	qman_fq_state_retired = 3,
};

#define QM_MR_VERB_TYPE_MASK 0x27
#define QM_MR_VERB_FQRNI     0x21
#define QM_MR_VERB_FQRN      0x22
#define QM_MR_VERB_FQRL      0x23

struct qman_portal { int dummy; };
union qm_mr_entry { u8 verb; };
struct qman_fq;
struct qman_fq_cb {
	void (*fqs)(struct qman_portal *, struct qman_fq *, const union qm_mr_entry *);
};
struct qman_fq {
	struct qman_fq_cb cb;
	u32 fqid;
	enum qman_fq_state state;
};

struct completion { bool done; };
static void init_completion(struct completion *x) { x->done = false; }
static void complete_all(struct completion *x) { x->done = true; }

struct device { int dummy; };
struct net_device { struct { struct device *parent; } dev; };
struct dpaa_priv { struct net_device *net_dev; };

struct afx_txconf {
	struct qman_fq fq;
	struct dpaa_priv *priv;
	u16 qid;
	int cpu;
	struct completion retired;
	bool dying;
};

static int mock_retire_rc;
static int mock_oos_rc;
static bool mock_deliver_fqrn;
static int oos_calls, destroy_calls, put_cpu_calls, sync_rcu_calls;
static int wait_step, sync_step, oos_step, destroy_step, step_seq;

static unsigned long wait_for_completion_timeout(struct completion *x, unsigned long timeout)
{
	(void)timeout;
	wait_step = ++step_seq;
	if (mock_deliver_fqrn) {
		struct afx_txconf *c = container_of(x, struct afx_txconf, retired);
		union qm_mr_entry msg = { .verb = QM_MR_VERB_FQRN };

		c->fq.state = qman_fq_state_retired;
		if (c->fq.cb.fqs)
			c->fq.cb.fqs(NULL, &c->fq, &msg);
	}
	return x->done ? 1 : 0;
}

static void synchronize_rcu(void)
{
	sync_rcu_calls++;
	sync_step = ++step_seq;
}

static int qman_retire_fq(struct qman_fq *fq, u32 *flags)
{
	(void)flags;
	if (mock_retire_rc == 0) {
		union qm_mr_entry msg = { .verb = QM_MR_VERB_FQRNI };
		fq->state = qman_fq_state_retired;
		if (fq->cb.fqs)
			fq->cb.fqs(NULL, fq, &msg);
	}
	return mock_retire_rc;
}

static int qman_oos_fq(struct qman_fq *fq)
{
	oos_calls++;
	oos_step = ++step_seq;
	if (mock_oos_rc == 0)
		fq->state = qman_fq_state_oos;
	return mock_oos_rc;
}

static void qman_destroy_fq(struct qman_fq *fq)
{
	(void)fq;
	destroy_calls++;
	destroy_step = ++step_seq;
}

static void afx_put_cpu(int cpu)
{
	(void)cpu;
	put_cpu_calls++;
}

#include "afx_txconf_body.h"

static void reset_case(struct afx_txconf *c, struct dpaa_priv *priv)
{
	memset(c, 0, sizeof(*c));
	c->fq.fqid = 0x420;
	c->fq.state = qman_fq_state_sched;
	c->fq.cb.fqs = afx_txconf_fqs;
	c->priv = priv;
	c->cpu = 2;
	init_completion(&c->retired);
	mock_retire_rc = 0;
	mock_oos_rc = 0;
	mock_deliver_fqrn = false;
	oos_calls = destroy_calls = put_cpu_calls = sync_rcu_calls = 0;
	wait_step = sync_step = oos_step = destroy_step = step_seq = 0;
}

int main(void)
{
	struct device dev = {};
	struct net_device ndev = { .dev = { .parent = &dev } };
	struct dpaa_priv priv = { .net_dev = &ndev };
	struct afx_txconf c;

	/* 1. Synchronous retire (rc=0) succeeds -> OOS -> destroy -> put_cpu -> true */
	reset_case(&c, &priv);
	assert(afx_txconf_destroy(&priv, &c) == true);
	assert(c.dying && oos_calls == 1 && destroy_calls == 1 && put_cpu_calls == 1);
	assert(sync_rcu_calls >= 1 && sync_step < oos_step && oos_step < destroy_step);

	/* 2. Pending retire (rc=1) + FQRN completion -> wait < sync_rcu < OOS < destroy -> true */
	reset_case(&c, &priv);
	mock_retire_rc = 1;
	mock_deliver_fqrn = true;
	assert(afx_txconf_destroy(&priv, &c) == true);
	assert(wait_step && wait_step < sync_step && sync_step < oos_step && oos_step < destroy_step);
	assert(oos_calls == 1 && destroy_calls == 1 && put_cpu_calls == 1);

	/* 3. Retire fails (< 0) -> MUST quarantine (no OOS, no destroy, no put_cpu, returns false) */
	reset_case(&c, &priv);
	mock_retire_rc = -ETIMEDOUT;
	assert(afx_txconf_destroy(&priv, &c) == false);
	assert(c.dying && oos_calls == 0 && destroy_calls == 0 && put_cpu_calls == 0);

	/* 4. Pending retire times out -> MUST quarantine (no OOS, no destroy, no put_cpu, returns false) */
	reset_case(&c, &priv);
	mock_retire_rc = 1;
	mock_deliver_fqrn = false;
	assert(afx_txconf_destroy(&priv, &c) == false);
	assert(c.dying && oos_calls == 0 && destroy_calls == 0 && put_cpu_calls == 0);

	/* 5. OOS fails (< 0) -> MUST quarantine (no destroy, no put_cpu, returns false) */
	reset_case(&c, &priv);
	mock_retire_rc = 0;
	mock_oos_rc = -EIO;
	assert(afx_txconf_destroy(&priv, &c) == false);
	assert(oos_calls == 1 && destroy_calls == 0 && put_cpu_calls == 0);

	puts("afx_txconf_destroy: ALL PASS");
	return 0;
}
