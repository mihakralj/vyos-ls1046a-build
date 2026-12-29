/* Host ASan/UBSan harness for fdo_mc_core.c (W3-5 / G6 multicast control plane). */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fdo_mc.h"

#define CHECK(c)							\
	do {								\
		if (!(c)) {						\
			fprintf(stderr, "%s:%d: CHECK(%s) failed\n",	\
				__FILE__, __LINE__, #c);		\
			exit(1);					\
		}							\
	} while (0)

static struct fdo_mc_table *tbl_new(void)
{
	struct fdo_mc_table *t = calloc(1, sizeof(*t));

	CHECK(t);
	return t;
}

static struct fdo_mc_key k4(unsigned int s, unsigned int g, int iif)
{
	struct fdo_mc_key k;

	memset(&k, 0, sizeof(k));
	k.kind = FDO_MC_IP4;
	k.any_src = !s;
	k.iif = iif;
	k.src[0] = s >> 24; k.src[1] = s >> 16; k.src[2] = s >> 8; k.src[3] = s;
	k.grp[0] = g >> 24; k.grp[1] = g >> 16; k.grp[2] = g >> 8; k.grp[3] = g;
	return k;
}

static struct fdo_mc_key k6(const unsigned char grp[16], int iif)
{
	struct fdo_mc_key k;

	memset(&k, 0, sizeof(k));
	k.kind = FDO_MC_IP6;
	k.any_src = 1;
	k.iif = iif;
	memcpy(k.grp, grp, 16);
	return k;
}

static struct fdo_mc_key kl2(const unsigned char mac[6], int br, int vid)
{
	struct fdo_mc_key k;

	memset(&k, 0, sizeof(k));
	k.kind = FDO_MC_L2;
	k.iif = br;
	k.vid = vid;
	memcpy(k.grp, mac, 6);
	return k;
}

static struct fdo_mc_listener L(int oif, int vid)
{
	struct fdo_mc_listener l;

	memset(&l, 0, sizeof(l));
	l.oif = oif;
	l.vid = vid;
	return l;
}

static int chain(const struct fdo_mc_table *t, const struct fdo_mc_key *k,
		 struct fdo_mc_node *c)
{
	int idx = fdo_mc_find(t, k);

	memset(c, 0, sizeof(*c) * FDO_MC_CHAIN_MAX);
	return idx < 0 ? 0 : fdo_mc_chain_build(&t->g[idx], c);
}

/* A routed (S,G) in software: still listed, to shadow (*,G), but no chain. */
static bool blocked(const struct fdo_mc_table *t, const struct fdo_mc_key *k)
{
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	int idx = fdo_mc_find(t, k);

	return idx >= 0 && t->g[idx].blocked && !chain(t, k, c) &&
	       fdo_mc_stream_group(t, k) < 0;
}

#define IP(a, b, c, d) (((unsigned int)(a) << 24) | ((b) << 16) | ((c) << 8) | (d))

static void test_admit_and_dmac(void)
{
	static const unsigned char ff02[16] = { 0xff, 0x02, [15] = 0xfb };
	static const unsigned char ff05[16] = { 0xff, 0x05, [13] = 0x01, [15] = 0x03 };
	static const unsigned char m_ll[6] = { 0x01, 0x00, 0x5e, 0x00, 0x00, 0xfb };
	static const unsigned char m_ok[6] = { 0x01, 0x00, 0x5e, 0x01, 0x02, 0x03 };
	static const unsigned char m_sn[6] = { 0x33, 0x33, 0xff, 0x00, 0x01, 0x85 };
	static const unsigned char m_6ok[6] = { 0x33, 0x33, 0x00, 0x01, 0x00, 0x03 };
	static const unsigned char m_uc[6] = { 0x02, 0x00, 0x5e, 0x01, 0x02, 0x03 };
	struct fdo_mc_key k;
	unsigned char mac[6];

	k = k4(0, IP(224, 0, 0, 251), 3);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_LINK_LOCAL);
	k = k4(0, IP(10, 0, 0, 1), 3);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_NOT_MCAST);
	k = k4(0, IP(224, 129, 2, 3), 3);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_OK);
	CHECK(fdo_mc_dmac(&k, mac));
	CHECK(!memcmp(mac, m_ok, 6));
	k = k6(ff02, 3);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_LINK_LOCAL);
	k = k6(ff05, 3);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_OK);
	CHECK(fdo_mc_dmac(&k, mac));
	CHECK(!memcmp(mac, m_6ok, 6));
	k = kl2(m_ll, 9, 1);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_LINK_LOCAL);
	k = kl2(m_sn, 9, 1);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_LINK_LOCAL);
	k = kl2(m_uc, 9, 1);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_NOT_MCAST);
	k = kl2(m_ok, 9, 1);
	CHECK(fdo_mc_key_admit(&k) == FDO_MC_R_OK);
	CHECK(!strcmp(fdo_mc_reason_name(FDO_MC_R_TABLE_FULL), "table_full"));
}

