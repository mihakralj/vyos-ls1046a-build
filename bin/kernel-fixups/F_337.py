"""F-337: QMan EQCR full-ring stall instrumentation (diagnostic, read-only).

IPsec FMan-global wedge: under CAAM-JR ESP the CPU running the JR completions
finds its EQCR full (~7,600 silent drops per 15 s on eth4) although QMan drains
1.38 Mpps of plain enqueues over four portals with none, so QMan intermittently
stops draining that portal before it stops altogether. This measures those
stalls. update_eqcr_ci() is the one place every enqueue variant refreshes the
consumer index with no free entry; a refresh that finds no progress opens an
episode (the enqueue then fails), the first that finds progress closes it.
Per CPU: failed attempts (for qman_enqueue each is a silently dropped frame, eth
'tx packets' - 'tx confirm'; the -EBUSY variants' callers may retry), episodes,
duration histogram, max, and the last 32 episodes with a snapshot taken when
each opened: this portal's EQCR PI/CI (cache-inhibited), FMan QMI FMQM_GS, QMAN_IDLE_STAT
and how many other CPUs had an episode open. An episode still open at a wedge
shows when the final stall began; its last_ns (last failed attempt) tells a
live stall from one whose CPU simply stopped enqueuing. Read /sys/kernel/debug/qman_eqcr_stall.
Durations resolve to the next enqueue attempt. Reads only; no enqueue path
changes behaviour.

Idempotent; count-gated anchors.
"""

import sys

QMAN_C = "drivers/soc/fsl/qbman/qman.c"
MARK = "F-337"

INC_OLD = '#include "qman_priv.h"\n'
INC_NEW = (
    '#include "qman_priv.h"\n'
    "#include <linux/debugfs.h>\n"
    "#include <linux/of_address.h>\n"
    "#include <linux/seq_file.h>\n"
)

UPD_OLD = """static void update_eqcr_ci(struct qman_portal *p, u8 avail)
{
	if (avail)
		qm_eqcr_cce_prefetch(&p->p);
	else
		qm_eqcr_cce_update(&p->p);
}
"""

