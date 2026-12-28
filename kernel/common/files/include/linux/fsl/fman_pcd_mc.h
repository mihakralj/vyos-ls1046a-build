/* SPDX-License-Identifier: GPL-2.0 */
/*
 * F-355 (W3-5): routed multicast replication records for the FMan FE-VM
 * external hash (specs/w3-5-multicast-replicate-spec.md).
 *
 * A group is one root record in the ingress port's routed ehash table and
 * a chain of up to FMAN_PCD_MC_MAX_MEMBERS keyless member records taken
 * from the same table's DDR record pool. Nothing lives in MURAM.
 *
 * Root:   header | 50-byte routed key | 04 11 12 21|29 02 | params | ctx ptr
 * Member: header (next = following member, 0 ends) | 41 01 | params | ctx ptr
 *
 * The REPLICATE_PKT (0x02) parameter is the 48-bit first-member address in
 * {rsvd16, hi16, lo32} order, i.e. the big-endian 64-bit image of the
 * address, at an 8-byte-aligned record offset so that a membership change
 * republishes it with one 64-bit store.
 *
 * The encoders below are pure: they write a zeroed record buffer and build
 * unchanged in the kernel and in the host test harness.
 */
#ifndef _FSL_FMAN_PCD_MC_H
#define _FSL_FMAN_PCD_MC_H

#ifdef __KERNEL__
#include <linux/errno.h>
#include <linux/string.h>
#include <linux/types.h>
#include <linux/unaligned.h>
#else
#include <endian.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#ifndef FMAN_PCD_MC_HOST_TYPES
#define FMAN_PCD_MC_HOST_TYPES
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
#endif
static inline void put_unaligned_be16(u16 v, void *p)
{
	v = htobe16(v);
	memcpy(p, &v, sizeof(v));
}

static inline void put_unaligned_be32(u32 v, void *p)
{
	v = htobe32(v);
	memcpy(p, &v, sizeof(v));
}

static inline void put_unaligned_be64(u64 v, void *p)
{
	v = htobe64(v);
	memcpy(p, &v, sizeof(v));
}
#endif

/* ehash record owner for multicast roots (fman_pcd.h F-280 namespace). */
#define FMAN_PCD_FE_OWNER_MC		0x05U

/* Vendor CDX_MC_MAX_LISTENERS. */
#define FMAN_PCD_MC_MAX_MEMBERS		8

/* FE-VM opcodes (vendor fm_ehash.h). */
#define FMAN_PCD_MC_OPC_ENQUEUE_PKT		0x01
#define FMAN_PCD_MC_OPC_REPLICATE_PKT		0x02
#define FMAN_PCD_MC_OPC_UPDATE_ETH_RX_STATS	0x04
#define FMAN_PCD_MC_OPC_STRIP_ETH_HDR		0x11
#define FMAN_PCD_MC_OPC_STRIP_ALL_VLAN		0x12
#define FMAN_PCD_MC_OPC_UPDATE_TTL		0x21
#define FMAN_PCD_MC_OPC_UPDATE_HOPLIMIT		0x29
#define FMAN_PCD_MC_OPC_INSERT_L2_HDR		0x41

#define FMAN_PCD_MC_KEY_OFF		8
#define FMAN_PCD_MC_ROOT_KEY_SIZE	50	/* FMAN_PCD_FE_ROUTED_KEY_SIZE */
/* 8 + ALIGN(50, 4); the opcode area is MAX_OPCODES (16) bytes. */
#define FMAN_PCD_MC_ROOT_OPC_OFF	60
#define FMAN_PCD_MC_ROOT_PARAM_OFF	76
/* 04: stats ptr (4) @76, 12: strip-VLAN (12) @80, 21|29: DSCP (4) @92. */
#define FMAN_PCD_MC_ROOT_REPL_OFF	96
#define FMAN_PCD_MC_ROOT_CTX_PTR_OFF	104
#define FMAN_PCD_MC_MEMBER_OPC_OFF	8
#define FMAN_PCD_MC_MEMBER_PARAM_OFF	24
/* 41: L2 header (20) @24, 01: enqueue (16) @44. */
#define FMAN_PCD_MC_MEMBER_ENQ_OFF	44
#define FMAN_PCD_MC_MEMBER_CTX_PTR_OFF	60
/* Both record kinds fit before the 256-byte statistics area. */
#define FMAN_PCD_MC_REC_USED		112

