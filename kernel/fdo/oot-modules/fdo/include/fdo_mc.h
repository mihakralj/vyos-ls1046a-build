/* SPDX-License-Identifier: GPL-2.0 */
/*
 * FDO multicast (W3-5 / G6) control-plane core.
 *
 * Bounded replication groups keyed (S|*, G, ingress ifindex) for routed
 * IPv4/IPv6 MFC and (bridge ifindex, VID, group MAC) for bridged MDB, each
 * with at most FDO_MC_MAX_LISTENERS egress listeners plus an optional
 * copy-to-CPU listener. The functions are pure over a caller-locked table
 * and build unchanged in fdo.ko and in the host harness
 * (tests/dut/fdo_mc_core.c), which is why this header carries its own
 * fixed-width typedefs outside __KERNEL__.
 *
 * A group's published replication chain is what fdo_mc_chain_build()
 * returns. Every mutator reports through struct fdo_mc_delta whether that
 * chain changed and whether an installed chain was retired, i.e. whether
 * the hardware stage must run FMan INV0 SYNC before freeing the old nodes.
 */
#ifndef _FDO_MC_H
#define _FDO_MC_H

#ifdef __KERNEL__
#include <linux/types.h>
#else
#include <stdbool.h>
#include <stdint.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;
#endif

/* Vendor ceiling: cdx_ehash.c:982-996, docs/flowtable/multicast.md:437. */
#define FDO_MC_MAX_LISTENERS	8
#define FDO_MC_MAX_GROUPS	256
/* MAXVIFS (ipmr) == MAXMIFS (ip6mr). */
#define FDO_MC_MAX_VIFS		32
/* Listener nodes plus the copy-to-CPU node. */
#define FDO_MC_CHAIN_MAX	(FDO_MC_MAX_LISTENERS + 1)

/*
 * Microcode opcode the chain is meant to lower to. Hypothesis only: no
 * silicon run has exercised it and nothing in fdo.ko programs it.
 */
#define FDO_MC_OPC_REPLICATE_PKT	0x02

enum fdo_mc_kind {
	FDO_MC_IP4 = 1,
	FDO_MC_IP6 = 2,
	FDO_MC_L2 = 3,
};

#define FDO_MC_KIND_BIT(k)	(1u << (k))
#define FDO_MC_KINDS_ALL	(FDO_MC_KIND_BIT(FDO_MC_IP4) | \
				 FDO_MC_KIND_BIT(FDO_MC_IP6) | \
				 FDO_MC_KIND_BIT(FDO_MC_L2))

/* Software-fallback reasons; FDO_MC_R_OK is admission. */
enum fdo_mc_reason {
	FDO_MC_R_OK,
	FDO_MC_R_NOT_MCAST,
	FDO_MC_R_LINK_LOCAL,
	FDO_MC_R_MRT_TABLE,	/* not the default mroute table */
	FDO_MC_R_IIF,		/* ingress vif unknown or not an FDO port */
	FDO_MC_R_OIF,		/* an egress vif or port is not an FDO port */
	FDO_MC_R_LISTENERS,	/* more than FDO_MC_MAX_LISTENERS */
	FDO_MC_R_TABLE_FULL,	/* FDO_MC_MAX_GROUPS in use */
	FDO_MC_R_NR,
};

struct fdo_mc_key {
	u8 kind;		/* enum fdo_mc_kind */
	u8 any_src;		/* (*, G) */
	u16 vid;		/* L2 only */
	s32 iif;		/* routed: ingress ifindex; L2: bridge ifindex */
	u8 src[16];		/* IPv4 in src[0..3], network order */
	u8 grp[16];		/* IPv4 in grp[0..3]; L2: group MAC in grp[0..5] */
};

#define FDO_MC_LF_DOWN	0x01	/* egress port down: parked, not forgotten */

/* fdo_mc_set() group flags. */
#define FDO_MC_GF_HOST		0x01	/* add the copy-to-CPU listener */
#define FDO_MC_GF_IIF_DOWN	0x02	/* ingress port is down */

