// SPDX-License-Identifier: GPL-2.0
/*
 * FDO multicast (W3-5 / G6) control-plane core: admission, listener
 * bounding, MFC lowering and replication-chain building over a bounded,
 * caller-locked group table. No hardware access and no allocation, so the
 * same file is built into fdo.ko and into the host ASan/UBSan harness
 * (tests/dut/fdo_mc_core.c). See include/fdo_mc.h and
 * specs/w3-5-multicast-replicate-spec.md.
 */
#ifdef __KERNEL__
#include <linux/export.h>
#include <linux/string.h>
#else
#include <stddef.h>
#include <string.h>
#endif

#include "fdo_mc.h"

#ifdef FDO_KUNIT_EXPORTS
#define FDO_MC_EXPORT(sym)	EXPORT_SYMBOL_GPL(sym)
#else
#define FDO_MC_EXPORT(sym)
#endif

static const char *const fdo_mc_reason_names[FDO_MC_R_NR] = {
	[FDO_MC_R_OK]		= "ok",
	[FDO_MC_R_NOT_MCAST]	= "not_multicast",
	[FDO_MC_R_LINK_LOCAL]	= "link_local",
	[FDO_MC_R_MRT_TABLE]	= "mroute_table",
	[FDO_MC_R_IIF]		= "iif",
	[FDO_MC_R_OIF]		= "oif",
	[FDO_MC_R_LISTENERS]	= "listeners",
	[FDO_MC_R_TABLE_FULL]	= "table_full",
	[FDO_MC_R_HOST]		= "host",
	[FDO_MC_R_MTU]		= "mtu",
	[FDO_MC_R_TTL]		= "ttl_threshold",
	[FDO_MC_R_DUP]		= "dup_egress",
	[FDO_MC_R_XFRM]		= "xfrm_policy",
};

const char *fdo_mc_reason_name(enum fdo_mc_reason r)
{
	return (unsigned int)r < FDO_MC_R_NR ? fdo_mc_reason_names[r] : "?";
}
FDO_MC_EXPORT(fdo_mc_reason_name);

/*
 * Routed groups: 224.0.0.0/24 and IPv6 scopes 0-2 stay with the kernel
 * (vendor refuses link-local groups). Bridged groups only carry the MAC, so
 * the scope is unknown: the 01:00:5e:00:00:xx block and every 33:33:00:00:00:xx
 * and 33:33:ff:xx:xx:xx (solicited-node) MAC are refused as link-local.
 */
enum fdo_mc_reason fdo_mc_key_admit(const struct fdo_mc_key *k)
{
	const u8 *g = k->grp;

	switch (k->kind) {
	case FDO_MC_IP4:
		if ((g[0] & 0xf0) != 0xe0)
			return FDO_MC_R_NOT_MCAST;
		if (g[0] == 224 && g[1] == 0 && g[2] == 0)
			return FDO_MC_R_LINK_LOCAL;
		return FDO_MC_R_OK;
	case FDO_MC_IP6:
		if (g[0] != 0xff)
			return FDO_MC_R_NOT_MCAST;
		if ((g[1] & 0x0f) <= 2)
			return FDO_MC_R_LINK_LOCAL;
		return FDO_MC_R_OK;
	case FDO_MC_L2:
		if (g[0] == 0x01 && g[1] == 0x00 && g[2] == 0x5e) {
			if (g[3] & 0x80)
				return FDO_MC_R_NOT_MCAST;
			if (g[3] == 0 && g[4] == 0)
				return FDO_MC_R_LINK_LOCAL;
			return FDO_MC_R_OK;
		}
		if (g[0] == 0x33 && g[1] == 0x33) {
			if (g[2] == 0xff || (g[2] == 0 && g[3] == 0 && g[4] == 0))
				return FDO_MC_R_LINK_LOCAL;
			return FDO_MC_R_OK;
		}
		return FDO_MC_R_NOT_MCAST;
	}
	return FDO_MC_R_NOT_MCAST;
}
FDO_MC_EXPORT(fdo_mc_key_admit);

