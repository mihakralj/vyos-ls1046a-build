/* SPDX-License-Identifier: GPL-2.0 */
/*
 * FDO internal API.
 *
 * Forward declarations and module-private function signatures shared
 * between the .c files inside fdo.ko. Anything exposed to userspace
 * lives in include/uapi/linux/fdo/fdo.h instead.
 *
 * See specs/fdo-rewrite-spec.md for the full architecture.
 */
#ifndef _FDO_INTERNAL_H
#define _FDO_INTERNAL_H

#include <linux/types.h>
#include <linux/errno.h>        /* -E2BIG in fdo_intent_add() inline */
#include <linux/xarray.h>       /* fdo_flow_table::gen_by_cookie (A3) */
#include <linux/printk.h>
#include <linux/skbuff.h>
#include <linux/rhashtable.h>
#include <linux/rcupdate.h>
#include <linux/u64_stats_sync.h>
#include <linux/if_ether.h>      /* ETH_ALEN — PR14j L2 header plumbing */
#include <linux/if.h>             /* IFNAMSIZ: X2 natpt request */
#include <linux/in6.h>           /* struct in6_addr in struct fdo_tnl_params */
#include <linux/xarray.h>        /* PR14j cookie indirection table */
#include <linux/fsl/fman_pcd.h>    /* enum fman_pcd_fe_profile (T-M6-2 B3a) */
#include <net/netlink.h>
#include <uapi/linux/fdo/fdo.h>

#define FDO_DRV_NAME            "fdo"
#define FDO_DRV_VERSION_STR     "2.1.0"
#define FDO_DRV_VERSION_MAJOR   2
#define FDO_DRV_VERSION_MINOR   1
#define FDO_DRV_VERSION_PATCH   0

#define fdo_pr_info(fmt, ...)   pr_info(FDO_DRV_NAME ": " fmt, ##__VA_ARGS__)
#define fdo_pr_warn(fmt, ...)   pr_warn(FDO_DRV_NAME ": " fmt, ##__VA_ARGS__)
#define fdo_pr_err(fmt, ...)    pr_err(FDO_DRV_NAME ": " fmt, ##__VA_ARGS__)
#define fdo_pr_dbg(fmt, ...)    pr_debug(FDO_DRV_NAME ": " fmt, ##__VA_ARGS__)

/* ------------------------------------------------------------------------- */
/* fdo_genl.c — generic-netlink family lifecycle and dispatch                 */
/* ------------------------------------------------------------------------- */
int  fdo_genl_register(void);
void fdo_genl_unregister(void);

/*
 * Test-only direct entry points for the kunit suite (PR9 / M1.5).
 *
 * Production callers always reach these via the genl_family small_ops
 * dispatch table — never call them directly. They are exposed here so
 * tests/fdo_test_genl.c can drive the pure-helper logic (skb fill,
 * dump-walker callback, eopnotsupp ratelimited stubs) without standing
 * up a synthetic netlink socket and round-tripping through genl_rcv.
 *
 * struct fdo_flow is forward-declared above; struct fdo_genl_dump_ctx
 * is defined inside fdo_genl.c (the kunit code grabs it through a
 * matching forward declaration so the layout stays single-sourced).
 */
struct sk_buff;
struct genl_info;
struct netlink_callback;
struct fdo_flow;
struct fdo_genl_dump_ctx;

int fdo_genl_get_info_fill(struct sk_buff *skb);
int fdo_genl_fill_one_flow(struct sk_buff *skb, struct fdo_flow *f);
int fdo_genl_dump_one_cb(struct fdo_flow *f, void *arg);
struct nlmsghdr;
struct nlattr;
struct netlink_ext_ack;
int fdo_genl_get_flow_cookie(const struct nlmsghdr *nlh, struct nlattr **attrs,
			     u64 *cookie, struct netlink_ext_ack *extack);
int fdo_genl_eopnotsupp_doit(struct sk_buff *skb, struct genl_info *info);
int fdo_genl_eopnotsupp_dumpit(struct sk_buff *skb,
       struct netlink_callback *cb);

/* ------------------------------------------------------------------------- */
/* fdo_hw.c — hardware-derived information shared with userspace               */
/*                                                                            */
/* PR13 (M2.4) introduced this. The microcode version reported by             */
/* FDO_CMD_GET_INFO is read from the QEF (QorIQ Embedded Firmware)            */
/* blob that U-Boot loads from the SPI "fman-ucode" partition into            */
/* FMan IRAM at boot, and which is also re-published in the device            */
/* tree at /soc/fman@<addr>/fman-firmware/fsl,firmware. See                   */
/* specs/fdo-rewrite-spec.md §12.8 for the rationale (the standard            */
/* NXP 210.x QEF microcode does not implement the spec §12.2 host             */
/* command opcode dispatcher; the version is therefore derived from           */
/* the loaded blob, not from a runtime opcode 0x01).                          */
/* ------------------------------------------------------------------------- */
struct fdo_hw_ucode_version {
        u16 family;          /* "210" in "210.10.1" */
        u8  major;           /* "10"  in "210.10.1" */
        u8  minor;           /* "1"   in "210.10.1" */
        u16 patch;           /* always 0 for stock NXP QEF; reserved for
                              * a hypothetical custom FDO microcode */
        char description[64];/* full QEF description string,
                              * e.g. "Microcode version 210.10.1 for LS1043 r1.0" */
};

struct workqueue_struct;
extern struct workqueue_struct *fdo_ctrl_wq;
extern struct workqueue_struct *fdo_walk_wq;

int  fdo_hw_ucode_get_version(struct fdo_hw_ucode_version *out);
int  fdo_hw_init(void);
void fdo_hw_set_ready(bool ready);
void fdo_hw_exit(void);

/*
 * M1 coarse dataplane mode-switch (control-plane plumbing).
 *
 * fdo_hw_offload_engage()/_disengage() are the fdo.ko-side wrappers the
 * debugfs trigger (and, in M7, the `set interfaces ethernet eth<n> offload fdo` op-mode) calls
 * to flip one FMan RX port between the mainline RSS path (S0) and the AC_CC
 * classifier path (S1).  They forward to the board-exported coarse API
 * fman_pcd_offload_engage()/_disengage() (board patch 0129), guarded by a
 * per-port idempotent "engaged" flag and the PCD instance mutex.  NOT called
 * at module load - ship dormant.  @hw_port_id is the FMan-side hardware RX
 * port id (eth3 = 0x10).
 *
 * Return (engage): 0 on success or if already engaged; -ENODEV if no HW
 * backing (non-DPAA host / PCD bring-up failed); negative errno from the
 * board engage on failure. Disengage returns an error if state is retained.
 */
int  fdo_hw_offload_engage(u8 hw_port_id);
int  fdo_hw_offload_engage_role(u8 hw_port_id, enum fman_pcd_fe_profile profile,
				bool if_engaged, u8 family_mask);
int fdo_hw_offload_role_prepare(u8 hw_port_id,
				enum fman_pcd_fe_profile profile,
				bool if_engaged, u8 *family_mask,
				bool *detached, u64 *policy_seq,
				u64 expected_policy_seq);
int fdo_hw_offload_role_commit(u8 hw_port_id,
			       enum fman_pcd_fe_profile profile,
			       u8 family_mask, u64 policy_seq);
int  fdo_hw_b2_l2_engage(const char *ifname);
int  fdo_hw_b2_l2_record(const char *iifname, const u8 *key,
			 const char *oifname, bool add);
int fdo_hw_offload_disengage(u8 hw_port_id);
int fdo_hw_offload_disengage_admin(u8 hw_port_id);
void fdo_hw_offload_set_family(u8 hw_port_id, u8 family_mask);
unsigned long fdo_hw_get_enq_fe_off(void);
/* T-M6-2 B3a bridge helpers (fdo_hw.c). */
struct net_device *fdo_hw_port_netdev(u8 hw_port_id);	/* rtnl held */
int  fdo_hw_dev_port(struct net_device *dev, u8 *hw_port_id);
int  fdo_hw_oif_fqid_cached(u32 ifindex, u32 *fqid);
int fdo_hw_l2_record(u8 hw_port_id, const u8 *key, u32 fqid, u8 act,
		      u16 vid, u64 fe_token, int out_ifindex, bool add);
void fdo_hw_l2_fq_put(u32 fqid, int out_ifindex);
int fdo_hw_l2_record_hits(u8 hw_port_id, const u8 *key, u64 fe_token,
			   u64 *pkts, u64 *bytes_out);
bool fdo_hw_port_is_l2(u8 hw_port_id);
bool fdo_hw_port_ttl_punt(u8 hw_port_id);	/* takes the PCD lock */
bool fdo_hw_irb_mixed_enabled(void);
void fdo_hw_g4_pause_port(u8 hw_port_id);
void fdo_hw_g4_resume_port(u8 hw_port_id);
int  fdo_hw_g4_detach_port(u8 hw_port_id);
bool fdo_hw_port_has_g4(u8 hw_port_id);
bool fdo_hw_port_wants_g4_udp_restore(u8 hw_port_id);
int  fdo_hw_l2_class_attach(u8 hw_port_id, const u8 macs[][6], u8 mac_cnt);
int  fdo_hw_l2_class_detach(u8 hw_port_id);
u8   fdo_hw_port_family_mask(u8 hw_port_id);
u8   fdo_hw_get_udp_class(u8 hw_port_id);
int  fdo_bridge_port_quiesce(u8 hw_port_id);
int  fdo_bridge_dev_quiesce(u8 hw_port_id, int ifindex);
int  fdo_flow_port_withdraw(u8 hw_port_id, int ifindex);
bool fdo_flow_has_port_orphan(u8 hw_port_id, int ifindex);
bool fdo_flow_policy_admission_fenced(void);

/*
 * CR-012: warms this port's no-confirm egress TX FQ cache. MUST be called
 * only from genuinely safe process context (genl FDO_CMD_ENGAGE handler,
 * debugfs engage write) -- never from fdo_hw_offload_engage() or anything
 * it calls, since that function is also reached from inside the
 * flow-install callback (fdo_hw_port_bind()) while flow_block_lock is
 * held. See its definition in fdo_hw.c for the full lock-order rationale.
 */
void fdo_hw_prewarm_egress_fq(u8 hw_port_id);

/*
 * PR14g-body-1 (M2.5g) - FMan PCD bring-up cache.
 *
 * struct fdo_hw_pcd holds the per-FMan PCD handles that fdo.ko owns
 * for the lifetime of the module: the PCD subsystem handle resolved
 * from DT, a single CC tree (group-count = 1), the per-proto CC nodes
 * that the dispatch layer (PR14g-body-2) populates with exact-match
 * 5-tuple keys, and the upstream KG scheme that chains the
 * silicon's KeyGen hash output into the CC tree's group table.
 *
 * Body-1 brings up exactly one CC node (v4-TCP).  IPv4 UDP, IPv6 TCP,
 * IPv6 UDP land as additional struct fields + bring-up calls in later
 * sub-PRs (M3.x).  The struct is forward-declared opaquely in
 * fdo_internal.h scope - the full definition lives in fdo_hw.c so
 * other TUs cannot inadvertently grow new dependencies on the PCD
 * handle layout.
 *
 * NULL-safe: if DT resolution or PCD probe fails (no fsl,fman node,
 * fman driver not bound, MURAM exhaustion), fdo_hw_pcd_bringup()
 * logs a single warn and returns 0.  fdo_hw_pcd_get() then returns
 * NULL and the body-2 dispatcher falls back to software-only mode
 * (existing fake_hw_id_seq atomic in fdo_flow.c).  This keeps fdo.ko
 * loadable on non-DPAA hosts and on DPAA hosts where the PCD chain
 * has been disabled for diagnostics.
 *
 * Per Q1/Q2/Q3 architectural decisions (approved 2026-05-14):
 *   - hw_flow_id encodes (node_token : 16) | (key_idx : 16) so the
 *     dispatcher can route OP_FLOW_REMOVE / OP_FLOW_QUERY_STATS back
 *     to the right CC node without a side-table lookup.
 *   - node_token is a per-fdo_hw_pcd small-integer ID assigned at
 *     bring-up.  Body-1 uses token 1 for v4-TCP; higher numbers are
 *     reserved for the remaining flow types.  Token 0 is a sentinel
 *     ("no HW backing").
 */