static void test_set_bound_dedup_and_order(void)
{
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_key k = k4(IP(10, 99, 1, 112), IP(239, 1, 2, 3), 5);
	struct fdo_mc_listener l[FDO_MC_MAX_LISTENERS + 2];
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	struct fdo_mc_delta d;
	unsigned int i;
	u32 gen;
	int n;

	CHECK(FDO_MC_CHAIN_MAX == FDO_MC_MAX_LISTENERS);	/* no CPU node */
	for (i = 0; i < FDO_MC_MAX_LISTENERS; i++)
		l[i] = L(20 - i, 0);	/* reverse order */
	CHECK(fdo_mc_set(t, &k, l, FDO_MC_MAX_LISTENERS, 0, &d) == FDO_MC_R_OK);
	CHECK(d.changed && !d.sync && d.n_before == 0);
	CHECK(d.n_after == FDO_MC_MAX_LISTENERS);
	n = chain(t, &k, c);
	CHECK(n == FDO_MC_MAX_LISTENERS);
	for (i = 0; i < (unsigned int)n; i++) {
		CHECK(c[i].last == (i + 1 == (unsigned int)n));
		CHECK(c[i].oif == (s32)(13 + i));	/* sorted */
		CHECK(c[i].dmac[0] == 0x01 && c[i].dmac[3] == 0x01 && c[i].dmac[5] == 0x03);
	}

	/* Same members, another order: no chain change, no SYNC. */
	gen = t->g[fdo_mc_find(t, &k)].gen;
	for (i = 0; i < FDO_MC_MAX_LISTENERS; i++)
		l[i] = L(13 + i, 0);
	CHECK(fdo_mc_set(t, &k, l, FDO_MC_MAX_LISTENERS, 0, &d) == FDO_MC_R_OK);
	CHECK(!d.changed && !d.sync && t->syncs == 0);
	CHECK(t->g[fdo_mc_find(t, &k)].gen == gen);

	/* Ninth distinct listener: the group is retired to software. */
	l[FDO_MC_MAX_LISTENERS] = L(99, 0);
	CHECK(fdo_mc_set(t, &k, l, FDO_MC_MAX_LISTENERS + 1, 0, &d) == FDO_MC_R_LISTENERS);
	CHECK(d.changed && d.sync && d.n_after == 0);
	CHECK(blocked(t, &k) && t->n_groups == 1);
	CHECK(t->refused[FDO_MC_R_LISTENERS] == 1 && t->syncs == 1);

	/* Link-local never enters the table. */
	k = k4(0, IP(224, 0, 0, 13), 5);
	CHECK(fdo_mc_set(t, &k, l, 1, 0, &d) == FDO_MC_R_LINK_LOCAL);
	CHECK(t->n_groups == 1 && t->refused[FDO_MC_R_LINK_LOCAL] == 1);
	free(t);
}

/*
 * Phase 1 refusals (spec A3/A5): a host member, a member MTU below the
 * ingress MTU, two members on one egress and a vif TTL threshold above 1
 * keep the group in software.
 */