/* Egress destination MAC (RFC 1112 section 6.4, RFC 2464 section 7). */
bool fdo_mc_dmac(const struct fdo_mc_key *k, u8 mac[6])
{
	const u8 *g = k->grp;

	switch (k->kind) {
	case FDO_MC_IP4:
		mac[0] = 0x01;
		mac[1] = 0x00;
		mac[2] = 0x5e;
		mac[3] = g[1] & 0x7f;
		mac[4] = g[2];
		mac[5] = g[3];
		return true;
	case FDO_MC_IP6:
		mac[0] = 0x33;
		mac[1] = 0x33;
		memcpy(mac + 2, g + 12, 4);
		return true;
	case FDO_MC_L2:
		memcpy(mac, g, 6);
		return true;
	}
	return false;
}
FDO_MC_EXPORT(fdo_mc_dmac);

/*
 * The chain a group publishes: one node per active listener in (oif, vid)
 * order, the last node flagged as terminator. Empty (0) means the group is
 * not installed and stays in software: no active port listener, ingress
 * down, a local (host) member, members beyond what is stored, or an active
 * listener whose MTU is below the ingress MTU (the FE does not fragment).
 */
int fdo_mc_chain_build(const struct fdo_mc_group *g, struct fdo_mc_node *out)
{
	u8 mac[6];
	int c = 0;
	unsigned int i;

	if (!g->in_use || g->iif_down || g->n_over || g->host ||
	    g->blocked || !fdo_mc_dmac(&g->key, mac))
		return 0;
	for (i = 0; i < g->n && i < FDO_MC_MAX_LISTENERS; i++) {
		if (g->l[i].flags & FDO_MC_LF_DOWN)
			continue;
		if (g->iif_mtu && g->l[i].mtu && g->l[i].mtu < g->iif_mtu)
			return 0;
		memset(&out[c], 0, sizeof(out[c]));
		out[c].oif = g->l[i].oif;
		out[c].vid = g->l[i].vid;
		out[c].ttl_min = g->l[i].ttl_min;
		memcpy(out[c].dmac, mac, 6);
		c++;
	}
	if (!c)
		return 0;
	out[c - 1].last = 1;
	return c;
}
FDO_MC_EXPORT(fdo_mc_chain_build);

/*
 * MFC -> listener set. @maxvif is exclusive, as in ip_mr_forward(); a vif
 * forwards when its threshold is below 255. Every egress vif must be an FDO
 * port, at most FDO_MC_MAX_LISTENERS may forward, and every threshold must
 * be 1 (the FE replicates without a per-member TTL compare), else the
 * whole group stays in software. *iif is set as soon as the parent vif is known, so a
 * refused replace can still retire the old group.
 */
enum fdo_mc_reason fdo_mc_mfc_lower(const s32 *vif_ifindex, const u8 *vif_ok,
				    unsigned int parent, const u8 *ttls,
				    int minvif, int maxvif,
				    struct fdo_mc_listener *out,
				    unsigned int *n, s32 *iif)
{
	int v;

	*n = 0;
	*iif = 0;
	if (parent >= FDO_MC_MAX_VIFS || !vif_ifindex[parent])
		return FDO_MC_R_IIF;
	*iif = vif_ifindex[parent];
	if (!vif_ok[parent])
		return FDO_MC_R_IIF;
	if (minvif < 0)
		minvif = 0;
	if (maxvif > FDO_MC_MAX_VIFS)
		maxvif = FDO_MC_MAX_VIFS;
	for (v = minvif; v < maxvif; v++) {
		if ((unsigned int)v == parent || ttls[v] == 255)
			continue;
		if (!vif_ifindex[v] || !vif_ok[v])
			return FDO_MC_R_OIF;
		if (*n == FDO_MC_MAX_LISTENERS)
			return FDO_MC_R_LISTENERS;
		if (ttls[v] != 1)
			return FDO_MC_R_TTL;
		memset(&out[*n], 0, sizeof(out[*n]));
		out[*n].oif = vif_ifindex[v];
		out[*n].ttl_min = ttls[v];
		(*n)++;
	}
	return FDO_MC_R_OK;
}
FDO_MC_EXPORT(fdo_mc_mfc_lower);

static bool fdo_mc_is_sg(const struct fdo_mc_key *k)
{
	return (k->kind == FDO_MC_IP4 || k->kind == FDO_MC_IP6) && !k->any_src;
}

/*
 * The kernel finds a routed (S,G) entry by (S,G) alone and compares the
 * ingress afterwards, so its iif is an attribute here, not part of the key.
 */