struct fdo_mc_listener {
	s32 oif;
	u16 vid;
	u8 ttl_min;		/* routed: forward when TTL > ttl_min (MFC ttls[]) */
	u8 flags;
};

struct fdo_mc_group {
	struct fdo_mc_key key;
	struct fdo_mc_listener l[FDO_MC_MAX_LISTENERS];	/* sorted (oif, vid) */
	u8 n;
	u8 in_use;
	u8 host;		/* explicit copy-to-CPU listener */
	u8 iif_down;
	u16 n_over;		/* L2 members not stored: group stays in software */
	u32 gen;		/* bumped whenever the published chain changes */
};

/* One replication-chain node; oif 0 is the copy to the CPU. */
struct fdo_mc_node {
	s32 oif;
	u16 vid;
	u8 ttl_min;
	u8 last;		/* terminator; every earlier node replicates */
	u8 dmac[6];
};

struct fdo_mc_delta {
	s32 idx;		/* group slot touched, -1 for none */
	u8 changed;		/* the published chain differs */
	u8 sync;		/* an installed chain was retired: INV0 SYNC first */
	u8 n_before;		/* published chain length before / after */
	u8 n_after;
};

struct fdo_mc_table {
	struct fdo_mc_group g[FDO_MC_MAX_GROUPS];
	u32 n_groups;
	u32 refused[FDO_MC_R_NR];
	u32 syncs;
	/*
	 * An incremental join was refused for lack of a group slot, or members
	 * may predate the intake: a group created now could miss a member, so
	 * no new group is created by fdo_mc_join()/fdo_mc_host() until a flush.
	 */
	u8 join_lossy;
};

const char *fdo_mc_reason_name(enum fdo_mc_reason r);
enum fdo_mc_reason fdo_mc_key_admit(const struct fdo_mc_key *k);
bool fdo_mc_dmac(const struct fdo_mc_key *k, u8 mac[6]);
int fdo_mc_chain_build(const struct fdo_mc_group *g, struct fdo_mc_node *out);
enum fdo_mc_reason fdo_mc_mfc_lower(const s32 *vif_ifindex, const u8 *vif_ok,
				    unsigned int parent, const u8 *ttls,
				    int minvif, int maxvif,
				    struct fdo_mc_listener *out,
				    unsigned int *n, s32 *iif);
int fdo_mc_find(const struct fdo_mc_table *t, const struct fdo_mc_key *k);
void fdo_mc_refuse(struct fdo_mc_table *t, const struct fdo_mc_key *k,
		   enum fdo_mc_reason r, struct fdo_mc_delta *d);
enum fdo_mc_reason fdo_mc_set(struct fdo_mc_table *t,
			      const struct fdo_mc_key *k,
			      const struct fdo_mc_listener *l, unsigned int n,
			      unsigned int gflags, struct fdo_mc_delta *d);
void fdo_mc_del(struct fdo_mc_table *t, const struct fdo_mc_key *k,
		struct fdo_mc_delta *d);
enum fdo_mc_reason fdo_mc_join(struct fdo_mc_table *t,
			       const struct fdo_mc_key *k,
			       const struct fdo_mc_listener *l, bool oif_ok,
			       struct fdo_mc_delta *d);
void fdo_mc_leave(struct fdo_mc_table *t, const struct fdo_mc_key *k,
		  s32 oif, u16 vid, struct fdo_mc_delta *d);
enum fdo_mc_reason fdo_mc_host(struct fdo_mc_table *t,
			       const struct fdo_mc_key *k, bool on,
			       struct fdo_mc_delta *d);
unsigned int fdo_mc_port_state(struct fdo_mc_table *t, s32 ifindex,
			       bool down, unsigned int kinds);
unsigned int fdo_mc_port_remove(struct fdo_mc_table *t, s32 ifindex,
				unsigned int kinds);
void fdo_mc_flush(struct fdo_mc_table *t, unsigned int kinds);

#endif /* _FDO_MC_H */