#define FMAN_PCD_MC_ADDR_MASK		0x0000ffffffffffffULL

struct fman_pcd_mc_member {
	u32 tx_fqid;		/* egress port no-confirm TX FQ */
	u16 eth_type;		/* 0x0800 or 0x86dd, the same on every member */
	u8 dst[6];		/* group MAC */
	u8 src[6];		/* egress interface MAC */
};

/* Record flags: bits [10:6] opcode offset / 4, bits [5:0] param offset / 4. */
static inline u16 fman_pcd_mc_flags(unsigned int opc_off, unsigned int param_off)
{
	return (u16)(((opc_off >> 2) & 0x1f) << 6 | ((param_off >> 2) & 0x3f));
}

/* A 48-bit 8-byte-aligned DDR address the FE-VM can follow; 0 is invalid. */
static inline bool fman_pcd_mc_addr_ok(u64 addr)
{
	return addr && !(addr & 7) && !(addr & ~FMAN_PCD_MC_ADDR_MASK);
}

/* next_entry_hi at +2, next_entry_lo at +4. */
static inline void fman_pcd_mc_set_next(u8 *r, u64 next)
{
	put_unaligned_be16((u16)(next >> 32), r + 2);
	put_unaligned_be32((u32)next, r + 4);
}

/*
 * Refuse what one chain cannot carry: no members, more than the vendor
 * ceiling, a bad FQID, mixed or unknown EtherTypes, or two members on the
 * same egress FQ (the same port with the same framing: duplicate frames).
 */
static inline int fman_pcd_mc_members_check(const struct fman_pcd_mc_member *m,
					    unsigned int n)
{
	unsigned int i, j;

	if (!m || !n || n > FMAN_PCD_MC_MAX_MEMBERS)
		return -EINVAL;
	if (m[0].eth_type != 0x0800 && m[0].eth_type != 0x86dd)
		return -EINVAL;
	for (i = 0; i < n; i++) {
		if (!m[i].tx_fqid || m[i].tx_fqid > 0x00ffffff ||
		    m[i].eth_type != m[0].eth_type)
			return -EINVAL;
		for (j = 0; j < i; j++)
			if (m[j].tx_fqid == m[i].tx_fqid)
				return -EEXIST;
	}
	return 0;
}

/*
 * One member: rebuild the Ethernet header and enqueue to the egress FQ.
 * @r is a zeroed record block, @next the following member (0 ends the
 * chain), @ctx_dma the member's FE context (written after the params as in
 * a unicast record).
 */
static inline int fman_pcd_mc_encode_member(u8 *r,
					    const struct fman_pcd_mc_member *m,
					    u64 next, u64 ctx_dma)
{
	u8 *p = r + FMAN_PCD_MC_MEMBER_PARAM_OFF;
	u8 *e = r + FMAN_PCD_MC_MEMBER_ENQ_OFF;

	if (!r || !m || (next && !fman_pcd_mc_addr_ok(next)) ||
	    !m->tx_fqid || m->tx_fqid > 0x00ffffff ||
	    (m->eth_type != 0x0800 && m->eth_type != 0x86dd))
		return -EINVAL;
	put_unaligned_be16(fman_pcd_mc_flags(FMAN_PCD_MC_MEMBER_OPC_OFF,
					     FMAN_PCD_MC_MEMBER_PARAM_OFF), r);
	fman_pcd_mc_set_next(r, next);
	r[FMAN_PCD_MC_MEMBER_OPC_OFF + 0] = FMAN_PCD_MC_OPC_INSERT_L2_HDR;
	r[FMAN_PCD_MC_MEMBER_OPC_OFF + 1] = FMAN_PCD_MC_OPC_ENQUEUE_PKT;
	/* Vendor create_ethernet_hm(): hdrlen 14, two pad bytes. */
	put_unaligned_be32(0x4000000e, p);
	memcpy(p + 4, m->dst, 6);
	memcpy(p + 10, m->src, 6);
	put_unaligned_be16(m->eth_type, p + 16);
	/* en_ehash_enqueue_param: fragmentation disabled (0xffff), bpid 0. */
	put_unaligned_be16(0xffff, e);
	put_unaligned_be32(m->tx_fqid & 0x00ffffff, e + 4);
	put_unaligned_be64(ctx_dma, r + FMAN_PCD_MC_MEMBER_CTX_PTR_OFF);
	return 0;
}