static bool fdo_mc_key_eq(const struct fdo_mc_key *a, const struct fdo_mc_key *b)
{
	return a->kind == b->kind && a->any_src == b->any_src &&
	       a->vid == b->vid && (a->iif == b->iif || fdo_mc_is_sg(a)) &&
	       !memcmp(a->src, b->src, sizeof(a->src)) &&
	       !memcmp(a->grp, b->grp, sizeof(a->grp));
}

int fdo_mc_find(const struct fdo_mc_table *t, const struct fdo_mc_key *k)
{
	int i;

	for (i = 0; i < FDO_MC_MAX_GROUPS; i++)
		if (t->g[i].in_use && fdo_mc_key_eq(&t->g[i].key, k))
			return i;
	return -1;
}
FDO_MC_EXPORT(fdo_mc_find);

static int fdo_mc_alloc(struct fdo_mc_table *t, const struct fdo_mc_key *k)
{
	int i;

	if (t->n_groups >= FDO_MC_MAX_GROUPS)
		return -1;
	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		struct fdo_mc_group *g = &t->g[i];

		if (g->in_use)
			continue;
		memset(g, 0, sizeof(*g));
		g->key = *k;
		g->in_use = 1;
		t->n_groups++;
		return i;
	}
	return -1;
}

static void fdo_mc_free(struct fdo_mc_table *t, int idx)
{
	memset(&t->g[idx], 0, sizeof(t->g[idx]));
	t->n_groups--;
}

/* Published chain of slot @idx before a mutation, for fdo_mc_snap_end(). */
struct fdo_mc_snap {
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	int n;
	int idx;
	s32 iif;
};

static void fdo_mc_snap_begin(const struct fdo_mc_table *t, int idx,
			      struct fdo_mc_snap *s)
{
	memset(s->c, 0, sizeof(s->c));
	s->idx = idx;
	s->iif = idx >= 0 ? t->g[idx].key.iif : 0;
	s->n = idx >= 0 ? fdo_mc_chain_build(&t->g[idx], s->c) : 0;
}

static bool fdo_mc_snap_end(struct fdo_mc_table *t, const struct fdo_mc_snap *s,
			    struct fdo_mc_delta *d)
{
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	bool changed;
	int n;

	memset(c, 0, sizeof(c));
	n = s->idx >= 0 ? fdo_mc_chain_build(&t->g[s->idx], c) : 0;
	changed = n != s->n || memcmp(c, s->c, sizeof(c[0]) * n) ||
		  (n && t->g[s->idx].key.iif != s->iif);
	if (changed && s->idx >= 0 && t->g[s->idx].in_use)
		t->g[s->idx].gen++;
	if (changed && s->n)
		t->syncs++;
	if (d) {
		d->idx = s->idx;
		d->changed = changed;
		d->sync = changed && s->n;
		d->n_before = s->n;
		d->n_after = n;
	}
	return changed;
}

static void fdo_mc_delta_none(struct fdo_mc_delta *d)
{
	if (!d)
		return;
	memset(d, 0, sizeof(*d));
	d->idx = -1;
}

static int fdo_mc_lcmp(const struct fdo_mc_listener *a, s32 oif, u16 vid)
{
	if (a->oif != oif)
		return a->oif < oif ? -1 : 1;
	if (a->vid != vid)
		return a->vid < vid ? -1 : 1;
	return 0;
}

/*
 * Insert @l into the sorted set @set of *@n entries. Returns 0 when inserted,
 * 1 when already present, -1 when the set is full.
 */
static int fdo_mc_linsert(struct fdo_mc_listener *set, u8 *n,
			  const struct fdo_mc_listener *l)
{
	unsigned int i, pos = *n;

	for (i = 0; i < *n; i++) {
		int c = fdo_mc_lcmp(&set[i], l->oif, l->vid);

		if (!c)
			return 1;
		if (c > 0) {
			pos = i;
			break;
		}
	}
	if (*n >= FDO_MC_MAX_LISTENERS)
		return -1;
	for (i = *n; i > pos; i--)
		set[i] = set[i - 1];
	set[pos] = *l;
	(*n)++;
	return 0;
}

static bool fdo_mc_lremove(struct fdo_mc_group *g, s32 oif, u16 vid)
{
	unsigned int i;

	for (i = 0; i < g->n; i++) {
		if (fdo_mc_lcmp(&g->l[i], oif, vid))
			continue;
		for (; i + 1 < g->n; i++)
			g->l[i] = g->l[i + 1];
		g->n--;
		memset(&g->l[g->n], 0, sizeof(g->l[g->n]));
		return true;
	}
	return false;
}