struct fdo_hw_pcd;

/*
 * Bring up the FMan PCD chain.  Idempotent.  Called once from
 * fdo_hw_init() at module load.  Returns 0 on success and on the
 * "no DPAA / no PCD / probe failed" path (in which case fdo_hw_pcd_get()
 * returns NULL and the dispatcher uses the software-only fallback).
 */
int fdo_hw_pcd_bringup(void);

/* Tear down the FMan PCD chain.  Called from fdo_hw_exit(). */
void fdo_hw_pcd_teardown(void);

/*
 * Accessor for the body-2 dispatcher.  Returns NULL if bring-up did not
 * complete (either by failure or because fdo.ko is running on a host
 * without DPAA).  Callers MUST treat NULL as the "software-only mode"
 * signal - it is the expected return on non-DPAA platforms.
 *
 * No lock required on the return pointer: the struct is allocated once
 * at module init and freed once at module exit.  Fields inside it that
 * may mutate at runtime (per-proto handle pointers, etc.) are guarded
 * by the struct's own internal mutex - body-2 uses dedicated accessors
 * that take that lock, not raw field access.
 */
struct fdo_hw_pcd *fdo_hw_pcd_get(void);

/* Fix B: cached FMan handle (fman_bind() at bringup) for the flow_offload
 * FE-VM add/del path; NULL before bringup / after teardown. */
struct fman;
struct fman *fdo_hw_get_fman(void);

#define FDO_SEC_PLCR_ID			2U
#define FDO_SEC_PLCR_DEFAULT_CIR	740000U
#define FDO_SEC_PLCR_DEFAULT_PIR	1060000U
#define FDO_SEC_PLCR_DEFAULT_CBS	32U
#define FDO_SEC_PLCR_DEFAULT_PBS	64U
#define FDO_SEC_PLCR_RATE_MIN		1U
#define FDO_SEC_PLCR_RATE_MAX		14880952U
#define FDO_SEC_PLCR_BURST_MIN		1U
#define FDO_SEC_PLCR_BURST_MAX		2048U

bool fdo_hw_sec_plcr_get(u8 *pp_no);
int  fdo_hw_sec_plcr_set(u32 cir, u32 pir, u32 cbs, u32 pbs);
int  fdo_hw_sec_plcr_get_stats(u32 *green, u32 *yellow, u32 *red, u64 *drops);

/*
 * Phase 4.10 helpers (v1.3 Path A): per-port CC node accessors. The
 * pre-netdev hook (fdo_pcd_install_hook) creates one cc_v4_tcp and
 * one cc_v4_udp empty node per claimed FMan ingress port at boot.
 * fdo_flow_offload.c looks them up by hwport_id when adding/removing
 * per-flow CC keys. Returns NULL if no pipeline is installed for
 * @hwport_id (i.e. the hook didn't claim that port).
 */
struct fman_pcd_cc_node *fdo_hw_pcd_cc_v4_tcp_for_port(u8 hwport_id);
struct fman_pcd_cc_node *fdo_hw_pcd_cc_v4_udp_for_port(u8 hwport_id);

/*
 * fdo_hw_port_bind() - bind the v4-TCP KG scheme to an FMan ingress port.
 *
 * Called from the flow_offload FLOW_BLOCK_BIND path (fdo_flow_offload.c)
 * once we have a netdev and have resolved its FMan port id via the
 * in-tree dpaa_get_fman_port_id() helper (kernel patch 0030).
 *
 * The underlying fman_pcd_kg_bind_port() is single-port-per-scheme on
 * LS1046A silicon: the second call with a different @port_id returns
 * -EBUSY because the KGSE_MV match-vector slot is already claimed. The
 * wrapper here tracks the bound port internally and returns:
 *
 *   0           first bind for this @port_id succeeded
 *   0           idempotent re-bind for an ALREADY-BOUND @port_id (safe
 *               no-op — supports the FLOW_CLS_REPLACE bind path that
 *               may run on the same port multiple times)
 *   -EBUSY      the named pipeline already owns a DIFFERENT port id
 *               (caller decided FDO_HW_DIR_FWD for port X then later
 *               asked to bind port Y as FWD too — semantically wrong;
 *               caller should pick a different direction)
 *   -ENODEV     fdo_hw_pcd_get() returned NULL (no HW backing - same
 *               software-only fallback signal as the rest of fdo_hw)
 *   other -E    propagated from fman_pcd_kg_scheme_create() /
 *               fman_pcd_kg_attach_cc() / fman_pcd_kg_bind_port()
 *
 * PR14v (2026-05-18): replaced the legacy single-scheme bind with a
 * per-port scheme allocator.  LS1046A KGSE_MV is single-port-per-
 * scheme, but multiple schemes may each be attached to the same CC
 * tree.  PR14v allocates one KG scheme per ingress port, attaches
 * each to the shared cc_tree, and binds each to its own port.
 *
 * PR14z5 (2026-05-19): the empirical PR14z4 measurement showed that
 * FMan v3 cannot usefully share a single cc_tree across two KG
 * schemes (binding the second port HALVED forward-direction
 * throughput, 6.83 → 5.24 Gbps).  The architectural fix is to split
 * the classifier into TWO independent pipelines, one per direction.
 * Each pipeline { cc_tree, cc_v4_tcp, scheme } owns exactly one
 * ingress port — FWD = first-arrival (forward direction), REV =
 * second-arrival (reverse direction).  Callers tell us which
 * direction this bind is for via @dir; the pipeline arrays are
 * sized FDO_HW_DIR_NR.
 *
 * Caller should LOG (not fail) on -EBUSY at the BIND callsite so
 * the operator can see "direction mis-assignment, falling back to SW".
 */
enum fdo_hw_dir {
        FDO_HW_DIR_FWD = 0,
        FDO_HW_DIR_REV = 1,
        FDO_HW_DIR_NR  = 2,
};

/*
 * PR14z7 (2026-05-19) — extended signature with @ingress_dev so the
 * implementation can look up the underlying RX `struct fman_port *`
 * via dpaa_get_rx_fman_port() and arm the per-port BMI Rx Frame-Parser
 * Next-Engine register (FMBM_RFPNE, RM 8.7.4) via
 * fman_port_use_kg_hash(port, true). Without that final step the
 * KG scheme is bound to the silicon but post-Parser frames bypass
 * KeyGen entirely and route to the dpaa default RX FQ — defeating
 * the entire HW classifier pipeline (measured at 6.85 Gbps / 70%
 * CPU on M2 baseline; see plans/PR14z7-DESIGN.md §1 for the trace).
 *
 * @ingress_dev may be NULL for unit-test contexts that drive the
 * port_bind path without a live netdev; in that case FMBM_RFPNE is
 * left at its boot-default value and the pipeline is bound-but-inert.
 */
int fdo_hw_port_bind(u8 port_id, enum fdo_hw_dir dir,
                     struct net_device *ingress_dev);

/*
 * PR14z17 (2026-05-22): symmetric un-bind for FLOW_BLOCK_UNBIND.
 *
 * Walks both pipelines; for any pipeline whose bound_pid matches
 * @port_id, ungrafts the kernel-owned KG scheme (patch 0043 RMW
 * restores kgse_mode NIA back to ENQUEUE_KG_DFLT_NIA and clears
 * KGSE_CCBS atomically), destroys the lazily-created cc_v4_tcp
 * node, and resets the pipeline state to unbound.  The
 * per-direction cc_tree is left intact for subsequent bind cycles.
 *
 * Idempotent: returns 0 if @port_id is not currently bound to any
 * pipeline (the common case under nft `delete table` after the
 * matching FLOW_CLS_DESTROYs have already removed all flows).
 */
int fdo_hw_port_unbind(u8 port_id);

/*
 * hw_flow_id helpers (PR14g-body-1).
 *
 * The 32-bit hw_flow_id stored in struct fdo_flow encodes:
 *   bits 31..16   node_token  - which CC node owns this key
 *   bits 15..0    key_idx     - 0-based slot inside the CC node's key table
 *
 * The token half is opaque to fdo_flow.c: only the body-2 dispatcher
 * and removal path interpret it.  Token 0 + idx 0 is reserved for the
 * "software-only fallback" case (no HW backing) - the fake_hw_id_seq
 * atomic in fdo_flow.c uses values 1..U32_MAX which never collide with
 * a real packed (token, idx) because real token is always >= 1.
 *
 * Both helpers are pure functions (no global state).  Inline at the
 * call site once gcc sees them in a single TU; declared here so other
 * TUs (fdo_genl.c dump path, fdo_debugfs.c) can use the unpacker for
 * diagnostic display.
 */
#define FDO_HW_FLOW_ID_TOKEN_NONE       0u
#define FDO_HW_FLOW_ID_TOKEN_V4_TCP     1u
/* Reserved for future bring-up: V4_UDP=2, V6_TCP=3, V6_UDP=4 */

/*
 * Legacy helpers — PR14g body-1.  After PR14j the live insert/remove
 * path no longer encodes hw_flow_id as a packed (token, key_idx) tuple;
 * it returns an opaque xarray cookie (see fdo_hw_cookie_alloc() below).
 * The pack/unpack helpers are kept exported so debugfs and genl
 * pretty-printers that still want to display the legacy form (or that
 * synthesise sentinel ids in kunit) keep building.  Do NOT call them
 * from the runtime fast path.
 */
u32  fdo_priv_pack_hw_flow_id(u16 node_token, u16 key_idx);
void fdo_priv_unpack_hw_flow_id(u32 hw_flow_id,
        u16 *node_token, u16 *key_idx);

/* Still referenced by the bring-up accessor prototypes below (reworked
 * onto the board substrate in a later stage). */
struct fman_pcd_cc_node;
struct fman_pcd_manip;

/*
 * FDO board-substrate per-flow cookie (2026-06-15, updated 2026-07-27).
 *
 * Supersedes the PR14j/PR14x legacy ASK 1.x-flavor MANIP-chain bookkeeping.  The
 * old model owned per-flow fman_pcd_manip handles (RMV_ETHERNET +
 * INSRT_GENERIC + FIELD_UPDATE_IPV4_FORWARD) via the deprecated
 * <linux/fsl/fman_pcd.h> API and cost ~3 HMTD allocations PER FLOW —
 * the source of the 327x `fman_pcd_manip_chain_create(...) failed -12`
 * MURAM-exhaustion blocker.
 *
 * CR-007 (2026-07-27): Fork-A shadow/HM bookkeeping removed. The
 * cc_handle and hm_handle fields, the per-port shadow[] array, nkeys,
 * next_key_id, and cc_installed are all gone. The FE-VM ehash path
 * (Fork-B) manages its own flow keys via fdo_fe_flow_insert/remove()
 * in fdo_flow_offload.c. The cookie now snapshots only the port identity
 * and sink metadata for teardown.
 *
 * fm / port_id are the ingress port's FMan handle and BMI hwport id,
 * snapshotted so teardown can resolve the port without re-looking up
 * the netdev.  sink_ifindex / sink_fqid remain informational snapshots
 * for stats and debugability; they are not dereferenced during teardown.
 *
 * Cookie 0 is reserved as the "no HW backing" sentinel so fdo_flow.c
 * can call fdo_hw_flow_remove() unconditionally on every tear-down.
 * The xarray is initialised with XA_FLAGS_ALLOC1 so the allocator
 * skips 0.
 */