static void test_refusals(void)
{
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_key k = k4(IP(10, 0, 0, 1), IP(239, 3, 3, 3), 5);
	struct fdo_mc_listener l[3] = { L(6, 0), L(7, 0), L(6, 0) };
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	struct fdo_mc_delta d;

	CHECK(!strcmp(fdo_mc_reason_name(FDO_MC_R_HOST), "host"));
	CHECK(!strcmp(fdo_mc_reason_name(FDO_MC_R_MTU), "mtu"));
	CHECK(!strcmp(fdo_mc_reason_name(FDO_MC_R_TTL), "ttl_threshold"));
	CHECK(!strcmp(fdo_mc_reason_name(FDO_MC_R_DUP), "dup_egress"));

	/* A duplicate egress is refused, not folded. */
	CHECK(fdo_mc_set(t, &k, l, 3, 0, &d) == FDO_MC_R_DUP);
	CHECK(blocked(t, &k) && t->refused[FDO_MC_R_DUP] == 1);

	/* Host membership retires an installed group. */
	CHECK(fdo_mc_set(t, &k, l, 2, 0, &d) == FDO_MC_R_OK && d.n_after == 2);
	CHECK(fdo_mc_set(t, &k, l, 2, FDO_MC_GF_HOST, &d) == FDO_MC_R_HOST);
	CHECK(d.sync && d.n_after == 0 && blocked(t, &k));
	CHECK(t->refused[FDO_MC_R_HOST] == 1);

	/* Member MTU below the ingress MTU. */
	l[0].mtu = 1500;
	l[1].mtu = 1400;
	CHECK(fdo_mc_set_mtu(t, &k, l, 2, 0, 1500, &d) == FDO_MC_R_MTU);
	CHECK(blocked(t, &k) && t->refused[FDO_MC_R_MTU] == 1);
	l[1].mtu = 9000;
	CHECK(fdo_mc_set_mtu(t, &k, l, 2, 0, 1500, &d) == FDO_MC_R_OK);
	CHECK(chain(t, &k, c) == 2);
	/* A later MTU change parks the group and a restore republishes it. */
	CHECK(fdo_mc_port_mtu(t, 7, 1280) == 1);
	CHECK(chain(t, &k, c) == 0);
	CHECK(fdo_mc_port_mtu(t, 7, 1500) == 1);
	CHECK(chain(t, &k, c) == 2);
	CHECK(fdo_mc_port_mtu(t, 5, 9000) == 1);	/* ingress grows */
	CHECK(chain(t, &k, c) == 0);
	free(t);
}

static void test_leave_sync_and_host_only(void)
{
	static const unsigned char mac[6] = { 0x01, 0x00, 0x5e, 0x02, 0x02, 0x02 };
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_key k = kl2(mac, 9, 0);
	struct fdo_mc_listener l[2] = { L(6, 0), L(7, 0) };
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	struct fdo_mc_delta d;

	CHECK(fdo_mc_join(t, &k, &l[0], true, &d) == FDO_MC_R_OK);
	CHECK(fdo_mc_join(t, &k, &l[1], true, &d) == FDO_MC_R_OK);
	CHECK(chain(t, &k, c) == 2 && c[1].oif == 7 && c[1].last);
	/* A host member keeps the group in software: no CPU node. */
	CHECK(fdo_mc_host(t, &k, true, &d) == FDO_MC_R_HOST);
	CHECK(d.sync && d.n_after == 0 && chain(t, &k, c) == 0);
	CHECK(t->refused[FDO_MC_R_HOST] == 1);
	fdo_mc_leave(t, &k, 7, 0, &d);
	CHECK(!d.changed && chain(t, &k, c) == 0);
	CHECK(fdo_mc_host(t, &k, false, &d) == FDO_MC_R_OK);
	CHECK(d.changed && !d.sync && chain(t, &k, c) == 1);
	fdo_mc_leave(t, &k, 6, 0, &d);
	CHECK(d.sync && d.n_after == 0 && fdo_mc_find(t, &k) < 0 && t->n_groups == 0);
	free(t);
}