static bool fdo_mc_group_empty(const struct fdo_mc_group *g)
{
	return !g->n && !g->n_over && !g->host;
}

void fdo_mc_del(struct fdo_mc_table *t, const struct fdo_mc_key *k,
		struct fdo_mc_delta *d)
{
	struct fdo_mc_snap s;
	int idx = fdo_mc_find(t, k);

	if (idx < 0) {
		fdo_mc_delta_none(d);
		return;
	}
	fdo_mc_snap_begin(t, idx, &s);
	fdo_mc_free(t, idx);
	fdo_mc_snap_end(t, &s, d);
}
FDO_MC_EXPORT(fdo_mc_del);

/* (*,G) on every ingress: an in-place RPF change does not name the old one. */
void fdo_mc_del_star(struct fdo_mc_table *t, const struct fdo_mc_key *k)
{
	struct fdo_mc_snap s;
	int i;

	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		const struct fdo_mc_key *o = &t->g[i].key;

		if (!t->g[i].in_use || !o->any_src || o->kind != k->kind ||
		    memcmp(o->grp, k->grp, sizeof(o->grp)))
			continue;
		fdo_mc_snap_begin(t, i, &s);
		fdo_mc_free(t, i);
		fdo_mc_snap_end(t, &s, NULL);
	}
}
FDO_MC_EXPORT(fdo_mc_del_star);

static void fdo_mc_group_block(struct fdo_mc_group *g, s32 iif)
{
	memset(g->l, 0, sizeof(g->l));
	g->n = 0;
	g->key.iif = iif;
	g->blocked = 1;
}

/*
 * The key's traffic belongs to software. A routed (S,G) stays as a blocked
 * entry until the kernel deletes it, so its streams never ride (*,G).
 */
static void fdo_mc_block(struct fdo_mc_table *t, const struct fdo_mc_key *k,
			 struct fdo_mc_delta *d)
{
	struct fdo_mc_snap s;
	int idx;

	if (!fdo_mc_is_sg(k) || fdo_mc_key_admit(k)) {
		fdo_mc_del(t, k, d);
		return;
	}
	idx = fdo_mc_find(t, k);
	fdo_mc_snap_begin(t, idx, &s);
	if (idx < 0) {
		idx = fdo_mc_alloc(t, k);
		if (idx < 0) {
			t->sg_lossy = 1;
			fdo_mc_delta_none(d);
			return;
		}
		s.idx = idx;
	}
	fdo_mc_group_block(&t->g[idx], k->iif);
	fdo_mc_snap_end(t, &s, d);
}

/* Count a fallback and retire any group the key had: it goes to software. */
void fdo_mc_refuse(struct fdo_mc_table *t, const struct fdo_mc_key *k,
		   enum fdo_mc_reason r, struct fdo_mc_delta *d)
{
	if ((unsigned int)r < FDO_MC_R_NR)
		t->refused[r]++;
	fdo_mc_block(t, k, d);
}
FDO_MC_EXPORT(fdo_mc_refuse);

/*
 * Replace a group's whole listener set (routed MFC add/replace). The set
 * is sorted, so the same members in another order publish the same chain
 * and need no SYNC. Two members on one egress, more than
 * FDO_MC_MAX_LISTENERS members, a local (host) member, a member MTU below
 * a known @iif_mtu, or no free slot refuses the group: it is retired to
 * software.
 */