struct fman;

struct fdo_hw_flow_cookie {
        struct fman              *fm;           /* ingress port's FMan */
        u8                        port_id;      /* ingress BMI hwport id */
        int                       sink_ifindex;
        int                       sink_slot;    /* G10: noconf_tx slot index (-1 if unknown) */
        u32                       sink_fqid;
};

/*
 * PR14j cookie-table helpers.  Implemented in fdo_hw.c.  All three
 * are NULL-safe on a NULL fdo_hw_pcd; alloc returns 0 (the sentinel,
 * which fdo_flow.c treats as "no HW backing — use SW fake counter").
 *
 * fdo_hw_cookie_lookup() returns a pointer that is valid until
 * fdo_hw_cookie_free() runs for the same cookie.  Callers must not
 * mutate the returned struct.
 */
u32  fdo_hw_cookie_alloc(struct fdo_hw_pcd *h,
                         const struct fdo_hw_flow_cookie *src);
struct fdo_hw_flow_cookie *
     fdo_hw_cookie_lookup(struct fdo_hw_pcd *h, u32 cookie);
void fdo_hw_cookie_free(struct fdo_hw_pcd *h, u32 cookie);

/*
 * PR14g-body-2 - runtime flow insert / remove dispatcher.
 *
 * struct fdo_flow_key is forward-declared further down in this header
 * (fdo_flow.c section); body-2 only needs the pointer type, not the
 * full layout, so the order here works.
 *
 * Contract for fdo_hw_flow_insert():
 *   return  0           -> non-zero cookie hw_flow_id in *out_hw_id;
 *                          caller stores it in struct fdo_flow.hw_flow_id
 *                          and uses fdo_hw_flow_remove() at teardown
 *           -ENODEV     -> no HW backing for this protocol/netdev (no DPAA,
 *                          PCD bring-up failed, or @oif is not a dpaa port);
 *                          caller MUST fall back to the SW-only fake_hw_id
 *                          atomic so the flow still appears in the SW table
 *           -EOPNOTSUPP -> protocol path not implemented yet (body-2 ships
 *                          v4-TCP only; v4-UDP / v6-TCP / v6-UDP land later);
 *                          caller falls back identically to -ENODEV
 *           other -E    -> hard failure (MURAM exhaustion, key table full,
 *                          mask/size mismatch); caller MUST fail the insert
 *                          rather than silently fall back, so userspace
 *                          observes the error
 *
 * fdo_hw_flow_remove() is NULL-safe when @hw_flow_id is 0
 * (SW-only fallback / no HW backing) and returns 0 in that case so
 * callers can call it unconditionally on every flow tear-down without
 * inspecting the id first.
 *
 * fdo_hw_flow_query_stats() returns -EOPNOTSUPP at body-2; per-key
 * MURAM counters land in M3 with the bulk OP_FLOW_DUMP_STATS poller.
 */
struct fdo_flow_key;

/*
 * T-M6-A4 preflight: validate every resource class the current flow requires
 * WITHOUT allocating a cookie, writing MURAM/DDR, or changing an FQ. Returns
 * 0 if the subsequent fdo_hw_flow_insert can be attempted; -EOPNOTSUPP /
 * -ENODEV / -EAGAIN / -ENOSPC otherwise so the caller can fail to software
 * before any partial programming. The check is advisory against races; the
 * real insert still validates and rolls back every acquisition.
 */
int  fdo_hw_flow_preflight(const struct fdo_flow_key *key,
                           u32 oif, u32 action_flags,
                           enum fdo_hw_dir dir);
int  fdo_hw_flow_family_ok(u8 hw_port_id, const struct fdo_flow_key *key);
int fdo_hw_flow_policy_snapshot(u64 *seq);
bool fdo_hw_flow_policy_current(const struct fdo_flow_key *key);
/* Successful begin holds the PCD mutex and an FDO module reference. */
int fdo_hw_flow_publish_begin(const struct fdo_flow_key *key, unsigned long enq_off,
			      struct fdo_hw_pcd **guard, struct fman **fm);
bool fdo_hw_tx_fqid_live_locked(struct fdo_hw_pcd *guard, u32 tx_fqid);
void fdo_hw_flow_publish_end(struct fdo_hw_pcd *guard);
/* Shared mutex serializing nat44/nat66/ipv6_hw_frag sysfs kill-switch writers. */
extern struct mutex fdo_killswitch_mutex;
/* NAT offload gates: IPv4 is shipping/default-on; NAT66 is experiment/default-off. */
bool fdo_hw_nat44_offload_armed(void);
bool fdo_hw_nat66_offload_armed(void);
/*
 * Offload granularity: per-port state is only (engaged, family mask). VLAN,
 * PPPoE and bridge offload are automatic capabilities of an engaged port, with
 * global kill-switch module params (vlan_offload, pppoe_offload) -- no per-port
 * arm bits. *_armed_port() is the authoritative per-ingress-port gate at
 * preflight/insert (kill switch AND port engaged); the port-agnostic variants
 * serve callers with no ingress port in hand (capability advertise, intent-lower
 * pre-check, bridge observer log).
 */
bool fdo_hw_is_ready(void);
bool fdo_hw_vlan_offload_armed_port(u8 hw_port_id);
bool fdo_hw_bridge_vlan_armed_port(u8 hw_port_id);
bool fdo_vlan_push_only_enabled(void);
bool fdo_hw_vlan_offload_armed(void);
bool fdo_hw_bridge_offload_armed(void);
bool fdo_hw_pppoe_offload_armed(void);
bool fdo_hw_pppoe_offload_armed_port(u8 hw_port_id);
int  fdo_flow_vlan_flush(void);
int  fdo_flow_pppoe_flush_sync(void);
int  fdo_flow_nat44_flush(void);
int  fdo_flow_nat66_flush(void);
int  fdo_bridge_vlan_flush(void);
int  fdo_bridge_flush_all(void);
void fdo_bridge_vlan_pause(void);
void fdo_bridge_vlan_resume(void);
void fdo_flow_pppoe_flush(void);
void fdo_flow_fdb_change(const u8 *addr, int ifindex);
int  fdo_vlan_cc_teardown_port(u8 port_id);
int  fdo_vlan_cc_agg_stats(u8 port_id, u64 *packets, u64 *bytes);
/* Legacy exported re-engage helper; no in-tree callers. */
int  fdo_hw_fe_reengage(u8 hw_port_id);
int  fdo_hw_flow_insert(const struct fdo_flow_key *key,
        u32 oif, u32 action_flags,
        enum fdo_hw_dir dir,
        u32 *out_hw_id);
int  fdo_hw_flow_remove(u32 hw_flow_id);
int  fdo_hw_flow_get_sink_fqid(u32 hw_flow_id, u32 *fqid);
int  fdo_hw_flow_query_stats(u32 hw_flow_id, u64 *packets, u64 *bytes);
int  fdo_hw_egress_ceetm_event(struct net_device *dev, int ev, u32 fqid);
bool fdo_hw_dev_has_soft_qdisc(u32 ifindex);
bool fdo_hw_set_dev_soft_qdisc(u32 ifindex, bool soft);
void fdo_hw_soft_qdisc_scan(bool begin);	/* rtnl held */

/* ------------------------------------------------------------------------- */
/* fdo_genl_attr.c — nla_policy tables shared across nested attribute sets    */
/* ------------------------------------------------------------------------- */
extern const struct nla_policy fdo_top_policy[];
extern const struct nla_policy fdo_fallback_policy[];
extern const struct nla_policy fdo_info_policy[];
extern const struct nla_policy fdo_muram_policy[];
extern const struct nla_policy fdo_flow_policy[];
extern const struct nla_policy fdo_sa_policy[];
extern const struct nla_policy fdo_event_policy[];
extern const struct nla_policy fdo_policer_policy[];
extern const struct nla_policy fdo_no_attr_policy[];
extern const struct nla_policy fdo_get_flow_op_policy[];
extern const struct nla_policy fdo_set_policer_op_policy[];
extern const struct nla_policy fdo_engage_op_policy[];
extern const struct nla_policy fdo_disengage_op_policy[];
extern const struct nla_policy fdo_port_stats_policy[];
extern const struct nla_policy fdo_get_port_stats_op_policy[];

/* ------------------------------------------------------------------------- */
/* fdo_flow.c — software flow table (rhashtable + RCU)                        */
/* ------------------------------------------------------------------------- */

/*
 * Flow-table entry. The key is what makes a flow unique on the wire
 * (5-tuple for L4, 3-tuple for multicast, ifindex+dmac for bridge).
 * The action is what the hardware should do once the flow matches.
 *
 * `cookie` is the opaque ID the upper layer uses to refer to this
 * flow. For nf_flow_table the cookie is the `unsigned long` the
 * core hands us in `flow_offload->priv`. For genl-driven test
 * insertions (PR7 kunit harness) it's an arbitrary u64 the caller
 * chose.
 *
 * `hw_flow_id` is what the 210 microcode returns from the
 * INSERT_V4_TCP / INSERT_V6_* / INSERT_BRIDGE responses. PR7 fakes
 * it with an atomic counter (no hardware yet); PR14 replaces the
 * fake with the real hostcmd response value.
 *
 * `stats` is a per-flow byte/packet counter pair guarded by a
 * u64_stats_sync seqcount. The 1Hz dump-stats poller (PR15h) updates
 * it from the bulk OP_FLOW_DUMP_STATS response.
 *
 * Lifetime: allocated with kzalloc(GFP_KERNEL), freed via call_rcu()
 * once the rhashtable removal walk completes. NEVER kfree() directly
 * after a remove — readers in an RCU read-side critical section may
 * still hold a pointer.
 */

#define FDO_FLOW_L3_IPV4    0
#define FDO_FLOW_L3_IPV6    1
#define FDO_FLOW_NH_IPV4    (FDO_FLOW_L3_IPV4 + 1)
#define FDO_FLOW_NH_IPV6    (FDO_FLOW_L3_IPV6 + 1)

struct fdo_flow_stats {
struct u64_stats_sync syncp;
u64 packets;
u64 bytes;
u64 last_seen_ns;
};

struct fdo_pppoe_info {
	u16 sid;			/* host order */
	u16 vid;			/* session VLAN, 0 = untagged */
	int ifindex;			/* physical session port */
	int session_ifindex;		/* PPP netdevice */
	u8 peer_mac[ETH_ALEN];
	u8 src_mac[ETH_ALEN];
};