static void test_port_flap_and_remove(void)
{
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_key k = k4(IP(10, 0, 0, 1), IP(239, 1, 1, 1), 5);
	struct fdo_mc_listener l[2] = { L(6, 0), L(7, 0) };
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	unsigned int all = FDO_MC_KINDS_ALL;

	CHECK(fdo_mc_set(t, &k, l, 2, 0, NULL) == FDO_MC_R_OK);
	CHECK(fdo_mc_port_state(t, 7, true, all) == 1);
	CHECK(chain(t, &k, c) == 1 && c[0].oif == 6 && c[0].last);
	CHECK(fdo_mc_port_state(t, 7, false, all) == 1);
	CHECK(chain(t, &k, c) == 2);
	CHECK(fdo_mc_port_state(t, 5, true, all) == 1);
	CHECK(chain(t, &k, c) == 0);
	CHECK(fdo_mc_port_state(t, 5, false, all) == 1);
	CHECK(chain(t, &k, c) == 2);
	CHECK(t->syncs == 3);	/* up(5) only publishes */
	CHECK(fdo_mc_port_state(t, 5, true, FDO_MC_KIND_BIT(FDO_MC_L2)) == 0);	/* kind filter */

	CHECK(fdo_mc_port_remove(t, 6, all) == 1);
	CHECK(chain(t, &k, c) == 1 && c[0].oif == 7);
	CHECK(fdo_mc_port_remove(t, 5, all) == 1);
	CHECK(blocked(t, &k) && t->n_groups == 1);

	/* A listener parked by the caller (port already down) is not published. */
	l[1].flags = FDO_MC_LF_DOWN;
	CHECK(fdo_mc_set(t, &k, l, 2, 0, NULL) == FDO_MC_R_OK);
	CHECK(chain(t, &k, c) == 1 && c[0].oif == 6);
	CHECK(fdo_mc_set(t, &k, l, 2, FDO_MC_GF_IIF_DOWN, NULL) == FDO_MC_R_OK);
	CHECK(chain(t, &k, c) == 0);
	free(t);
}

static void test_l2_overflow_and_unknown_member(void)
{
	static const unsigned char mac[6] = { 0x01, 0x00, 0x5e, 0x01, 0x02, 0x03 };
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_key k = kl2(mac, 9, 10);
	struct fdo_mc_node c[FDO_MC_CHAIN_MAX];
	struct fdo_mc_listener l;
	struct fdo_mc_delta d;
	int i;

	for (i = 0; i < FDO_MC_MAX_LISTENERS; i++) {
		l = L(20 + i, 10);
		CHECK(fdo_mc_join(t, &k, &l, true, &d) == FDO_MC_R_OK);
	}
	l = L(20, 10);
	CHECK(fdo_mc_join(t, &k, &l, true, &d) == FDO_MC_R_OK && !d.changed);	/* duplicate */
	CHECK(chain(t, &k, c) == FDO_MC_MAX_LISTENERS);
	CHECK(!memcmp(c[0].dmac, mac, 6));

	l = L(99, 10);
	CHECK(fdo_mc_join(t, &k, &l, true, &d) == FDO_MC_R_LISTENERS);
	CHECK(d.sync && d.n_after == 0);	/* ninth member: back to software */
	/* A stored member leaving cannot reinstate the group while 99 is unknown. */
	fdo_mc_leave(t, &k, 20, 10, &d);
	CHECK(chain(t, &k, c) == 0);
	fdo_mc_leave(t, &k, 99, 10, &d);	/* the unstored member leaves */
	CHECK(d.changed && !d.sync && chain(t, &k, c) == FDO_MC_MAX_LISTENERS - 1);

	/* A member on a non-FDO port keeps the group in software. */
	l = L(77, 10);
	CHECK(fdo_mc_join(t, &k, &l, false, &d) == FDO_MC_R_OIF);
	CHECK(d.sync && chain(t, &k, c) == 0);
	fdo_mc_leave(t, &k, 77, 10, &d);
	CHECK(chain(t, &k, c) == FDO_MC_MAX_LISTENERS - 1);

	for (i = 1; i < FDO_MC_MAX_LISTENERS; i++)
		fdo_mc_leave(t, &k, 20 + i, 10, NULL);
	CHECK(fdo_mc_find(t, &k) < 0 && t->n_groups == 0);
	free(t);
}