enum fdo_mc_reason fdo_mc_set_mtu(struct fdo_mc_table *t,
				  const struct fdo_mc_key *k,
				  const struct fdo_mc_listener *l,
				  unsigned int n, unsigned int gflags,
				  u16 iif_mtu, struct fdo_mc_delta *d)
{
	struct fdo_mc_listener set[FDO_MC_MAX_LISTENERS];
	struct fdo_mc_snap s;
	struct fdo_mc_group *g;
	enum fdo_mc_reason r;
	unsigned int i;
	u8 m = 0;
	int idx;

	r = fdo_mc_key_admit(k);
	if (r) {
		fdo_mc_refuse(t, k, r, d);
		return r;
	}
	if (gflags & FDO_MC_GF_HOST) {
		fdo_mc_refuse(t, k, FDO_MC_R_HOST, d);
		return FDO_MC_R_HOST;
	}
	memset(set, 0, sizeof(set));
	for (i = 0; i < n; i++) {
		int rc = fdo_mc_linsert(set, &m, &l[i]);

		r = rc > 0 ? FDO_MC_R_DUP : rc < 0 ? FDO_MC_R_LISTENERS :
		    iif_mtu && l[i].mtu && l[i].mtu < iif_mtu ? FDO_MC_R_MTU :
		    FDO_MC_R_OK;
		if (r) {
			fdo_mc_refuse(t, k, r, d);
			return r;
		}
	}
	idx = fdo_mc_find(t, k);
	if (!m) {
		fdo_mc_block(t, k, d);
		return FDO_MC_R_OK;
	}
	fdo_mc_snap_begin(t, idx, &s);
	if (idx < 0) {
		idx = fdo_mc_alloc(t, k);
		if (idx < 0) {
			t->refused[FDO_MC_R_TABLE_FULL]++;
			if (fdo_mc_is_sg(k))
				t->sg_lossy = 1;
			fdo_mc_delta_none(d);
			return FDO_MC_R_TABLE_FULL;
		}
		s.idx = idx;
	}
	g = &t->g[idx];
	g->key.iif = k->iif;
	g->blocked = 0;
	memcpy(g->l, set, sizeof(g->l));
	g->n = m;
	g->n_over = 0;
	g->host = 0;
	g->iif_mtu = iif_mtu;
	g->iif_down = !!(gflags & FDO_MC_GF_IIF_DOWN);
	fdo_mc_snap_end(t, &s, d);
	return FDO_MC_R_OK;
}
FDO_MC_EXPORT(fdo_mc_set_mtu);

enum fdo_mc_reason fdo_mc_set(struct fdo_mc_table *t,
			      const struct fdo_mc_key *k,
			      const struct fdo_mc_listener *l, unsigned int n,
			      unsigned int gflags, struct fdo_mc_delta *d)
{
	return fdo_mc_set_mtu(t, k, l, n, gflags, 0, d);
}
FDO_MC_EXPORT(fdo_mc_set);

/* Slot for an incremental update, creating the group when allowed. */
static int fdo_mc_get_incr(struct fdo_mc_table *t, const struct fdo_mc_key *k)
{
	int idx = fdo_mc_find(t, k);

	if (idx >= 0)
		return idx;
	if (!t->join_lossy)
		idx = fdo_mc_alloc(t, k);
	if (idx < 0) {
		t->join_lossy = 1;
		t->refused[FDO_MC_R_TABLE_FULL]++;
	}
	return idx;
}

/*
 * One member joins (bridge MDB port group). A member that cannot be stored
 * (not an FDO port, or beyond the bound) is only counted in n_over: its
 * identity is unknown later, so the group stays in software until every
 * unstored member has left again.
 */
enum fdo_mc_reason fdo_mc_join(struct fdo_mc_table *t,
			       const struct fdo_mc_key *k,
			       const struct fdo_mc_listener *l, bool oif_ok,
			       struct fdo_mc_delta *d)
{
	enum fdo_mc_reason r = fdo_mc_key_admit(k);
	struct fdo_mc_snap s;
	struct fdo_mc_group *g;
	int idx;

	fdo_mc_delta_none(d);
	if (r) {
		t->refused[r]++;
		return r;
	}
	idx = fdo_mc_find(t, k);
	fdo_mc_snap_begin(t, idx, &s);
	idx = fdo_mc_get_incr(t, k);
	if (idx < 0)
		return FDO_MC_R_TABLE_FULL;
	s.idx = idx;
	g = &t->g[idx];
	if (!oif_ok) {
		g->n_over++;
		r = FDO_MC_R_OIF;
	} else if (fdo_mc_linsert(g->l, &g->n, l) < 0) {
		g->n_over++;
		r = FDO_MC_R_LISTENERS;
	}
	if (r)
		t->refused[r]++;
	fdo_mc_snap_end(t, &s, d);
	return r;
}
FDO_MC_EXPORT(fdo_mc_join);