struct fdo_flow_key {
u8  l3_proto;       /* FDO_FLOW_L3_IPV4 / FDO_FLOW_L3_IPV6 */
u8  l4_proto;       /* IPPROTO_TCP / IPPROTO_UDP / 0 for bridge */
__be16 sport;
__be16 dport;
u32 iif;
u16 vlan_id;
/*
 * F-163 (2026-08-05): ingress FMan hwport id, set by
 * fdo_flow_offload_replace() from fdo_dpaa_get_fman_port_id(ingress_dev).
 * Not part of the 5-tuple, but kept inside the key (like next_hop_mac/
 * egress_mac above) so it survives into the stored fdo_flow and is
 * available, unchanged, at DESTROY time for the symmetric FE-VM ehash
 * delete. Prepended as byte 0 of the FE-VM ehash key by fdo_fe_build_key()/
 * _v6() -- see FDO_FE_KEY_SIZE comment.
 */
u8  port_id;
u8  table_idx;      /* G4 multi-table dispatch: 0 = primary, 1..3 = class */
u8  src_ip[16];     /* v4 packs into first 4, last 12 zero */
u8  dst_ip[16];

/*
 * PR14j (M2.5j) - L2 header for the OH-port MANIP_INSRT_GENERIC
 * silicon template.  Populated by fdo_flow_offload.c via
 * neigh_lookup() against @dst_ip on the egress netdev.  Read once
 * inside fdo_hw_flow_insert_v4_tcp() to build the per-flow
 * fman_pcd_manip_params.insrt_generic.hdr[] byte array; not used
 * at lookup time, but kept inside the key (and therefore the
 * rhashtable hash inputs) so a subsequent neighbour change forces
 * the flow to be re-inserted rather than silently routing to a
 * stale MAC.  Zero-initialised by fdo_parse_match_v4(); if either
 * MAC is all-zero when fdo_hw_flow_insert() runs, the dispatcher
 * returns -EAGAIN so the upper layer keeps the flow in SW until
 * the neighbour resolves.
 */
u8  next_hop_mac[ETH_ALEN]; /* dst MAC the OH chain pushes */
u8  egress_mac[ETH_ALEN];   /* src MAC = peer port's own MAC */

/*
 * T-M6-7.0: translated NAT/PAT tuple carried with the stored flow so
 * DESTROY/pending/neighbour rebuilds preserve the exact action intent.
 * These fields are NOT part of the FE comparison key (which remains the
 * original 46-byte ingress tuple); T-M6-7.1 consumes them only as rewrite
 * parameters in the FE opcode chain. fdo_flow_rht_params hashes by cookie,
 * so widening this struct does not perturb flow lookup.
 */
u8     nat_flags; /* FDO_NATF_* bits from <uapi/linux/fdo/fdo.h> */
	u8     nat_src_ip[16];
	u8     nat_dst_ip[16];
	__be16 nat_sport;
	__be16 nat_dport;

	/*
	 * T-M6-8: VLAN pop/push edit carried with the stored flow so
	 * DESTROY/pending/neighbour rebuilds preserve the exact action intent.
	 * NOT part of the FE comparison key (VLAN TCI is excluded from the key
	 * per fman-keygen-flow-key-spec §4.4); consumed only as FE opcode params
	 * by the F-233 emitter. Single 802.1Q tag: vlan_push_tci is the
	 * 16-bit TCI (PCP<<13 | DEI<<12 | VID) to insert; vlan_push_tpid is the
	 * outer EtherType (0x8100). vlan_edit_flags gates each op.
	 */
	u8     vlan_edit_flags;
#define FDO_VLANF_POP	BIT(0)	/* strip all ingress VLAN tags */
#define FDO_VLANF_PUSH	BIT(1)	/* insert one egress 802.1Q tag */
#define FDO_VLANF_PPPOE_STRIP	BIT(2)	/* T-M6-SP4: strip the ingress PPPoE session hdr */
#define FDO_VLANF_PPPOE_INSERT	BIT(3)	/* T-M6-SP4: insert the egress PPPoE session hdr */
#define FDO_VLANF_PUSH2	BIT(4)	/* W3-2: 2-tag QinQ push (outer S-tag in tci2/tpid2) */
/* Bits forwarded verbatim to fman_pcd_fe_flow_action.vlan_flags (never
 * alias FMAN_PCD_VLANF_BRIDGE at bit 4). */
#define FDO_VLANF_HW_MASK \
	(FDO_VLANF_POP | FDO_VLANF_PUSH | FDO_VLANF_PPPOE_STRIP | FDO_VLANF_PPPOE_INSERT)
	__be16 vlan_push_tci;
	__be16 vlan_push_tpid;
	__be16 vlan_push_tci2;		/* W3-2: outer S-tag TCI (0 = single-tag) */
	__be16 vlan_push_tpid2;		/* W3-2: outer S-tag TPID (0 = single-tag) */
	/*
	 * T-M6-8 (2026-08-25): the ingress VID to hand the STRIP_ALL_VLAN
	 * opcode. The vendor insert_remove_vlan_hm() writes the real ingress
	 * VID into en_ehash_strip_all_vlan_hdrs.vlan_id[0] (outer-first, be16)
	 * and leaves op_flags=0 (VALIDATE) for a routed tagged POP; only bridge
	 * flows with no tag set OP_SKIP_VLAN_VALIDATE. FDO previously emitted a
	 * zero VID + SKIP, which left the 0x12 strip's parse geometry
	 * inconsistent and silently dropped bulk POP frames on silicon. Sourced
	 * from the ingress VLAN vif (vlan_dev_vlan_id) since the flowtable POP
	 * action carries no VID. Host order 1..4094; 0 = no ingress tag.
	 * F-259: also bytes [46..47] of the FE comparison key (the outer VID
	 * KeyGen extracts from the wire), so a tagged flow's record can only
	 * match frames carrying that tag.
	 */
	u16    vlan_ingress_vid;
	/*
	 * F-259: ingress PPPoE session ID, host order; 0 = not PPPoE. Bytes
	 * [48..49] of the FE comparison key. Always 0 while the T-M6-SP4
	 * guard refuses PPPoE flows.
	 */
	u16    pppoe_sid;
	/*
	 * T-M6-SP4: egress PPPoE session for a LAN->PPPoE flow
	 * (FLOW_ACTION_PPPOE_PUSH), host order. NOT part of the FE key; consumed
	 * as the INSERT_PPPoE_HDR param (F-261).
	 */
	u16    pppoe_push_sid;
	/*
	 * F-262: flowtable route MTU of this direction when it is below the
	 * ingress port MTU (e.g. LAN 1500 -> PPPoE 1492), else 0. Non-zero
	 * asks the record for the vendor PREEMPTIVE_CHECKS + fragmentation
	 * context; NOT part of the FE key.
	 */
	u16    egress_mtu;
	/*
	 * A14 (2026-10-20): the resolved next hop this flow's next_hop_mac
	 * came from — the gateway (or NAT-reply peer), not the 5-tuple dst —
	 * and the netdev whose neighbour table holds it (the VLAN vif for a
	 * PUSH flow). The neighbour-change rebuild matches on these. nh_ifindex
	 * 0 = not neighbour-derived (PPPoE encap peer MAC); NOT part of the
	 * FE key.
	 */
	u8     nh_ip[16];
	u32    nh_ifindex;
	u8     nh_family; /* 0 -> l3_proto; FDO_FLOW_NH_* when xfrm_id != 0 */
	/* T1(b): physical egress DPAA ifindex (resolved while VLAN vif is still
	 * listed) so NETDEV_UNREGISTER withdrawal catches VLAN-egress flows even
	 * after vlan_device_event() unlists the vif. Software-only, not in FE key. */
	u32    oif_phys_ifindex;
	/* Physical DPAA ingress ifindex + optional logical/bridge uppers and
	 * active ingress bond sibling DPAA port IDs (software-only, not in FE key). */
	u32    phys_iif;
	u32    logical_iif;
	u32    br_iif;
	u32    br_oif;
#define FDO_MAX_BOND_PEERS 4
	u8     n_bond_peers;
	u8     bond_peer_pids[FDO_MAX_BOND_PEERS];
	u8     bond_peer_tidx[FDO_MAX_BOND_PEERS];
	u32    bond_peer_iifs[FDO_MAX_BOND_PEERS];
	/* Software-only session snapshot for REPLACE and neighbour replay. */
	struct fdo_pppoe_info pppoe_session;
	u64    pppoe_session_epoch;
	/* Software-only family policy snapshot; never serialized into the FE key. */
	u64    family_policy_seq;
	/* G10 Phase 2: conntrack mark / HTB classid for CEETM multi-class egress
	 * steering; software-only metadata, never serialized into the FE key. */
	u32    ceetm_classid;
	/* The IPsec SA this flow goes through, 0: none. Software-only. A record for
	 * such a flow must never name the port's own queue: that sends cleartext. */
	u64    xfrm_id;
	/* W1-5: inbound IPsec SA this flow came through (installed in O/H 0x05's
	 * table keyed by in_xfrm_tag), 0: none. xfrm_policy_epoch fences all flows
	 * (plain, outbound, inbound) against XFRM_POLICY_FWD changes. */
	u64    in_xfrm_id;
	u64    xfrm_policy_epoch;
	u16    in_xfrm_tag;
	/* W3-3: approved 6in4/4in6 encap (software state, not FE key bytes).
	 * tnl_type is the F-358 INSERT_L3_HDR type: 1 = 4o6, 2 = 6o4, 0 = none.
	 * tnl_ifindex is the sit/ip6tnl netdev, tnl_remote the outer
	 * destination (FDO_FLOW_L3_* tnl_outer_l3), for revocation. */
	u8     tnl_type;
	u8     tnl_hdr_len;
	u8     tnl_outer_l3;
	u8     tnl_hdr[40];	/* FDO_TNL_V6_HDR_LEN */
	u32    tnl_ifindex;
	u8     tnl_remote[16];
} __packed;

/*
 * A14: does a stored flow follow the neighbour (@l3_proto, @ifindex, @ip)?
 * Pure predicate so KUnit can pin it without hardware.
 */
static inline u8 fdo_flow_key_nh_family(const struct fdo_flow_key *k)
{
	return k->nh_family ? (u8)(k->nh_family - 1) : k->l3_proto;
}

static inline bool fdo_flow_key_follows_neigh(const struct fdo_flow_key *k,
					      u32 oif, u8 l3_proto, int ifindex,
					      const u8 *ip, unsigned int addr_len)
{
	if (fdo_flow_key_nh_family(k) != l3_proto)
		return false;
	if (k->vlan_edit_flags & FDO_VLANF_PPPOE_INSERT)
		return false;
	if (k->nh_ifindex)
		return k->nh_ifindex == (u32)ifindex &&
		       !memcmp(k->nh_ip, ip, addr_len);
	return oif == (u32)ifindex && !memcmp(k->dst_ip, ip, addr_len);
}

/* ------------------------------------------------------------------------- */
/* Canonical flow intent (T-M6-A1, 2026-08-18).                               */
/*                                                                            */
/* The single typed description of what a REPLACE asks the hardware to do.    */
/* It is the source of truth that fdo_parse_action() produces and that        */
/* fdo_intent_lower() lowers to the legacy (oif, action_flags) representation */
/* the insert/pending/neigh paths still consume. Introducing it now (before   */
/* NAT/VLAN/IPsec) gives every later M6 feature ONE place to add a typed      */
/* action and ONE compiler (fdo_intent_lower / the future FE action compiler) */
/* instead of ad-hoc action_flags bits.                                       */
/*                                                                            */
/* A1 CONTRACT: for the plain IPv4-unicast flow (REDIRECT, plus the kernel's  */
/* mandatory ETH-type MANGLE L2 rewrite that INSERT_L2_HDR already performs)  */
/* the lowering MUST reproduce the exact pre-A1 values — oif = egress ifindex */
/* and action_flags = 0 — so the stored fdo_flow and the FE record are        */
/* byte-for-byte identical. The ehash key bytes come solely from the match    */
/* (fdo_fe_build_key), which A1 does not touch.                               */
/* ------------------------------------------------------------------------- */
enum fdo_action_type {
	FDO_ACTION_REDIRECT    = 0, /* forward to egress netdev (oif) */
	FDO_ACTION_L2_REWRITE  = 1, /* next-hop L2 rewrite (ETH MANGLE) */
	FDO_ACTION_TTL_DEC     = 2, /* decrement IPv4 TTL / IPv6 hop-limit */
	/*
	 * T-M6-7.0 (NAT/PAT parse + carry). The kernel expresses NAT as
	 * FLOW_ACTION_MANGLE of L3/L4 header bytes; fdo_parse_action() decodes
	 * those into these typed actions and reads the translated values from
	 * the conntrack reply tuple. fdo_intent_lower() carries them into the
	 * flow key but STILL returns -EOPNOTSUPP (the FE-VM NAT opcode compiler
	 * is T-M6-7.1), so NAT flows keep falling back to the software fastpath
	 * until the hardware rewrite is proven. No datapath change vs. today.
	 */
	FDO_ACTION_NAT_SRC     = 3, /* rewrite IPv4/IPv6 source address */
	FDO_ACTION_NAT_DST     = 4, /* rewrite IPv4/IPv6 destination address */
	FDO_ACTION_NAPT_SPORT  = 5, /* rewrite L4 source port */
	FDO_ACTION_NAPT_DPORT  = 6, /* rewrite L4 destination port */
	/*
	 * T-M6-8 (VLAN pop/push). The kernel flowtable expresses VLAN edits as
	 * FLOW_ACTION_VLAN_POP (no fields) and FLOW_ACTION_VLAN_PUSH
	 * ({vid, proto, prio}); translation arrives as POP+PUSH. fdo_parse_action
	 * decodes those into these typed actions. fdo_intent_lower carries them
	 * into the flow key but returns -EOPNOTSUPP unless the VLAN gate is armed
	 * (the FE-VM emitter is F-233 and default-off until S0-S4 pass), so
	 * VLAN flows fail closed to software. Single 802.1Q tag only; 802.1ad and
	 * stacked tags are rejected at parse.
	 */
	FDO_ACTION_VLAN_POP    = 7, /* strip ingress 802.1Q tag(s) */
	FDO_ACTION_VLAN_PUSH   = 8, /* insert one egress 802.1Q tag */
};