static void test_table_full_and_lossy_join(void)
{
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_listener l = L(6, 0);
	struct fdo_mc_key k;
	unsigned char mac[6] = { 0x01, 0x00, 0x5e, 0x01, 0x00, 0x00 };
	int i;

	for (i = 0; i < FDO_MC_MAX_GROUPS; i++) {
		k = k4(0, IP(239, 0, i >> 8, i & 0xff), 5);
		CHECK(fdo_mc_set(t, &k, &l, 1, 0, NULL) == FDO_MC_R_OK);
	}
	k = k4(0, IP(239, 9, 0, 1), 5);
	CHECK(fdo_mc_set(t, &k, &l, 1, 0, NULL) == FDO_MC_R_TABLE_FULL);
	CHECK(t->n_groups == FDO_MC_MAX_GROUPS && t->refused[FDO_MC_R_TABLE_FULL] == 1);
	CHECK(!t->sg_lossy);

	k = kl2(mac, 9, 1);
	CHECK(fdo_mc_join(t, &k, &l, true, NULL) == FDO_MC_R_TABLE_FULL);
	CHECK(t->join_lossy);
	/* A slot frees, but the refused member is unknown: no partial L2 group. */
	CHECK(fdo_mc_port_remove(t, 5, FDO_MC_KINDS_ALL) == FDO_MC_MAX_GROUPS);
	l = L(7, 0);
	CHECK(fdo_mc_join(t, &k, &l, true, NULL) == FDO_MC_R_TABLE_FULL);
	CHECK(t->n_groups == 0);
	fdo_mc_flush(t, FDO_MC_KIND_BIT(FDO_MC_L2));
	CHECK(!t->join_lossy);
	CHECK(fdo_mc_join(t, &k, &l, true, NULL) == FDO_MC_R_OK && t->n_groups == 1);
	fdo_mc_flush(t, FDO_MC_KINDS_ALL);
	CHECK(t->n_groups == 0);
	free(t);
}

static void test_mfc_lower(void)
{
	s32 ifx[FDO_MC_MAX_VIFS] = { [0] = 5, [1] = 6, [2] = 7, [3] = 8 };
	u8 ok[FDO_MC_MAX_VIFS] = { [0] = 1, [1] = 1, [2] = 1, [3] = 0 };
	u8 ttls[FDO_MC_MAX_VIFS];
	struct fdo_mc_listener out[FDO_MC_MAX_LISTENERS];
	unsigned int n;
	s32 iif;
	int v;

	memset(ttls, 255, sizeof(ttls));
	ttls[0] = 1;	/* the parent itself never forwards */
	ttls[1] = 1;
	ttls[2] = 64;
	/* The FE cannot enforce a vif TTL threshold above 1. */
	CHECK(fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 4, out, &n, &iif) == FDO_MC_R_TTL);
	CHECK(iif == 5);
	ttls[2] = 0;	/* would forward an expiring packet */
	CHECK(fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 4, out, &n, &iif) == FDO_MC_R_TTL);
	ttls[2] = 1;
	CHECK(fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 4, out, &n, &iif) == FDO_MC_R_OK);
	CHECK(iif == 5 && n == 2 && out[0].oif == 6 && out[1].oif == 7 && out[1].ttl_min == 1);
	/* maxvif is exclusive. */
	CHECK(fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 2, out, &n, &iif) == FDO_MC_R_OK && n == 1);
	ttls[3] = 1;	/* non-FDO egress */
	CHECK(fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, 4, out, &n, &iif) == FDO_MC_R_OIF && iif == 5);
	CHECK(fdo_mc_mfc_lower(ifx, ok, 3, ttls, 0, 4, out, &n, &iif) == FDO_MC_R_IIF && iif == 8);
	CHECK(fdo_mc_mfc_lower(ifx, ok, 9, ttls, 0, 4, out, &n, &iif) == FDO_MC_R_IIF && iif == 0);
	CHECK(fdo_mc_mfc_lower(ifx, ok, FDO_MC_MAX_VIFS, ttls, 0, 4, out, &n, &iif) == FDO_MC_R_IIF);

	for (v = 1; v < FDO_MC_MAX_VIFS; v++) {
		ifx[v] = 100 + v;
		ok[v] = 1;
		ttls[v] = 255;
	}
	for (v = 1; v <= FDO_MC_MAX_LISTENERS; v++)
		ttls[v] = 1;
	CHECK(fdo_mc_mfc_lower(ifx, ok, 0, ttls, -3, 99, out, &n, &iif) == FDO_MC_R_OK);
	CHECK(n == FDO_MC_MAX_LISTENERS);
	ttls[FDO_MC_MAX_LISTENERS + 1] = 1;
	CHECK(fdo_mc_mfc_lower(ifx, ok, 0, ttls, 0, FDO_MC_MAX_VIFS, out, &n, &iif) == FDO_MC_R_LISTENERS);
}