UPD_NEW = """/*
 * F-337: EQCR full-ring stall instrumentation (diagnostic, read-only). An
 * episode opens when a consumer-index refresh with no free entry finds no
 * progress (that enqueue fails) and closes at the first refresh that does.
 */
#define EQSTALL_LOG 32
struct eqstall_ev {
	u64 start_ns, last_ns, dur_ns;
	u32 attempts, pi, ci, fmqm_gs, qm_idle, others;
};
struct eqstall {
	struct eqstall_ev open;
	u64 drops, episodes, max_ns, hist[6];
	u32 head;
	struct eqstall_ev log[EQSTALL_LOG];
};
static DEFINE_PER_CPU(struct eqstall, eqstall);
static void __iomem *eqstall_qm, *eqstall_qmi;

static void eqstall_note(struct qman_portal *p, u8 diff)
{
	struct eqstall *s = this_cpu_ptr(&eqstall);
	struct eqstall_ev *e = &s->open;
	u64 now, d;
	int cpu;

	if (diff && !e->start_ns)
		return;
	now = ktime_get_mono_fast_ns();
	if (!diff) {
		s->drops++;
		if (!e->start_ns) {
			void __iomem *qm = READ_ONCE(eqstall_qm);
			void __iomem *qmi = READ_ONCE(eqstall_qmi);

			e->start_ns = now;
			e->attempts = 0;
			e->pi = qm_in(&p->p, QM_REG_EQCR_PI_CINH);
			e->ci = qm_in(&p->p, QM_REG_EQCR_CI_CINH);
			e->fmqm_gs = qmi ? ioread32be(qmi + 0x420) : 0;
			e->qm_idle = qm ? ioread32be(qm + 0xbf4) : 0;
			e->others = 0;
			for_each_online_cpu(cpu)
				if (cpu != smp_processor_id() &&
				    READ_ONCE(per_cpu(eqstall, cpu).open.start_ns))
					e->others++;
		}
		e->attempts++;
		e->last_ns = now;
		return;
	}
	d = now - e->start_ns;
	s->hist[d < 10000 ? 0 : d < 100000 ? 1 : d < 1000000 ? 2 :
		d < 10000000 ? 3 : d < 100000000 ? 4 : 5]++;
	s->episodes++;
	if (d > s->max_ns)
		s->max_ns = d;
	e->dur_ns = d;
	s->log[s->head++ % EQSTALL_LOG] = *e;
	WRITE_ONCE(e->start_ns, 0);
}

static void eqstall_ev_show(struct seq_file *m, int cpu, const char *tag,
			    const struct eqstall_ev *e)
{
	seq_printf(m, "cpu%d %s start_ns %llu last_ns %llu dur_ns %llu attempts %u pi %08x ci %08x fmqm_gs %08x qm_idle %08x others_open %u\\n",
		   cpu, tag, e->start_ns, e->last_ns, e->dur_ns, e->attempts, e->pi, e->ci,
		   e->fmqm_gs, e->qm_idle, e->others);
}

static int eqstall_show(struct seq_file *m, void *v)
{
	int cpu, i;

	seq_printf(m, "now_ns %llu hist <10us <100us <1ms <10ms <100ms >=100ms\\n",
		   ktime_get_mono_fast_ns());
	for_each_possible_cpu(cpu) {
		struct eqstall *s = per_cpu_ptr(&eqstall, cpu);

		seq_printf(m, "cpu%d drops %llu episodes %llu max_ns %llu hist %llu %llu %llu %llu %llu %llu\\n",
			   cpu, s->drops, s->episodes, s->max_ns, s->hist[0],
			   s->hist[1], s->hist[2], s->hist[3], s->hist[4],
			   s->hist[5]);
		if (READ_ONCE(s->open.start_ns))
			eqstall_ev_show(m, cpu, "OPEN", &s->open);
		for (i = 0; i < EQSTALL_LOG; i++)
			if (s->log[i].start_ns)
				eqstall_ev_show(m, cpu, "ev", &s->log[i]);
	}
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(eqstall);

static int __init eqstall_init(void)
{
	struct device_node *np;
	struct resource r;

	np = of_find_compatible_node(NULL, NULL, "fsl,qman");
	if (np) {
		WRITE_ONCE(eqstall_qm, of_iomap(np, 0));
		of_node_put(np);
	}
	np = of_find_compatible_node(NULL, NULL, "fsl,fman");
	if (np) {
		if (!of_address_to_resource(np, 0, &r))	/* QMI at FMan + 0x80000 */
			WRITE_ONCE(eqstall_qmi, ioremap(r.start + 0x80000, 0x1000));
		of_node_put(np);
	}
	debugfs_create_file("qman_eqcr_stall", 0444, NULL, NULL, &eqstall_fops);
	return 0;
}
late_initcall(eqstall_init);

static void update_eqcr_ci(struct qman_portal *p, u8 avail)
{
	if (avail)
		qm_eqcr_cce_prefetch(&p->p);
	else
		eqstall_note(p, qm_eqcr_cce_update(&p->p));
}
"""

EDITS = [(INC_OLD, INC_NEW), (UPD_OLD, UPD_NEW)]


def main():
    try:
        with open(QMAN_C) as f:
            src = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {QMAN_C} not found")
        return 1

    if all(src.count(new) == 1 for _, new in EDITS):
        print(f"### {MARK}: already applied")
        return 0
    for old, _ in EDITS:
        if src.count(old) != 1:
            print(f"### {MARK}: FATAL: anchor count {src.count(old)} != 1 in {QMAN_C}")
            return 1
    for old, new in EDITS:
        src = src.replace(old, new, 1)
    with open(QMAN_C, "w") as f:
        f.write(src)
    print(f"### {MARK}: EQCR full-ring stall instrumentation, /sys/kernel/debug/qman_eqcr_stall")
    return 0


if __name__ == "__main__":
    sys.exit(main())