/*
 * T-M6-8: raised 8 -> 16 so a composed VLAN+NAT flow fits. The kernel routed
 * emission for such a flow is eth_src(MANGLE x2) + eth_dst(MANGLE x2) [each ->
 * one FDO_ACTION_L2_REWRITE] + VLAN_POP + VLAN_PUSH + SNAT + DNAT + SPORT +
 * DPORT + CSUM + REDIRECT + implicit TTL_DEC ~= 13 typed actions. 16 matches
 * the FE record's MAX_OPCODES ceiling. Overflow still fails closed (-E2BIG).
 */
#define FDO_INTENT_MAX_ACTIONS 16

struct fdo_flow_action_ent {
	enum fdo_action_type type;
	u32 oif;   /* valid for FDO_ACTION_REDIRECT */
	/*
	 * Translated value for the NAT actions (network byte order):
	 *  - FDO_ACTION_NAT_SRC/DST      -> addr[] (4 bytes v4 / 16 bytes v6)
	 *  - FDO_ACTION_NAPT_SPORT/DPORT -> port
	 * Zero for REDIRECT/L2_REWRITE/TTL_DEC.
	 */
	union {
		u8     addr[16];
		__be16 port;
		/*
		 * T-M6-8: VLAN push tag. vid is host order (0-4095), tpid is the
		 * __be16 EtherType (must be ETH_P_8021Q), prio is host order PCP
		 * (0 from the flowtable path). POP carries no value.
		 */
		struct {
			u16    vid;
			__be16 tpid;
			u8     prio;
		} vlan;
	} nat;
};

struct fdo_flow_intent {
	const struct fdo_flow_key  *match;   /* borrowed; not owned */
	struct fdo_flow_action_ent  actions[FDO_INTENT_MAX_ACTIONS];
	u8  n_actions;
	u64 owner;        /* kernel flow cookie that owns this intent */
	u32 generation;   /* A3 hook: bumped per REPLACE; 0 until A3 lands */
};

static inline int fdo_intent_add(struct fdo_flow_intent *in,
				 enum fdo_action_type type, u32 oif)
{
	if (in->n_actions >= FDO_INTENT_MAX_ACTIONS)
		return -E2BIG;
	in->actions[in->n_actions].type = type;
	in->actions[in->n_actions].oif  = oif;
	memset(&in->actions[in->n_actions].nat, 0,
	       sizeof(in->actions[in->n_actions].nat));
	in->n_actions++;
	return 0;
}

/*
 * T-M6-7.0: add a NAT/PAT action carrying its translated value.
 * @addr (network byte order) is used for FDO_ACTION_NAT_SRC/DST (@addr_len is
 * 4 for IPv4, 16 for IPv6); @port for FDO_ACTION_NAPT_SPORT/DPORT. The other
 * field is left zero.
 */
static inline int fdo_intent_add_nat(struct fdo_flow_intent *in,
				     enum fdo_action_type type,
				     const u8 *addr, u8 addr_len, __be16 port)
{
	struct fdo_flow_action_ent *e;

	if (in->n_actions >= FDO_INTENT_MAX_ACTIONS)
		return -E2BIG;
	e = &in->actions[in->n_actions];
	e->type = type;
	e->oif = 0;
	memset(&e->nat, 0, sizeof(e->nat));
	if (type == FDO_ACTION_NAT_SRC || type == FDO_ACTION_NAT_DST) {
		if (addr_len != 4 && addr_len != 16)
			return -EINVAL;
		memcpy(e->nat.addr, addr, addr_len);
	} else if (type == FDO_ACTION_NAPT_SPORT ||
		   type == FDO_ACTION_NAPT_DPORT) {
		e->nat.port = port;
	} else {
		return -EINVAL;
	}
	in->n_actions++;
	return 0;
}

/*
 * T-M6-8: add a VLAN pop or push action. For FDO_ACTION_VLAN_PUSH, @vid is the
 * host-order VLAN id, @tpid the __be16 EtherType (ETH_P_8021Q), @prio the PCP.
 * For FDO_ACTION_VLAN_POP all value args are ignored.
 */
static inline int fdo_intent_add_vlan(struct fdo_flow_intent *in,
				      enum fdo_action_type type,
				      u16 vid, __be16 tpid, u8 prio)
{
	struct fdo_flow_action_ent *e;

	if (in->n_actions >= FDO_INTENT_MAX_ACTIONS)
		return -E2BIG;
	if (type != FDO_ACTION_VLAN_POP && type != FDO_ACTION_VLAN_PUSH)
		return -EINVAL;
	e = &in->actions[in->n_actions];
	e->type = type;
	e->oif = 0;
	memset(&e->nat, 0, sizeof(e->nat));
	if (type == FDO_ACTION_VLAN_PUSH) {
		e->nat.vlan.vid  = vid;
		e->nat.vlan.tpid = tpid;
		e->nat.vlan.prio = prio;
	}
	in->n_actions++;
	return 0;
}

/*
 * Lower a canonical intent to the legacy (oif, action_flags) pair the rest of
 * the insert path consumes. Kept as the single translation point so the FE
 * action compiler can later replace the body without touching call sites.
 * Returns 0 on success; -EOPNOTSUPP if the intent has no egress.
 */
int fdo_intent_lower(const struct fdo_flow_intent *in,
		     u32 *out_oif, u32 *out_action_flags);

struct fdo_flow {
struct rhash_head node;
struct rcu_head rcu;
u64 cookie;
u64 fe_token;
struct fdo_flow_key key;
u32 hw_flow_id;
u32 oif;
u32 action_flags;
/*
 * PR14z5: which silicon pipeline (FWD or REV) owns this flow's
 * CC slot.  Snapshotted at insert time so the remove path (which
 * only has the cookie / hw_flow_id) can route teardown to the
 * correct cc_tree without re-deriving direction from oif.
 */
u8  dir;
/*
 * True iff fdo_hw_flow_insert() actually programmed silicon for this
 * flow, i.e. @hw_flow_id is a real xarray cookie from
 * fdo_hw_cookie_alloc() rather than a software-only counter value.
 *
 * This exists because @hw_flow_id ALONE CANNOT ANSWER THAT QUESTION.
 * Two producers share its numeric space and both start at 1 and
 * increment densely: xa_alloc(..., XA_LIMIT(1, U32_MAX), ...) for real
 * HW cookies, and atomic_inc_return(&t->fake_hw_id_seq) for SW-only
 * fallbacks. The first flow of each class therefore collides, and
 * fdo_hw_flow_remove() resolves whatever it is given as an xarray
 * cookie — so a SW-fallback teardown used to free an unrelated real
 * flow's CC slot and HM next-hop reference while that flow stayed in
 * this table believing it was still offloaded.
 *
 * Set once at insert, never mutated, so it is safe to read under
 * rcu_read_lock() alongside @hw_flow_id.
 */
bool hw_backed;
bool destroy_warned; /* warn once per retained unsettled DESTROY */
int hw_fallback_rc; /* -ENODEV / -EOPNOTSUPP when !hw_backed; immutable */
u16 v6frag_slot; /* held IPv6 fragment-ID pair slot + 1, 0 = none (fdo_flow.c); immutable */
/*
 * T-M6-A3: the ownership generation this flow was published under. Set once
 * at insert, immutable, read under rcu_read_lock alongside hw_flow_id. A
 * DESTROY/worker carrying an older generation must not act on this flow.
 */
u64 generation;
u64 first_seen_ns; /* host ktime_get_ns() at flow insert; immutable */
struct fdo_flow_stats stats;
/*
 * T-M8-3: baseline of the silicon FE ehash record's cumulative
 * packet/byte counters as of the previous FLOW_CLS_STATS poll. The
 * hardware totals are absolute; the nft flowtable's flow_stats_update()
 * ACCUMULATES, so fdo_flow_offload_stats() must report the delta since
 * this baseline (mirrors sfc/cxgb4/enetc old_* pattern) and then advance
 * it. Guarded by stats.syncp. A record belongs to one flow (one fe_token),
 * so its counters never reset under this flow; a read below the baseline
 * is an older value (F-315 cache) and leaves the baseline unchanged.
 * Distinct from stats.packets/bytes, which hold the ABSOLUTE total that
 * dump-flows/get-flow report.
 */
u64 hw_reported_packets;
u64 hw_reported_bytes;
u64 primary_reported_packets;
u64 primary_reported_bytes;
u64 bond_peer_reported_packets[FDO_MAX_BOND_PEERS];
u64 bond_peer_reported_bytes[FDO_MAX_BOND_PEERS];
/*
 * F-315 stats cache: silicon counters written by the once-a-second batched
 * scan (fdo_flow_offload.c, fman_pcd_fe_stats_scan) and read by
 * FLOW_CLS_STATS while hw_scan_jiffies is fresh. hw_scan_jiffies is stored
 * last with release semantics; 0 = never scanned.
 */
u64 hw_scan_packets;
u64 hw_scan_bytes;
unsigned long hw_scan_jiffies;
};

/*
 * Per-fman software flow table. The current scaffold has exactly ONE
 * global table because PR7 has no concept of a per-fman device — that
 * layering arrives with the dpaa platform-driver work in M2. The
 * struct is parameterised on a `tag` string so when M2 grows multi-
 * fman support we can clone the table per fman without touching the
 * core lookup/insert code.
 */
/*
 * Per-cookie ownership generation registry (T-M6-A3, 2026-08-18).
 *
 * The flow lifecycle keys everything on `cookie`, an unsigned-long slab
 * pointer to the kernel's flow_offload_tuple that is RECYCLED across a
 * DESTROY->REPLACE boundary. Without an ownership stamp, a late DESTROY, a
 * stale neighbour-rebuild worker, or a duplicate pending replay can act on a
 * cookie that now belongs to a NEWER flow — deleting or resurrecting the wrong
 * flow (CR-004), or leaving an orphan silicon record if a DESTROY races the
 * post-publish FE install (a MURAM-leak class).
 *
 * A boot-unique generation plus a tombstone protects these operations:
 *  - REPLACE claims a new generation and clears any tombstone.
 *  - The generation is checked immediately before the rhashtable publish; a
 *    superseded REPLACE rolls back its own HW and does not publish.
 *  - DESTROY snapshots and tombstones the generation atomically; conditional
 *    release cannot erase a newer claim.
 *  - Workers (neigh rebuild, pending replay) snapshot the generation and
 *    discard on mismatch/tombstone.
 *
 * The registry entry must OUTLIVE the fdo_flow (which is freed via call_rcu),
 * so a late worker can still observe "cookie now at gen N, tombstoned". It is
 * a small xarray guarded by the xarray's own internal lock (xa_lock). Registry
 * ops take NO hardware action and never sleep, so they are safe to call from
 * process context outside (but never nested inside) the pending/rht locks.
 * Lock order, where both are held: xa_lock BEFORE pending_lock.
 */