/*
 * The root: count, strip the Ethernet header (never as opcode 0: it
 * wedges the RX port on 210.10.1), validate/strip VLAN (vid 0: untagged
 * ingress), decrement TTL or hop limit once, replicate. @stats_off is the
 * owned FE statistics scratch block, @first the first member.
 */
static inline int fman_pcd_mc_encode_root(u8 *r, const u8 *key, u16 eth_type,
					  u32 stats_off, u64 first, u64 ctx_dma)
{
	u8 *o = r + FMAN_PCD_MC_ROOT_OPC_OFF;
	u8 *p = r + FMAN_PCD_MC_ROOT_PARAM_OFF;
	u8 l3;

	if (!r || !key || !fman_pcd_mc_addr_ok(first) || !stats_off)
		return -EINVAL;
	if (eth_type == 0x0800)
		l3 = FMAN_PCD_MC_OPC_UPDATE_TTL;
	else if (eth_type == 0x86dd)
		l3 = FMAN_PCD_MC_OPC_UPDATE_HOPLIMIT;
	else
		return -EINVAL;
	/* No 0x3000 stats view: production records never set it (F-189). */
	put_unaligned_be16(fman_pcd_mc_flags(FMAN_PCD_MC_ROOT_OPC_OFF,
					     FMAN_PCD_MC_ROOT_PARAM_OFF), r);
	memcpy(r + FMAN_PCD_MC_KEY_OFF, key, FMAN_PCD_MC_ROOT_KEY_SIZE);
	o[0] = FMAN_PCD_MC_OPC_UPDATE_ETH_RX_STATS;
	o[1] = FMAN_PCD_MC_OPC_STRIP_ETH_HDR;
	o[2] = FMAN_PCD_MC_OPC_STRIP_ALL_VLAN;
	o[3] = l3;
	o[4] = FMAN_PCD_MC_OPC_REPLICATE_PKT;
	put_unaligned_be32(stats_off & 0x00ffffff, p);
	/* en_ehash_strip_all_vlan_hdrs: vid 0, stats word, op_flags VALIDATE. */
	put_unaligned_be32(stats_off & 0x00ffffff, p + 8);
	/* p + 16: zero DSCP/traffic-class word for 0x21/0x29. */
	put_unaligned_be64(first, r + FMAN_PCD_MC_ROOT_REPL_OFF);
	put_unaligned_be64(ctx_dma, r + FMAN_PCD_MC_ROOT_CTX_PTR_OFF);
	return 0;
}

#ifdef __KERNEL__
struct fman;

/*
 * Install a root owned by FMAN_PCD_FE_OWNER_MC/@owner_token in
 * @hw_port_id's routed table (FMAN_PCD_FE_ROUTED_KEY_SIZE key) with a
 * chain of @n members built from the same table's record pool under the
 * FE lock. No MURAM write.
 */
int fman_pcd_fe_mc_root_add(struct fman *fm, u8 hw_port_id, const u8 *key,
			    u8 key_size, const struct fman_pcd_mc_member *m,
			    unsigned int n, u64 owner_token);
/*
 * Point a live root at a new chain with one 64-bit store, INV0 SYNC, then
 * free the old chain; a SYNC timeout quarantines it and poisons the table
 * (freed by the next successful barrier). Delete a root with
 * fman_pcd_fe_flow_del_identified(..., FMAN_PCD_FE_OWNER_MC, token).
 */
int fman_pcd_fe_mc_root_update(struct fman *fm, u8 hw_port_id,
			       const u8 *key, u8 key_size,
			       const struct fman_pcd_mc_member *m,
			       unsigned int n, u64 owner_token);
#endif

#endif /* _FSL_FMAN_PCD_MC_H */