void fdo_mc_leave(struct fdo_mc_table *t, const struct fdo_mc_key *k,
		  s32 oif, u16 vid, struct fdo_mc_delta *d)
{
	struct fdo_mc_snap s;
	struct fdo_mc_group *g;
	int idx = fdo_mc_find(t, k);

	if (idx < 0) {
		fdo_mc_delta_none(d);
		return;
	}
	fdo_mc_snap_begin(t, idx, &s);
	g = &t->g[idx];
	if (!fdo_mc_lremove(g, oif, vid) && g->n_over)
		g->n_over--;
	if (fdo_mc_group_empty(g))
		fdo_mc_free(t, idx);
	fdo_mc_snap_end(t, &s, d);
}
FDO_MC_EXPORT(fdo_mc_leave);

/*
 * Host membership (bridge HOST_MDB). The chain has no copy to the CPU, so
 * while a local member exists the group stays in software (FDO_MC_R_HOST).
 */
enum fdo_mc_reason fdo_mc_host(struct fdo_mc_table *t,
			       const struct fdo_mc_key *k, bool on,
			       struct fdo_mc_delta *d)
{
	enum fdo_mc_reason r = fdo_mc_key_admit(k);
	struct fdo_mc_snap s;
	int idx;

	fdo_mc_delta_none(d);
	if (r) {
		if (on)
			t->refused[r]++;
		return r;
	}
	idx = fdo_mc_find(t, k);
	if (idx < 0 && !on)
		return FDO_MC_R_OK;
	fdo_mc_snap_begin(t, idx, &s);
	if (idx < 0) {
		idx = fdo_mc_get_incr(t, k);
		if (idx < 0)
			return FDO_MC_R_TABLE_FULL;
		s.idx = idx;
	}
	t->g[idx].host = on;
	if (fdo_mc_group_empty(&t->g[idx]))
		fdo_mc_free(t, idx);
	fdo_mc_snap_end(t, &s, d);
	if (!on)
		return FDO_MC_R_OK;
	t->refused[FDO_MC_R_HOST]++;
	return FDO_MC_R_HOST;
}
FDO_MC_EXPORT(fdo_mc_host);

/*
 * Link down/up: listeners on @ifindex are parked (dropped from the chain
 * but kept), and a group whose ingress is @ifindex is uninstalled, so a flap
 * restores the chain without a new MFC/MDB event. Returns how many groups'
 * chains changed.
 */
unsigned int fdo_mc_port_state(struct fdo_mc_table *t, s32 ifindex,
			       bool down, unsigned int kinds)
{
	unsigned int changed = 0;
	int i;

	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		struct fdo_mc_group *g = &t->g[i];
		struct fdo_mc_snap s;
		unsigned int j;

		if (!g->in_use || !(kinds & FDO_MC_KIND_BIT(g->key.kind)))
			continue;
		fdo_mc_snap_begin(t, i, &s);
		if (g->key.iif == ifindex)
			g->iif_down = down;
		for (j = 0; j < g->n; j++) {
			if (g->l[j].oif != ifindex)
				continue;
			if (down)
				g->l[j].flags |= FDO_MC_LF_DOWN;
			else
				g->l[j].flags &= ~FDO_MC_LF_DOWN;
		}
		changed += fdo_mc_snap_end(t, &s, NULL);
	}
	return changed;
}
FDO_MC_EXPORT(fdo_mc_port_state);

/* @ifindex is gone (unregister, vif delete): forget it for good. */
unsigned int fdo_mc_port_remove(struct fdo_mc_table *t, s32 ifindex,
				unsigned int kinds)
{
	unsigned int changed = 0;
	int i;

	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		struct fdo_mc_group *g = &t->g[i];
		struct fdo_mc_snap s;
		unsigned int j;

		if (!g->in_use || !(kinds & FDO_MC_KIND_BIT(g->key.kind)))
			continue;
		fdo_mc_snap_begin(t, i, &s);
		if (g->key.iif == ifindex) {
			/* The kernel keeps an (S,G) whose parent vif is gone. */
			if (fdo_mc_is_sg(&g->key))
				fdo_mc_group_block(g, 0);
			else
				fdo_mc_free(t, i);
		} else if (!g->blocked) {
			for (j = g->n; j-- > 0;)
				if (g->l[j].oif == ifindex)
					fdo_mc_lremove(g, g->l[j].oif, g->l[j].vid);
			if (fdo_mc_group_empty(g)) {
				if (fdo_mc_is_sg(&g->key))
					fdo_mc_group_block(g, g->key.iif);
				else
					fdo_mc_free(t, i);
			}
		}
		changed += fdo_mc_snap_end(t, &s, NULL);
	}
	return changed;
}
FDO_MC_EXPORT(fdo_mc_port_remove);