enum fdo_gen_state {
	FDO_GEN_LIVE       = 0,
	FDO_GEN_TOMBSTONED = 1,
};

/* gen_by_cookie stores xa_mk_value((generation << 1) | state); no per-flow
 * allocation, so tombstones can safely outlive fdo_flow without leaking heap
 * objects. Entries are reclaimed wholesale when the flow table is destroyed. */

struct fdo_flow_table {
struct rhashtable rht;
atomic_t fake_hw_id_seq; /* PR7 placeholder until real hostcmd */
struct xarray gen_by_cookie;   /* cookie -> xa_value(gen|state), A3 */
struct xarray by_token;        /* F-315: fe_token -> struct fdo_flow (RCU) */
atomic_t num_flows;
/*
 * Count of entries with fdo_flow::hw_backed set. Lets the neigh
 * stale-MAC path skip its full-table walk outright when nothing is
 * offloaded — the common case whenever FDO is disengaged, where every
 * ARP/ND update would otherwise walk the entire table to match zero
 * flows. Advisory: read without the rht lock purely as a fast-path
 * skip, so a stale read costs at most one redundant (or skipped-then-
 * retried-next-event) walk, never correctness.
 */
atomic_t num_hw_backed;
const char *tag;
};

int  fdo_flow_init(void);
void fdo_flow_exit(void);

/* The (sole) global flow table for PR7. Multi-fman support lands later. */
struct fdo_flow_table *fdo_flow_default_table(void);
u32 fdo_flow_max_flows(void);
u32 fdo_flow_overflow_count(void);

int  fdo_flow_table_create(struct fdo_flow_table *t, const char *tag);
void fdo_flow_table_destroy(struct fdo_flow_table *t);

/* Lookup by cookie — RCU read-side, no allocation. */
struct fdo_flow *fdo_flow_lookup(struct fdo_flow_table *t, u64 cookie);
struct fdo_flow *fdo_flow_by_token(struct fdo_flow_table *t, u64 fe_token);

/*
 * Insert. Builds an fdo_flow from the supplied key/action, returns
 * 0 on success and stores the assigned hw_flow_id in *out_hw_id.
 * -EEXIST if the cookie is already installed. Takes ownership of
 * neither key nor action — both are copied.
 */
int fdo_flow_insert(struct fdo_flow_table *t,
    u64 cookie,
    const struct fdo_flow_key *key,
    u32 oif, u32 action_flags,
    enum fdo_hw_dir dir,
    u32 *out_hw_id);

/* Remove a legacy, non-tokenized flow by cookie. Tokenized FE owners must use
 * the identified lifecycle path and return -EBUSY to this legacy API. */
int fdo_flow_remove(struct fdo_flow_table *t, u64 cookie);

/*
 * T-M6-A3 generation-aware variants used by the production REPLACE/DESTROY and
 * the neighbour/pending workers. @generation is the ownership stamp the caller
 * claimed via fdo_flow_gen_next().
 *
 * fdo_flow_insert_owned(): checks, immediately before the rhashtable publish,
 * that @generation is still the current non-tombstoned owner of @cookie; if a
 * newer REPLACE or a DESTROY intervened it rolls back its own HW and returns
 * -ESTALE without publishing.
 *
 * fdo_flow_remove_owned(): removes only if @generation is >= the stored flow's
 * generation (i.e. the caller is the current or a newer owner); a stale caller
 * returns -ESTALE (internal control signal) and leaves the newer flow intact.
 * The top-level DESTROY converts -ESTALE to user-visible success but MUST skip
 * the FE per-key delete, which would otherwise delete the newer HW record.
 */
int fdo_flow_insert_owned(struct fdo_flow_table *t, u64 cookie,
			  const struct fdo_flow_key *key,
			  u32 oif, u32 action_flags, enum fdo_hw_dir dir,
			  u64 generation, u32 *out_hw_id);
int fdo_flow_insert_owned_identified(struct fdo_flow_table *t, u64 cookie,
				    const struct fdo_flow_key *key,
				    u32 oif, u32 action_flags,
				    enum fdo_hw_dir dir, u64 generation,
				    u32 *out_hw_id, u64 *out_fe_token);
int fdo_flow_remove_owned(struct fdo_flow_table *t, u64 cookie,
			  u64 generation);
int fdo_flow_remove_owned_identified(struct fdo_flow_table *t, u64 cookie,
				    u64 generation, u64 fe_token);

/* ------------------------------------------------------------------------- */
/* T-M6-A3: per-cookie ownership generation registry.                         */
/*                                                                            */
/* All keyed by the flow cookie and independent of the fdo_flow lifetime.     */
/* None sleep or touch hardware; safe from process context. Callers must NOT  */
/* hold fdo_flow_pending_lock when calling these (xa_lock is taken first per  */
/* the documented lock order).                                                */
/* ------------------------------------------------------------------------- */

/*
 * Claim ownership for a REPLACE: allocate a boot-unique generation, clear any
 * tombstone, and return the new generation (>= 1). Returns 0 on exhaustion or OOM; the
 * caller MUST fail the REPLACE to software rather than publish an unguarded
 * flow (memory pressure must not reopen CR-004).
 */
u64  fdo_flow_gen_next(struct fdo_flow_table *t, u64 cookie);

/* Current owning generation for a cookie, or 0 if unknown. */
u64  fdo_flow_gen_current(struct fdo_flow_table *t, u64 cookie);

/* True iff @gen is the current, non-tombstoned owner of @cookie. */
bool fdo_flow_gen_is_current(struct fdo_flow_table *t, u64 cookie, u64 gen);

/* Atomically tombstone and return the current generation, or 0 if absent. */
u64 fdo_flow_gen_tombstone(struct fdo_flow_table *t, u64 cookie);

/* Tombstone only if the cookie still has the specified generation. */
bool fdo_flow_gen_tombstone_if_current(struct fdo_flow_table *t, u64 cookie,
				       u64 gen);

/* Erase only the specified tombstoned generation. */
void fdo_flow_gen_release(struct fdo_flow_table *t, u64 cookie, u64 gen);

/*
 * Snapshot the per-flow stats into the caller-supplied out parameters.
 * Uses u64_stats_fetch_begin/retry around the seqcount so 32-bit
 * readers don't see torn 64-bit values.
 */
int fdo_flow_get_stats(struct fdo_flow_table *t, u64 cookie,
       u64 *packets, u64 *bytes, u64 *last_seen_ns);

/* Update stats from hardware (used by the 1Hz poller in PR15h). */
void fdo_flow_update_stats(struct fdo_flow *f, u64 add_packets, u64 add_bytes);

/* T-M8-3: store ABSOLUTE per-flow counters read back from silicon (FMan FE
 * ehash record) and, atomically under the same seqcount, compute the DELTA
 * since the previous poll's baseline (advancing the baseline). @d_packets /
 * @d_bytes receive the delta the nft flowtable's accumulating
 * flow_stats_update() must be fed; a silicon reset (absolute < baseline, e.g.
 * after a per-key DESTROY->REPLACE) is reported as delta = current. The
 * absolute total lands in f->stats.{packets,bytes} for dump-flows/get-flow.
 * last_seen_ns advances only when the packet total grew. */
void fdo_flow_set_hw_stats(struct fdo_flow *f, u64 hw_packets, u64 hw_bytes,
			   u64 *d_packets, u64 *d_bytes);

/* Iterate all flows (used by FDO_CMD_DUMP_FLOWS). The walker holds
 * the rht bucket lock across the per-entry callback, so the callback
 * must be allocation-light and must not itself touch the table.
 */
typedef int (*fdo_flow_walk_fn)(struct fdo_flow *f, void *arg);
int fdo_flow_walk(struct fdo_flow_table *t, fdo_flow_walk_fn fn, void *arg);
#define FDO_FLOW_WALK_CHUNK 1024
int fdo_flow_walk_resched(struct fdo_flow_table *t, fdo_flow_walk_fn fn,
  void *arg, struct mutex *removal_lock);

/* Flush legacy flows; return an error if identified FE owners remain. */
int fdo_flow_flush(struct fdo_flow_table *t);
int fdo_flow_policy_revoke(void);
void fdo_policy_get_telemetry(u64 *epoch, u8 *state, u32 *unresolved);

/*
 * PR14j direction-aware FLOW_BLOCK_BIND.
 *
 * The LS1046A KGSE_MV silicon supports a single port per KG scheme;
 * binding the second port returns -EBUSY (see fdo_hw_port_bind()
 * contract in fdo_hw.c).  PR14g first-binder-wins picked egress eth4
 * over ingress eth3 and the classifier never saw RX traffic.
 *
 * Solution: walk the dpaa netdev's of_node parent chain to the FMan
 * port node and inspect its compatible string for "*-rx" vs "*-tx".
 * Only ingress ports are passed to fdo_hw_port_bind(); egress ports
 * participate as OH-chain sinks (via dpaa_get_tx_fqid()) and are
 * deliberately not bound to a KG scheme.
 *
 * Returns FDO_DIR_INGRESS / FDO_DIR_EGRESS / FDO_DIR_UNKNOWN.  The
 * UNKNOWN return is fail-closed (caller treats it identically to
 * EGRESS - skip the bind) so a synthetic kunit netdev with no
 * of_node parent chain cannot inadvertently consume the single-port
 * scheme slot.
 */
enum fdo_flow_direction {
        FDO_DIR_UNKNOWN = 0,
        FDO_DIR_INGRESS = 1,
        FDO_DIR_EGRESS  = 2,
};

int fdo_flow_offload_classify_dir(const struct net_device *dev);
#define FDO_PPPOE_DECAP	1	/* PPPoE -> LAN: strip */
#define FDO_PPPOE_ENCAP	2	/* LAN -> PPPoE: insert */
int fdo_flow_cookie_pppoe(unsigned long cookie, struct fdo_pppoe_info *pi);

/* ------------------------------------------------------------------------- */
/* fdo_flow_offload.c — flow_block_cb registration on dpaa netdevs            */
/*                                                                            */
/* PR8 lands the FLOW_CLS_* dispatcher (replace/destroy/stats) plus the       */
/* block-bind helper invoked from the in-tree dpaa patch (PR11/M2.2). Until   */
/* that patch lands, the kunit harness drives                                 */
/* fdo_flow_offload_setup_tc_block_cb() directly with a synthetic netdev.     */
/*                                                                            */
/* Forward declarations keep the header light — only files that actually      */
/* call these include <net/flow_offload.h> + <net/pkt_cls.h>.                 */
/* ------------------------------------------------------------------------- */
struct net_device;
struct flow_block_offload;
enum tc_setup_type;

int  fdo_flow_offload_init(void);
int  fdo_flow_offload_register(void);
void fdo_flow_offload_exit(void);
/* Minimum flow age before HW offload (module param offload_delay_ms); returns
 * the previous value. KUnit sets 0 to keep REPLACE immediate. */
unsigned int fdo_flow_offload_set_delay_ms(unsigned int ms);

/*
 * Public block-bind helper. The in-tree dpaa patch (PR11) calls this from
 * dpaa_setup_tc() when type == TC_SETUP_BLOCK; the kunit synthetic-netdev
 * path calls it the same way. Returns 0 on BIND/UNBIND success,
 * -EOPNOTSUPP for non-ingress binders, -ENOMEM / -ENOENT on the usual
 * failure paths.
 */
int fdo_flow_offload_setup_tc(struct net_device *dev,
      struct flow_block_offload *fbo);