static void test_root_key_and_stream(void)
{
	static const unsigned char s6[16] = { 0x20, 0x01, 0x0d, 0xb8, [15] = 0x07 };
	static const unsigned char g6[16] = { 0xff, 0x05, [13] = 0x01, [15] = 0x03 };
	static const unsigned char l4[4] = { 0x13, 0x88, 0x27, 0x10 };
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_listener l = L(6, 0);
	struct fdo_mc_key sg = k4(IP(10, 0, 0, 1), IP(239, 1, 1, 1), 5);
	struct fdo_mc_key star = k4(0, IP(239, 1, 1, 1), 5);
	struct fdo_mc_key x;
	u8 key[FDO_MC_ROOT_KEY_SIZE];
	unsigned int i;

	CHECK(FDO_MC_ROOT_KEY_SIZE == 50);
	memset(key, 0xaa, sizeof(key));
	CHECK(fdo_mc_root_key(&sg, l4, key));
	CHECK(key[0] == 0x40 && key[1] == 10 && key[4] == 1 && key[5] == 239 && key[8] == 1);
	for (i = 9; i < 41; i++)
		CHECK(key[i] == 0);
	CHECK(key[41] == 17 && key[42] == 0x13 && key[43] == 0x88 &&
	      key[44] == 0x27 && key[45] == 0x10);
	CHECK(!key[46] && !key[47] && !key[48] && !key[49]);
	x = k6(g6, 5);
	memcpy(x.src, s6, 16);
	x.any_src = 0;
	CHECK(fdo_mc_root_key(&x, l4, key));
	CHECK(key[0] == 0x60 && !key[1] && !key[8]);
	CHECK(!memcmp(key + 9, s6, 16) && !memcmp(key + 25, g6, 16));
	CHECK(key[41] == 17);
	x = kl2(g6, 9, 0);
	CHECK(!fdo_mc_root_key(&x, l4, key));	/* bridged stays software */
	CHECK(!fdo_mc_root_key(&star, l4, key));	/* a template has no source */

	/* A stream takes its (S,G) group, else the (*,G) template. */
	x = k4(IP(10, 0, 0, 2), IP(239, 1, 1, 1), 5);
	CHECK(fdo_mc_stream_group(t, &sg) < 0);
	CHECK(fdo_mc_set(t, &star, &l, 1, 0, NULL) == FDO_MC_R_OK);
	CHECK(fdo_mc_stream_group(t, &x) == fdo_mc_find(t, &star));
	CHECK(fdo_mc_set(t, &sg, &l, 1, 0, NULL) == FDO_MC_R_OK);
	CHECK(fdo_mc_stream_group(t, &sg) == fdo_mc_find(t, &sg));
	CHECK(fdo_mc_stream_group(t, &x) == fdo_mc_find(t, &star));
	x.iif = 6;
	CHECK(fdo_mc_stream_group(t, &x) < 0);
	free(t);
}

/*
 * The kernel finds (S,G) without the ingress and never falls through to
 * (*,G) once it exists. Every way (S,G) can stop forwarding must therefore
 * stop its streams from riding (*,G) too.
 */