/*
 * @ifindex changed MTU: a listener below its group's ingress MTU, or an
 * ingress above a listener, parks the group until the MTUs agree again.
 */
unsigned int fdo_mc_port_mtu(struct fdo_mc_table *t, s32 ifindex, u16 mtu)
{
	unsigned int changed = 0;
	int i;

	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		struct fdo_mc_group *g = &t->g[i];
		struct fdo_mc_snap s;
		unsigned int j;

		if (!g->in_use)
			continue;
		fdo_mc_snap_begin(t, i, &s);
		if (g->key.iif == ifindex && g->iif_mtu)
			g->iif_mtu = mtu;
		for (j = 0; j < g->n; j++)
			if (g->l[j].oif == ifindex && g->l[j].mtu)
				g->l[j].mtu = mtu;
		changed += fdo_mc_snap_end(t, &s, NULL);
	}
	return changed;
}
FDO_MC_EXPORT(fdo_mc_port_mtu);

void fdo_mc_flush(struct fdo_mc_table *t, unsigned int kinds)
{
	int i;

	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		struct fdo_mc_snap s;

		if (!t->g[i].in_use ||
		    !(kinds & FDO_MC_KIND_BIT(t->g[i].key.kind)))
			continue;
		fdo_mc_snap_begin(t, i, &s);
		fdo_mc_free(t, i);
		fdo_mc_snap_end(t, &s, NULL);
	}
	if (kinds & FDO_MC_KIND_BIT(FDO_MC_L2))
		t->join_lossy = 0;
	if ((kinds & FDO_MC_KIND_BIT(FDO_MC_IP4)) &&
	    (kinds & FDO_MC_KIND_BIT(FDO_MC_IP6)))
		t->sg_lossy = 0;
}
FDO_MC_EXPORT(fdo_mc_flush);

/*
 * The group a routed stream (S, G, iif) rides: its (S,G) entry, else the
 * (*,G) entry on the same ingress, as ipmr_cache_find()/_any() resolve it.
 * An (S,G) entry that is blocked or expects another ingress ends the lookup:
 * the kernel drops or punts that stream and never consults (*,G) for it.
 */
int fdo_mc_stream_group(const struct fdo_mc_table *t,
			const struct fdo_mc_key *stream)
{
	struct fdo_mc_key k = *stream;
	int idx;

	if (k.kind != FDO_MC_IP4 && k.kind != FDO_MC_IP6)
		return -1;
	k.any_src = 0;
	k.vid = 0;
	idx = fdo_mc_find(t, &k);
	if (idx >= 0)
		return t->g[idx].blocked || t->g[idx].key.iif != stream->iif ?
		       -1 : idx;
	if (t->sg_lossy)
		return -1;
	k.any_src = 1;
	memset(k.src, 0, sizeof(k.src));
	return fdo_mc_find(t, &k);
}
FDO_MC_EXPORT(fdo_mc_stream_group);

/*
 * The 50-byte routed ehash key of one UDP stream, byte-identical to the
 * unicast dual layout (fdo_fe_build_key_dual()): [0] family marker 0x40 or
 * 0x60, [1..8] IPv4 src/dst, [9..24] IPv6 src, [25..40] IPv6 dst, [41] L4
 * protocol, [42..45] ports in network order (@l4), [46..49] VID and PPPoE
 * session 0. Only a concrete (S, G) stream has a key: (*,G) is a template
 * and bridged groups stay in software.
 */
bool fdo_mc_root_key(const struct fdo_mc_key *stream, const u8 l4[4],
		     u8 out[FDO_MC_ROOT_KEY_SIZE])
{
	memset(out, 0, FDO_MC_ROOT_KEY_SIZE);
	if (stream->any_src)
		return false;
	switch (stream->kind) {
	case FDO_MC_IP4:
		out[0] = 0x40;
		memcpy(out + 1, stream->src, 4);
		memcpy(out + 5, stream->grp, 4);
		break;
	case FDO_MC_IP6:
		out[0] = 0x60;
		memcpy(out + 9, stream->src, 16);
		memcpy(out + 25, stream->grp, 16);
		break;
	default:
		return false;
	}
	out[41] = 17;	/* IPPROTO_UDP */
	memcpy(out + 42, l4, 4);
	return true;
}
FDO_MC_EXPORT(fdo_mc_root_key);