/*
 * The single flow_block_cb dispatched on TC_SETUP_CLSFLOWER. Exported so
 * kunit can drive it without going through the block-bind dance, and so
 * future per-fman block bindings can re-use the same callback.
 */
int fdo_flow_offload_setup_tc_block_cb(enum tc_setup_type type,
       void *type_data, void *cb_priv);

/*
 * T-M6-3 neigh entry points, driven by fdo_neigh.c's netevent notifier from a
 * workqueue (process context — both sleep via GFP_KERNEL insert):
 *   fdo_flow_neigh_resolved()    — drain deferred-insert pending toward a
 *                                  now-resolved (dev, dst_ip) next-hop.
 *   fdo_flow_neigh_mac_changed() — rebuild installed flows egressing to
 *                                  (dev, dst_ip) whose baked-in next_hop_mac
 *                                  no longer matches @new_mac (kills stale-MAC
 *                                  blackholing).
 *
 * T-M6-1 piece 4: fdo_flow_neigh_mac_changed() takes the next-hop as a raw
 * byte pointer plus an FDO_FLOW_L3_* discriminator so it serves both arp_tbl
 * (4-byte key) and nd_tbl (16-byte key) without a parallel v6 copy — the flow
 * key already stores dst_ip as 16 bytes.  @dst_ip must point at
 * fdo_flow_l3_addr_len(@l3_proto) readable bytes.
 *
 * fdo_flow_neigh_resolved() stays IPv4-only on purpose: it drains the
 * deferred-insert pending queue, which is keyed by __be32 and is only ever
 * populated by the v4 HW-insert path.  v6 flows are parsed and SW-tracked but
 * rejected at the HW gate (-EOPNOTSUPP) until T-M6-1 pieces 2-3 land, so there
 * is nothing for a v6 event to drain.  Generalise it together with the pending
 * queue when the v6 HW insert branch lands.
 */
static inline unsigned int fdo_flow_l3_addr_len(u8 l3_proto)
{
return l3_proto == FDO_FLOW_L3_IPV6 ? 16 : 4;
}

/*
 * FE-VM EKFC key serialiser (CR-002). Exposed only so the kunit suite can
 * assert the exact wire layout; production callers are the insert and
 * delete paths inside fdo_flow_offload.c. @k must have room for
 * FDO_FE_KEY_SIZE(_V6) bytes.
 *
 * F-163 (2026-08-05): PORT_ID prefix added. The real NXP cdx.ko driver
 * (kernel/flavors/ask/sources/cdx/cdx-5.03.1/cdx_common.h `union dpa_key`,
 * cdx_ehash.c `fill_key_info()`, nxp-sdk branch) builds its external-hash
 * key as portid(1B) | SIP | DIP | PROTO | SPORT | DPORT -- a leading
 * port-id byte no prior EKFC hypothesis on this branch included. KeyGen's
 * EKFC has a matching field, KG_SCH_KN_PORT_ID (bit 31, 1 byte,
 * specs/fman-keygen-flow-key-spec.md sec.4.1); since the EKFC assembly
 * order was independently silicon-confirmed MSB-first descending
 * (sec.3.4, 2026-07-13 CRC-64 hardware match), bit 31 being the highest
 * set bit lands it at byte offset 0, ahead of every other field --
 * exactly the vendor's layout. Widths bumped 13->14 (v4) and 37->38 (v6)
 * accordingly.
 */
#define FDO_FE_KEY_SIZE 14
#define FDO_FE_KEY_SIZE_V6 38
/*
 * Dual-lane 50-byte key (specs/fdo-ipv6-dual-lane-key-design.md, silicon-proven
 * 2026-08-21). One fixed-width key carries BOTH families so a single match-all
 * AC_CC scheme + one per-port table serve v4 and v6 with no parser LCV split.
 * Layout (matches the F-224 GEC extraction order exactly):
 *   [0]      FAMILY   0x40 v4 / 0x60 v6   (parse-result L3R byte 4)
 *   [1..8]   IPv4 src(4) dst(4)           (zero on a v6 flow)
 *   [9..24]  IPv6 src(16)                 (zero on a v4 flow)
 *   [25..40] IPv6 dst(16)                 (zero on a v4 flow)
 *   [41]     proto / next-header
 *   [42..45] L4 sport(2) dport(2)
 *   [46..47] outer TCI with PCP=DEI=0, i.e. the VID; 0 untagged (F-259,
 *            gec[6] unmasked: priority-marked frames MISS to software)
 *   [48..49] PPPoE session ID, 0 if none   (F-259, gec[7])
 * Must equal the kernel's FMAN_PCD_FE_ROUTED_KEY_SIZE (static_assert in
 * fdo_flow_offload.c).
 */
#define FDO_FE_KEY_SIZE_DUAL 50
/* F-323 (G4): 49-byte secondary UDP class key (family+v4+v6+ports+vlan+pppoe). */
#define FDO_FE_KEY_SIZE_G4_UDP 49
/* F-243 (2026-09-06): silicon family byte = L3 header byte 0 masked
 * 0xF0 = the IP-version nibble shifted: v4 0x45->0x40, v6 0x60->0x60.
 * Live-captured on .185; the earlier 0x00 values made every record miss on
 * the first byte (zero ehash HITs on the dual-lane config). */
#define FDO_FE_FAMILY_V4 0x40
#define FDO_FE_FAMILY_V6 0x60
void fdo_fe_build_key(const struct fdo_flow_key *key, u8 k[FDO_FE_KEY_SIZE]);
void fdo_fe_build_key_v6(const struct fdo_flow_key *key, u8 k[FDO_FE_KEY_SIZE_V6]);
void fdo_fe_build_key_dual(const struct fdo_flow_key *key,
			   u8 k[FDO_FE_KEY_SIZE_DUAL]);
void fdo_fe_build_key_g4_udp(const struct fdo_flow_key *key,
			     u8 k[FDO_FE_KEY_SIZE_G4_UDP]);

/*
 * X2 NATPT lab probe (specs/x2-nat64-probe-abi.md): one UDP flow through
 * the 210.10.1 NATPT_4to6 (0x51) / NATPT_6to4 (0x52) handlers, driven by
 * /sys/kernel/debug/fdo/natpt under CONFIG_NET_FDO_DEBUG_FS and the
 * natpt_probe module parameter. The parser and template builder are pure.
 */
#define FDO_NATPT_4TO6		1
#define FDO_NATPT_6TO4		2
#define FDO_NATPT_TMPL_MAX	40
#define FDO_NATPT_LINE_MAX	255
struct fdo_natpt_req {
	bool   del;
	u8     dir;			/* FDO_NATPT_4TO6 / FDO_NATPT_6TO4 */
	char   iif[IFNAMSIZ];
	char   oif[IFNAMSIZ];
	u8     src[16];			/* arriving family; v4 in [0..3] */
	u8     dst[16];
	u8     tsrc[16];		/* translated family; v4 in [0..3] */
	u8     tdst[16];
	__be16 sport;
	__be16 dport;
	u8     dmac[ETH_ALEN];
};
int fdo_natpt_parse(const char *line, struct fdo_natpt_req *req);
int fdo_natpt_build(const struct fdo_natpt_req *req, u32 *word,
		    u8 tmpl[FDO_NATPT_TMPL_MAX], u8 *len);
struct dentry;
#ifdef CONFIG_NET_FDO_DEBUG_FS
void fdo_natpt_port_withdraw(u8 hw_port_id, int ifindex);
void fdo_natpt_debugfs_init(struct dentry *root);
void fdo_natpt_exit(void);
#else
static inline void fdo_natpt_port_withdraw(u8 hw_port_id, int ifindex) {}
static inline void fdo_natpt_exit(void) {}
#endif

void fdo_flow_neigh_resolved(struct net_device *dev, __be32 dst_ip);
bool fdo_flow_neigh_mac_changed(struct net_device *dev, const u8 *dst_ip,
       u8 l3_proto, const u8 *new_mac);

/* ------------------------------------------------------------------------- */
/* fdo_xfrm.c — xfrmdev_ops packet-mode IPsec offload                         */
/* ------------------------------------------------------------------------- */
#define FDO_IPSEC_OH_PORT	0x05
#define FDO_FE_KEY_SIZE_G4_ESP	49
#define FDO_IPSEC_MIN_MTU	576U
#define FDO_IPSEC_MAX_IN_MTU	1778U	/* 2048 - 128 headroom - 14 ETH - 128 ESP */
#define FDO_IPSEC_MAX_WAN_MTU	1902U	/* 2048 - 128 headroom - 14 ETH - 4 VLAN */

/*
 * W1-8 transport mode: the frame's own IP header as the SEC's ESP Transport
 * protocol (PROTID 01h) needs it per frame in DPOVRD (SEC RM tables 9-13/9-14).
 * The bound is the vendor's measured FMan parser reach for SEC output on an
 * O/H port; it also fits DPOVRD's 8-bit IP Header Length.
 */
#define FDO_XFRM_TRS_HDR_MAX	128U

struct fdo_xfrm_trs_hdr {
	u8 len;		/* bytes kept ahead of ESP, IPv4 options / IPv6 ext. headers included */
	u8 nh_off;	/* NH OFFSET: 1 for the fixed header's byte, else its offset / 8 */
	u8 nexthdr;	/* the byte at that offset */
};

struct xfrm_state;
struct caam_esp_params;
int  fdo_xfrm_mode_check(const struct xfrm_state *x, bool transport);
int  fdo_xfrm_trs_hdr(const u8 *iph, unsigned int len, u8 family, bool encap,
		      struct fdo_xfrm_trs_hdr *h);
u32  fdo_xfrm_trs_dpovrd(const struct fdo_xfrm_trs_hdr *h, bool encap);
int  fdo_xfrm_params(const struct xfrm_state *x, struct caam_esp_params *p);
void fdo_xfrm_attach(void);
struct flow_offload_tuple;
int  fdo_xfrm_flow(const struct flow_offload_tuple *t,
		   const struct flow_offload_tuple *other, u64 *id,
		   u64 *in_id, u16 *in_tag, u64 *policy_epoch);
bool fdo_xfrm_id_live(u64 id);
bool fdo_xfrm_in_id_live(u64 id);
bool fdo_xfrm_out_is_v6(u64 id);
unsigned int fdo_xfrm_out_max_in_mtu(u64 id);
int  fdo_xfrm_in_flow_check(u64 id, u16 tag, u64 policy_epoch);
int  fdo_xfrm_flow_fqid(u64 id, u8 in_port, u32 *fqid);
int  fdo_xfrm_port_quiesce(u8 hw_port_id);
int  fdo_flow_xfrm_flush(void);
int  fdo_flow_xfrm_flush_all(bool policy_change);
int  fdo_flow_xfrm_flush_outbound(void);
int  fdo_hw_ipsec_tx_fqid(struct net_device *dev, u32 *fqid);
int  fdo_hw_g4_esp_ensure(u8 hw_port_id, u8 *class_idx_out);
int  fdo_hw_natt_table_get(u8 hw_port_id, u8 *table_idx_out);

/* ------------------------------------------------------------------------- */
/* fdo_caam.c — CAAM QI descriptor sharing                                    */
/* PR16b fills these in.                                                     */
/* ------------------------------------------------------------------------- */
int  fdo_caam_init(void);
void fdo_caam_exit(void);

/* ------------------------------------------------------------------------- */
/* fdo_bridge.c — switchdev notifier driving bridge fast-path                 */
/* PR15e fills these in.                                                     */
/* ------------------------------------------------------------------------- */
int  fdo_bridge_init(void);
void fdo_bridge_exit(void);
void fdo_bridge_kick(void);
void fdo_bridge_forget_port(u8 hw_port_id);
enum fman_pcd_fe_profile fdo_bridge_port_profile(struct net_device *dev);
bool fdo_bridge_port_wants_l2_class(struct net_device *dev);
int  fdo_bridge_sync_port_class(struct net_device *dev);
int  fdo_bridge_sync_classes(void);
struct fman_pcd_fe_flow_action;
void fdo_bridge_key(u8 *key, const u8 *da, const u8 *sa, u16 tci,
		    __be16 eth_type);