static void test_sg_shadows_star(void)
{
	struct fdo_mc_table *t = tbl_new();
	struct fdo_mc_listener l = L(6, 0);
	struct fdo_mc_key star = k4(0, IP(239, 1, 1, 1), 5);
	struct fdo_mc_key sg = k4(IP(10, 0, 0, 1), IP(239, 1, 1, 1), 5);
	struct fdo_mc_key other = k4(IP(10, 0, 0, 2), IP(239, 1, 1, 1), 5);
	struct fdo_mc_key moved = sg;
	struct fdo_mc_delta d;
	int i;

	CHECK(fdo_mc_set(t, &star, &l, 1, 0, NULL) == FDO_MC_R_OK);
	CHECK(fdo_mc_stream_group(t, &sg) == fdo_mc_find(t, &star));

	/* Pruned: no egress left. */
	CHECK(fdo_mc_set(t, &sg, &l, 0, 0, NULL) == FDO_MC_R_OK);
	CHECK(blocked(t, &sg));
	CHECK(fdo_mc_stream_group(t, &other) == fdo_mc_find(t, &star));
	/* Refused. */
	fdo_mc_refuse(t, &sg, FDO_MC_R_OIF, NULL);
	CHECK(blocked(t, &sg));
	/* Refused with an unknown parent vif. */
	moved.iif = 0;
	fdo_mc_refuse(t, &moved, FDO_MC_R_IIF, NULL);
	CHECK(blocked(t, &sg) && t->n_groups == 2);

	/* RPF change: one entry, and the old ingress stops at once. */
	CHECK(fdo_mc_set(t, &sg, &l, 1, 0, NULL) == FDO_MC_R_OK);
	CHECK(fdo_mc_stream_group(t, &sg) == fdo_mc_find(t, &sg));
	moved.iif = 7;
	CHECK(fdo_mc_set(t, &moved, &l, 1, 0, &d) == FDO_MC_R_OK);
	CHECK(d.changed && d.sync && t->n_groups == 2);
	CHECK(fdo_mc_stream_group(t, &sg) < 0);
	CHECK(fdo_mc_stream_group(t, &moved) == fdo_mc_find(t, &sg));

	/* The last egress, then the parent vif, disappear. */
	CHECK(fdo_mc_port_remove(t, 6, FDO_MC_KINDS_ALL) == 2);
	CHECK(blocked(t, &moved) && fdo_mc_find(t, &star) < 0);
	CHECK(fdo_mc_set(t, &star, &l, 1, 0, NULL) == FDO_MC_R_OK);
	fdo_mc_port_remove(t, 7, FDO_MC_KINDS_ALL);
	CHECK(blocked(t, &sg));

	/* Only the kernel's delete gives the streams back to (*,G). */
	fdo_mc_del(t, &sg, NULL);
	CHECK(fdo_mc_stream_group(t, &sg) == fdo_mc_find(t, &star));

	/* (*,G) moved in place: every ingress of the group goes. */
	fdo_mc_del_star(t, &star);
	CHECK(fdo_mc_find(t, &star) < 0 && t->n_groups == 0);

	/* No slot for an (S,G): nobody may use (*,G) until a flush. */
	CHECK(fdo_mc_set(t, &star, &l, 1, 0, NULL) == FDO_MC_R_OK);
	for (i = 1; i < FDO_MC_MAX_GROUPS; i++) {
		struct fdo_mc_key k = k4(0, IP(239, 2, i >> 8, i & 0xff), 5);

		CHECK(fdo_mc_set(t, &k, &l, 1, 0, NULL) == FDO_MC_R_OK);
	}
	fdo_mc_refuse(t, &sg, FDO_MC_R_OIF, NULL);
	CHECK(t->sg_lossy && fdo_mc_stream_group(t, &sg) < 0);
	fdo_mc_flush(t, FDO_MC_KINDS_ALL);
	CHECK(!t->sg_lossy && t->n_groups == 0);
	free(t);
}

int main(void)
{
	test_admit_and_dmac();
	test_set_bound_dedup_and_order();
	test_refusals();
	test_leave_sync_and_host_only();
	test_port_flap_and_remove();
	test_l2_overflow_and_unknown_member();
	test_table_full_and_lossy_join();
	test_mfc_lower();
	test_root_key_and_stream();
	test_sg_shadows_star();
	printf("fdo_mc_core: all checks passed\n");
	return 0;
}