/* Bridge record action: forward unchanged (B7a) or pop/push the 802.1Q
 * tag (B7b, F-268). */
enum fdo_bridge_act {
	FDO_BRIDGE_ACT_SAME = 0,
	FDO_BRIDGE_ACT_POP,
	FDO_BRIDGE_ACT_PUSH,
};
int  fdo_bridge_fe_action(const u8 *key, u32 egress_tx_fqid,
			  unsigned long enq_off, u8 act, u16 vid,
			  struct fman_pcd_fe_flow_action *a);

/* ------------------------------------------------------------------------- */
/* fdo_mc.c — W3-5 multicast MFC/MDB intake (fdo.mc_offload, default off)    */
/* ------------------------------------------------------------------------- */
int  fdo_mc_init(void);
void fdo_mc_exit(void);
int  fdo_mc_dev_quiesce(u8 hw_port_id, int ifindex);	/* rtnl held */
int  fdo_mc_policy_revoke(void);	/* takes rtnl; admission fenced */
void fdo_mc_recheck(void);		/* any context: reconcile roots now */

/* ------------------------------------------------------------------------- */
/* fdo_neigh.c — netevent notifier for L2 nexthop updates                     */
/* M2 onwards fills these in.                                                */
/* ------------------------------------------------------------------------- */
int  fdo_neigh_init(void);
void fdo_neigh_exit(void);

/* ------------------------------------------------------------------------- */
/* fdo_op.c — offline-port re-injection plumbing                              */
/* PR15f fills these in.                                                     */
/* ------------------------------------------------------------------------- */
int  fdo_op_init(void);
void fdo_op_exit(void);

/* ------------------------------------------------------------------------- */
/* ask flow-offload action flag bits                                          */
/*                                                                            */
/* These were originally the §12.4 wire-format action flag bits consumed by   */
/* the fdo_hostcmd encoder layer. v1.3 Phase 3 deleted that opcode/encoder    */
/* layer (the Path A architecture talks to FMan via fman_pcd_cc_node_* and    */
/* fman_pcd_manip_* directly, not via a wire-format command channel), but    */
/* the flag-bit values themselves remain the fdo.ko-internal ABI between     */
/* fdo_flow_offload (which parses nft / netfilter actions into a flag        */
/* bitmask) and fdo_hw (which consumes the bitmask to decide which          */
/* PCD manip variants to arm). The numeric values are arbitrary — no on-     */
/* wire compatibility requirement — but they are kept stable here so       */
/* existing fdo_flow_offload.c / fdo_hw.c references compile unchanged.     */
/* ------------------------------------------------------------------------- */
#define FDO_ACT_TTL_DEC             (1U << 0)
#define FDO_ACT_NAT_SRC             (1U << 1)
#define FDO_ACT_NAT_DST             (1U << 2)
#define FDO_ACT_PAT                 (1U << 3)
#define FDO_ACT_VLAN_PUSH           (1U << 4)
#define FDO_ACT_VLAN_POP            (1U << 5)
#define FDO_ACT_TO_CAAM             (1U << 6)
#define FDO_ACT_TO_OP               (1U << 7)

/* ------------------------------------------------------------------------- */
/* fdo_stats.c — per-interface FDO HW-offload bandwidth accounting (Design 2) */
/*                                                                            */
/* Offloaded flows are forwarded by the FMan FE engine, bypassing the DPAA    */
/* netdev software counters, so /proc/net/dev under-reports offloaded         */
/* throughput. The per-flow silicon deltas read by fdo_flow_offload.c's       */
/* FLOW_CLS_STATS poll are also attributed here to the flow's ingress (RX)    */
/* and egress (TX) ifindex, and the DPAA driver folds them into               */
/* ndo_get_stats64() via struct dpaa_flow_offload_ops::offload_stats          */
/* (board patch 0171).                                                        */
/* ------------------------------------------------------------------------- */
struct rtnl_link_stats64;

enum fdo_fallback_reason {
	FDO_FALLBACK_ADMISSION_GATE = 0,
	FDO_FALLBACK_POLICY_FENCED,
	FDO_FALLBACK_UNSUPPORTED_PROTO,
	FDO_FALLBACK_UNSUPPORTED_ACTION,
	FDO_FALLBACK_NEIGH_UNRESOLVED,
	FDO_FALLBACK_PORT_UNENGAGED,
	FDO_FALLBACK_MAX_FLOWS,
	FDO_FALLBACK_HW_ERROR,
	FDO_FALLBACK_REASON_NR,
};

struct fdo_fallback_stats {
	u64 admission_gate;
	u64 policy_fenced;
	u64 unsupported_proto;
	u64 unsupported_action;
	u64 neigh_unresolved;
	u64 port_unengaged;
	u64 max_flows;
	u64 hw_error;
};

void fdo_fallback_inc(enum fdo_fallback_reason reason);
void fdo_fallback_snapshot(struct fdo_fallback_stats *out);

int  fdo_stats_init(void);
void fdo_stats_exit(void);
/* Adaptive RX alignment (fdo_align.c): per-port FMBM_REBM start margin. */
#define FDO_ALIGN_MARGIN_A	256	/* edit length change == 0 mod 8 */
#define FDO_ALIGN_MARGIN_B	260	/* edit length change == 4 mod 8 (VLAN POP/PUSH) */
void fdo_align_account(u8 port_id, u8 vlan_edit_flags, u64 bytes);
void fdo_align_start(void);
void fdo_align_stop(void);
void fdo_port_stats_add(int ifindex, u64 rx_packets, u64 rx_bytes,
			u64 tx_packets, u64 tx_bytes);
void fdo_port_stats_zero(int ifindex);
void fdo_port_stats_get(int ifindex, struct rtnl_link_stats64 *hw);
bool fdo_port_stats_present(int ifindex);

/* ------------------------------------------------------------------------- */
/* fdo_tunnel.c - W3-3 6in4 (sit) / 4in6 (ip6tnl ipip6) classification       */
/*                                                                            */
/* Default off (tunnel_offload=0). When on, a flow whose ingress or egress   */
/* is a sit or ip6tnl netdev is classified and counted. Only an encap flow  */
/* delivered with FLOW_ACTION_TUNNEL_ENCAP and the underlay REDIRECT/ETH    */
/* mangles, that passes every rule, is offloaded with INSERT_L3_HDR (0x44,  */
/* F-358). Decap (0x19 + soft-parser ECN/TTL punt) stays in software.       */
/* ------------------------------------------------------------------------- */
#define FDO_TNL_V4_HDR_LEN	20
#define FDO_TNL_V6_HDR_LEN	40

enum fdo_tnl_mode {
	FDO_TNL_NONE = 0,
	FDO_TNL_6IN4,		/* sit: IPv6 inside IPv4, protocol 41 */
	FDO_TNL_4IN6,		/* ip6tnl: IPv4 inside IPv6, next header 4 */
};

enum fdo_tnl_verdict {
	FDO_TNL_OK = 0,
	FDO_TNL_BAD_MODE,
	FDO_TNL_WILDCARD,
	FDO_TNL_FOREIGN_ENCAP,
	FDO_TNL_INHERIT_TTL,
	FDO_TNL_INHERIT_TOS,
	FDO_TNL_DYNAMIC_DF,
	FDO_TNL_INHERIT_FLOWLABEL,
	FDO_TNL_EXT_HDR,
	FDO_TNL_DSCP_COPY,
	FDO_TNL_NESTED,
	FDO_TNL_HOLD_PATH,
	FDO_TNL_HOLD_XFRM,
	FDO_TNL_NO_EMITTER,
	FDO_TNL_NO_PATH,	/* no TUNNEL_ENCAP: the kernel kept the tunnel dev */
	FDO_TNL_DECAP_SOFTWARE,	/* decap never offloads (RFC 6040 punt unbuilt) */
	FDO_TNL_TRANSIT,	/* outer proto 41/4 flow through this router */
	FDO_TNL_COMBO,		/* NAT, VLAN, PPPoE or IPsec on a tunnel flow */
	FDO_TNL_PATH_MISMATCH,	/* rule path disagrees with tunnel or underlay */
	FDO_TNL_MTU,		/* inner or outer frame could exceed an MTU */
	FDO_TNL_VERDICT_NR,
};

/* Static outer header of one tunnel netdev. Every flag names an outer field
 * that Linux computes per packet and a fixed 0x44 template cannot carry. */
struct fdo_tnl_params {
	u8 mode;		/* enum fdo_tnl_mode */
	u8 ttl;			/* outer TTL / hop limit; 0 inherits the inner one */
	u8 tos;			/* outer TOS / traffic class; ECN bits ignored */
	bool df;
	bool inherit_tos;
	bool dynamic_df;
	bool inherit_flowlabel;
	bool ext_hdr;		/* ip6tnl encapsulation-limit destination option */
	bool dscp_copy;		/* decap copies outer DSCP into the inner header */
	bool foreign_encap;	/* FOU/GUE or collect_md */
	bool nested;
	int link;		/* underlay ifindex, 0 when unbound */
	u32 flowlabel;		/* 4in6 only, 20 bits */
	union {
		__be32 v4;
		struct in6_addr v6;
	} src, dst;
};

/* Underlay Ethernet header from the flow rule's ETH mangles. */
struct fdo_tnl_eth {
	u8 hdr[12];		/* dst MAC, src MAC */
	u16 cov;		/* bit n: hdr[n] written by a mangle */
	bool bad;		/* partial-byte mask or offset outside 0..11 */
};

/* Tunnel path carried by one flow rule (D1): the TUNNEL_ENCAP parameters,
 * the underlay MACs, and the underlay next hop the gate resolved. */
struct fdo_tnl_path {
	struct fdo_tnl_params p;	/* mode NONE: no TUNNEL_ENCAP action */
	struct fdo_tnl_eth eth;
	bool nh_v6;
	u8 nh[16];
};

bool fdo_tnl_enabled(void);
int fdo_flow_tunnel_flush(void);
enum fdo_tnl_verdict fdo_tnl_check(const struct fdo_tnl_params *p);
int fdo_tnl_build_outer(const struct fdo_tnl_params *p, u8 *buf, size_t len);
bool fdo_tnl_xfrm_allows(u32 policy_count, u8 policy_default);
struct net;
bool fdo_tnl_net_xfrm_allows(const struct net *net, int dir);
struct net_device;
bool fdo_tnl_dev_params(struct net_device *dev, struct fdo_tnl_params *p);
void fdo_tnl_count(enum fdo_tnl_verdict v);
const char *fdo_tnl_verdict_name(enum fdo_tnl_verdict v);
void fdo_tnl_eth_mangle(struct fdo_tnl_eth *e, u32 offset, u32 mask, u32 val);
bool fdo_tnl_eth_ok(const struct fdo_tnl_eth *e);
struct ip_tunnel_info;
int fdo_tnl_info_params(const struct ip_tunnel_info *info,
			struct fdo_tnl_params *p);
bool fdo_tnl_params_match(const struct fdo_tnl_params *dev,
			  const struct fdo_tnl_params *rule);
bool fdo_tnl_mtu_ok(unsigned int ingress, unsigned int tunnel,
		    unsigned int lower, unsigned int hdr_len);

/* ------------------------------------------------------------------------- */
/* fdo_debugfs.c - /sys/kernel/debug/ask (gated on CONFIG_DEBUG_FS)           */
/* ------------------------------------------------------------------------- */
int  fdo_debugfs_init(void);
void fdo_debugfs_exit(void);

#endif /* _FDO_INTERNAL_H */