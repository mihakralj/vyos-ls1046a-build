// SPDX-License-Identifier: GPL-2.0
/*
 * fdo_genl.c — generic-netlink family for FDO
 *
 * PR1 (M0.1) wired FDO_CMD_GET_INFO with a real handler.
 * PR5 (M1.1) wires the remaining 7 UAPI commands as enumerated stubs
 * that log + return -EOPNOTSUPP via printk_ratelimited, so that
 * `genl ctrl-list -f fdo` enumerates all 8 ops and userspace tooling
 * (ynl, vyos-offload-fdo) can introspect what this build supports without
 * trial-and-error round-trips. Each later PR replaces the eopnotsupp
 * wiring with the real handler when its subsystem lands (PR7: flows,
 * PR16a: SAs, plus dedicated PRs for SET_POLICER / GET_MURAM).
 *
 * See specs/fdo-rewrite-spec.md §7 for the protocol design.
 */
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/rtnetlink.h>
#include <net/genetlink.h>
#include <net/sock.h>

#include <uapi/linux/fdo/fdo.h>
#include <linux/fsl/fman_pcd.h>
#include "include/fdo_internal.h"

/*
 * fman_get_pcd() is EXPORT_SYMBOL_GPL but declared only in the private
 * fsl_dpaa_fman driver header (fman/fman.h). fdo.ko consumes the exported
 * symbol, so declare the prototype here (matching fman.h).
 */
extern struct fman_pcd *fman_get_pcd(struct fman *fman);

/* ------------------------------------------------------------------------- */
/* PR7 (M1.3) flow command handlers — wire DUMP_FLOWS / GET_FLOW /            */
/* FLUSH_FLOWS to the rhashtable + RCU table in fdo_flow.c.                   */
/* ------------------------------------------------------------------------- */
static int fdo_genl_dump_flows_dumpit(struct sk_buff *skb,
      struct netlink_callback *cb);
static int fdo_genl_get_flow_doit(struct sk_buff *skb,
  struct genl_info *info);
static int fdo_genl_flush_flows_doit(struct sk_buff *skb,
     struct genl_info *info);

/* ------------------------------------------------------------------------- */
/* Multicast groups                                                           */
/* The order MUST match enum fdo_genl_mcgrp in the UAPI header so that        */
/* userspace genl_ctrl_resolve_grp() returns the right id.                    */
/* ------------------------------------------------------------------------- */
static const struct genl_multicast_group fdo_mcgrps[] = {
[FDO_MCGRP_EVENTS] = { .name = FDO_MCGRP_EVENTS_NAME },
[FDO_MCGRP_FLOWS]  = { .name = FDO_MCGRP_FLOWS_NAME  },
[FDO_MCGRP_SAS]    = { .name = FDO_MCGRP_SAS_NAME    },
};

/* Forward */
static int fdo_genl_get_info_doit(struct sk_buff *skb, struct genl_info *info);
static int fdo_genl_get_muram_doit(struct sk_buff *skb, struct genl_info *info);
static int fdo_genl_engage_doit(struct sk_buff *skb, struct genl_info *info);
static int fdo_genl_disengage_doit(struct sk_buff *skb, struct genl_info *info);
static int fdo_genl_set_policer_doit(struct sk_buff *skb, struct genl_info *info);
static int fdo_genl_get_port_stats_doit(struct sk_buff *skb, struct genl_info *info);
static int fdo_genl_get_port_stats_dumpit(struct sk_buff *skb,
					  struct netlink_callback *cb);
/*
 * The eopnotsupp stubs and the per-flow fill / dump-walker helpers below
 * are non-static so the kunit suite (PR9 / M1.5) can call them directly
 * without going through the genl_family small_ops dispatch table. The
 * production code path always reaches them via the dispatch table; the
 * test-only direct-call entry is a coverage convenience, not an API.
 * See tests/fdo_test_genl.c.
 */
int fdo_genl_eopnotsupp_doit(struct sk_buff *skb, struct genl_info *info);
int fdo_genl_eopnotsupp_dumpit(struct sk_buff *skb,
       struct netlink_callback *cb);
int fdo_genl_get_info_fill(struct sk_buff *skb);
int fdo_genl_fill_one_flow(struct sk_buff *skb, struct fdo_flow *f);
int fdo_genl_get_flow_cookie(const struct nlmsghdr *nlh, struct nlattr **attrs,
			     u64 *cookie, struct netlink_ext_ack *extack);

/*
 * Dump context: cb->args[0] is the index of the next flow to emit (we
 * advance it as we walk). cb->args[1] is a sentinel that becomes 1 once
 * the walk exhausts so subsequent dumpit calls return 0 immediately.
 */
struct fdo_genl_dump_ctx {
struct sk_buff *skb;
u32            portid;  /* NETLINK_CB portid for the per-flow genlmsg */
u32            seq;     /* dump request nlmsg_seq for the per-flow genlmsg */
int            start;   /* skip first N entries */
int            count;   /* how many emitted so far this call */
int            seen;    /* total walked (start + count + skipped tail) */
int            err;
};

int fdo_genl_dump_one_cb(struct fdo_flow *f, void *arg);

/* ------------------------------------------------------------------------- */
/* Per-op generic-netlink dispatch table (FDO-MASTER-PLAN §4.7).            */
/*                                                                            */
/* Full genl_ops with per-op .policy / .maxattr under strict validation      */
/* (.validate = 0) so each command validates against its own attribute set   */
/* rather than sharing one family policy.                                    */
/* ------------------------------------------------------------------------- */
static const struct genl_ops fdo_genl_ops[] = {
	{
		.cmd     = FDO_CMD_GET_INFO,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_no_attr_policy,
		.maxattr = 1,
		.doit    = fdo_genl_get_info_doit,
	},
	{
		.cmd     = FDO_CMD_GET_MURAM,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_no_attr_policy,
		.maxattr = 1,
		.doit    = fdo_genl_get_muram_doit,
	},
	{
		.cmd     = FDO_CMD_DUMP_FLOWS,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_no_attr_policy,
		.maxattr = 1,
		.dumpit  = fdo_genl_dump_flows_dumpit,
	},
	{
		.cmd     = FDO_CMD_GET_FLOW,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_get_flow_op_policy,
		.maxattr = FDO_ATTR_FLOW,
		.doit    = fdo_genl_get_flow_doit,
	},
	{
		.cmd     = FDO_CMD_DUMP_SAS,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_no_attr_policy,
		.maxattr = 1,
		.dumpit  = fdo_genl_eopnotsupp_dumpit,
	},
	{
		.cmd     = FDO_CMD_FLUSH_FLOWS,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_no_attr_policy,
		.maxattr = 1,
		.doit    = fdo_genl_flush_flows_doit,
	},
	{
		.cmd     = FDO_CMD_FLUSH_SAS,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_no_attr_policy,
		.maxattr = 1,
		.doit    = fdo_genl_eopnotsupp_doit,
	},
	{
		.cmd     = FDO_CMD_SET_POLICER,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_set_policer_op_policy,
		.maxattr = FDO_ATTR_POLICER,
		.doit    = fdo_genl_set_policer_doit,
	},
	{
		.cmd     = FDO_CMD_ENGAGE,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_engage_op_policy,
		.maxattr = FDO_ATTR_FAMILY_MASK,
		.doit    = fdo_genl_engage_doit,
	},
	{
		.cmd     = FDO_CMD_DISENGAGE,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_disengage_op_policy,
		.maxattr = FDO_ATTR_PORT_ID,
		.doit    = fdo_genl_disengage_doit,
	},
	{
		.cmd     = FDO_CMD_GET_PORT_STATS,
		.flags   = GENL_ADMIN_PERM,
		.policy  = fdo_get_port_stats_op_policy,
		.maxattr = FDO_PORT_STATS_ATTR_IFINDEX,
		.doit    = fdo_genl_get_port_stats_doit,
		.dumpit  = fdo_genl_get_port_stats_dumpit,
	},
};

/* ------------------------------------------------------------------------- */
/* genl_family                                                                */
/* ------------------------------------------------------------------------- */
static struct genl_family fdo_genl_family __ro_after_init = {
	.hdrsize       = 0,
	.name          = FDO_GENL_NAME,
	.version       = FDO_GENL_VERSION,
	.netnsok       = false,
	.parallel_ops  = false,
	.module        = THIS_MODULE,
	.ops           = fdo_genl_ops,
	.n_ops         = ARRAY_SIZE(fdo_genl_ops),
	.resv_start_op = __FDO_CMD_MAX,
	.mcgrps        = fdo_mcgrps,
	.n_mcgrps      = ARRAY_SIZE(fdo_mcgrps),
};

/* ------------------------------------------------------------------------- */
/* FDO_CMD_GET_INFO handler                                                   */
/*                                                                            */
/* Reply layout (top-level): single FDO_ATTR_INFO nested attribute            */
/* containing every FDO_INFO_ATTR_* defined in the UAPI header.               */
/*                                                                            */
/* For PR1, the ucode fields are zero (we don't talk to silicon yet) and the  */
/* capability bitmap is empty (no offload features are wired). PR13 fills     */
/* the ucode fields from a real OP_GET_UCODE_VERSION; M3/M4 OR in the         */
/* capability bits as each feature lands.                                     */
/* ------------------------------------------------------------------------- */
int fdo_genl_get_info_fill(struct sk_buff *skb)
{
struct nlattr *nest;

nest = nla_nest_start(skb, FDO_ATTR_INFO);
if (!nest)
return -EMSGSIZE;

if (nla_put_string(skb, FDO_INFO_ATTR_DRIVER_VERSION,
   "fdo " FDO_DRV_VERSION_STR))
goto nla_put_failure;

if (nla_put_u32(skb, FDO_INFO_ATTR_GENL_VERSION, FDO_GENL_VERSION))
goto nla_put_failure;

/*
 * PR13 (M2.4): populate the ucode-version fields from the live QEF
 * blob loaded by U-Boot into FMan IRAM and republished via DT
 * /soc/fman@<addr>/fman-firmware/fsl,firmware. fdo_hw_ucode_get_version()
 * is cheap (cached after first call) and never sleeps in the steady
 * state, so calling it from the get-info doit hot-path is fine.
 *
 * If the probe fails for any reason (no FMan in DT, missing firmware
 * property, malformed QEF blob) we fall back to all-zeros — userspace
 * already knows zero means "no microcode info" from the PR1 contract.
 * The first failure is logged via fdo_pr_warn() in fdo_hw.c, so the
 * cause appears in dmesg without spamming on every get-info call.
 */
{
	struct fdo_hw_ucode_version v = {0};

	(void)fdo_hw_ucode_get_version(&v);

	if (nla_put_u16(skb, FDO_INFO_ATTR_UCODE_FAMILY, v.family))
		goto nla_put_failure;
	if (nla_put_u8(skb,  FDO_INFO_ATTR_UCODE_MAJOR,  v.major))
		goto nla_put_failure;
	if (nla_put_u8(skb,  FDO_INFO_ATTR_UCODE_MINOR,  v.minor))
		goto nla_put_failure;
	if (nla_put_u16(skb, FDO_INFO_ATTR_UCODE_PATCH,  v.patch))
		goto nla_put_failure;
}

/*
 * Production capability/status telemetry. Silicon-validated shipping paths:
 * routed IPv4+IPv6 unicast TCP/UDP (dual-lane 46-byte key) and IPv4 NAT/PAT
 * (SNAT, DNAT, masquerade; F-230 FE rewrite chain). Bridge and ESP deliberately
 * fall back to software. Capability bits mean the path is compiled/exposed, not
 * that a flow is live now.
 *
 * T-M6-8 R5: VLAN pop/push offload (CC leaf -> combined HMTD -> egress FQ, with
 * CC miss -> FE_ENTER ehash for routed/NAT coexistence) is silicon-validated end
 * to end (R4c-2/R4c-3). It is an automatic capability of every engaged port
 * behind the global fdo.vlan_offload kill switch (default on), so FDO_CAP_VLAN
 * is advertised ONLY while the switch is on -- the advertised capability then
 * honestly tracks what a flow would actually get offloaded.
 */
{
	u64 caps = FDO_CAP_IPV4 | FDO_CAP_IPV6 | FDO_CAP_NAT | FDO_CAP_PAT;

	if (fdo_hw_vlan_offload_armed())
		caps |= FDO_CAP_VLAN;
	/* T-M6-2: bridge FDB offload, same model as VLAN: advertised while its
	 * kill switch (fdo.bridge_offload, default on) is on. */
	if (fdo_hw_bridge_offload_armed())
		caps |= FDO_CAP_BRIDGE;
	if (nla_put_u64_64bit(skb, FDO_INFO_ATTR_CAPABILITIES, caps,
			      FDO_INFO_ATTR_UNSPEC))
		goto nla_put_failure;
}

{
struct fdo_flow_table *t = fdo_flow_default_table();
u32 num_fman = fdo_hw_get_fman() ? 1 : 0;
u32 num_flows = t ? (u32)atomic_read(&t->num_flows) : 0;

if (nla_put_u32(skb, FDO_INFO_ATTR_NUM_FMAN, num_fman))
goto nla_put_failure;
if (nla_put_u32(skb, FDO_INFO_ATTR_NUM_FLOWS, num_flows))
goto nla_put_failure;
}
/* Admission budget (fdo.max_flows module param); 0 = unlimited. */
if (nla_put_u32(skb, FDO_INFO_ATTR_MAX_FLOWS, fdo_flow_max_flows()))
goto nla_put_failure;
{
	u64 policy_epoch = 0;
	u8 revoke_state = FDO_REVOKE_IDLE;
	u32 unresolved_flows = 0;

	fdo_policy_get_telemetry(&policy_epoch, &revoke_state,
				 &unresolved_flows);
	if (nla_put_u64_64bit(skb, FDO_INFO_ATTR_POLICY_EPOCH, policy_epoch,
			      FDO_INFO_ATTR_UNSPEC))
		goto nla_put_failure;
	if (nla_put_u8(skb, FDO_INFO_ATTR_REVOKE_STATE, revoke_state))
		goto nla_put_failure;
	if (nla_put_u32(skb, FDO_INFO_ATTR_UNRESOLVED_FLOWS, unresolved_flows))
		goto nla_put_failure;
}
{
	struct fdo_fallback_stats fb;
	struct nlattr *fb_nest;

	fdo_fallback_snapshot(&fb);
	fb_nest = nla_nest_start(skb, FDO_INFO_ATTR_FALLBACK);
	if (!fb_nest)
		goto nla_put_failure;
	if (nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_ADMISSION_GATE,
			      fb.admission_gate, FDO_FALLBACK_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_POLICY_FENCED,
			      fb.policy_fenced, FDO_FALLBACK_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_UNSUPPORTED_PROTO,
			      fb.unsupported_proto, FDO_FALLBACK_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_UNSUPPORTED_ACTION,
			      fb.unsupported_action, FDO_FALLBACK_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_NEIGH_UNRESOLVED,
			      fb.neigh_unresolved, FDO_FALLBACK_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_PORT_UNENGAGED,
			      fb.port_unengaged, FDO_FALLBACK_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_MAX_FLOWS,
			      fb.max_flows, FDO_FALLBACK_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_FALLBACK_ATTR_HW_ERROR,
			      fb.hw_error, FDO_FALLBACK_ATTR_UNSPEC)) {
		nla_nest_cancel(skb, fb_nest);
		goto nla_put_failure;
	}
	nla_nest_end(skb, fb_nest);
}

nla_nest_end(skb, nest);
return 0;

nla_put_failure:
nla_nest_cancel(skb, nest);
return -EMSGSIZE;
}
EXPORT_SYMBOL_GPL(fdo_genl_get_info_fill);

static int fdo_genl_get_info_doit(struct sk_buff *skb, struct genl_info *info)
{
struct sk_buff *rep;
void *hdr;
int rc;

rep = genlmsg_new(NLMSG_DEFAULT_SIZE, GFP_KERNEL);
if (!rep)
return -ENOMEM;

hdr = genlmsg_put_reply(rep, info, &fdo_genl_family, 0,
FDO_CMD_GET_INFO);
if (!hdr) {
rc = -EMSGSIZE;
goto err;
}

rc = fdo_genl_get_info_fill(rep);
	if (rc)
		goto err_cancel;

	genlmsg_end(rep, hdr);
	return genlmsg_reply(rep, info);

err_cancel:
	genlmsg_cancel(rep, hdr);
err:
	nlmsg_free(rep);
	return rc;
}

/* ------------------------------------------------------------------------- */
/* FDO_CMD_GET_MURAM handler                                                   */
/*                                                                            */
/* Returns the FMan PCD MURAM budget as a nested FDO_ATTR_MURAM set.           */
/* Production equivalent of the fman_pcd debugfs muram_budget node: the        */
/* "no debugfs in production" plan (plans/FDO-PRODUCTION-ARCHITECTURE.md)     */
/* requires this info be reachable over genl, not /sys/kernel/debug.           */
/*                                                                            */
/* The kernel-side data already exists (fman_pcd_get_muram_budget() +          */
/* fman_get_pcd() are exported); this handler only wires it onto the wire.     */
/* No FMan handle (module not brought up / not bound) -> empty budget fields   */
/* and rc=0, matching the "no microcode info" contract userspace already       */
/* understands for GET_INFO.                                                   */
/* ------------------------------------------------------------------------- */
static int fdo_genl_fill_muram(struct sk_buff *skb)
{
	struct fman *fman;
	struct fman_pcd *pcd;
	struct fman_pcd_muram_budget b;
	struct nlattr *nest;
	bool have;

	memset(&b, 0, sizeof(b));

	fman = fdo_hw_get_fman();
	pcd = fman ? fman_get_pcd(fman) : NULL;
	have = pcd != NULL;
	if (have)
		b = fman_pcd_get_muram_budget(pcd);

	nest = nla_nest_start(skb, FDO_ATTR_MURAM);
	if (!nest)
		return -EMSGSIZE;

	if (!have) {
		/* No PCD: report zeros (no MURAM budget info). */
		nla_nest_end(skb, nest);
		return 0;
	}

	if (nla_put_u32(skb, FDO_MURAM_ATTR_TOTAL_BYTES,
			(u32)b.reserved_bytes) ||
	    nla_put_u32(skb, FDO_MURAM_ATTR_FREE_BYTES,
			(u32)b.free_bytes) ||
	    nla_put_u32(skb, FDO_MURAM_ATTR_FLOW_TABLE_BYTES,
			(u32)b.used_bytes)) {
		nla_nest_cancel(skb, nest);
		return -EMSGSIZE;
	}

	nla_nest_end(skb, nest);
	return 0;
}

static int fdo_genl_get_muram_doit(struct sk_buff *skb, struct genl_info *info)
{
	struct sk_buff *rep;
	void *hdr;
	int rc;

	rep = genlmsg_new(NLMSG_DEFAULT_SIZE, GFP_KERNEL);
	if (!rep)
		return -ENOMEM;

	hdr = genlmsg_put_reply(rep, info, &fdo_genl_family, 0,
				FDO_CMD_GET_MURAM);
	if (!hdr) {
		rc = -EMSGSIZE;
		goto err;
	}

	rc = fdo_genl_fill_muram(rep);
	if (rc)
		goto err_cancel;

	genlmsg_end(rep, hdr);
	return genlmsg_reply(rep, info);

err_cancel:
	genlmsg_cancel(rep, hdr);
err:
	nlmsg_free(rep);
	return rc;
}

/* ------------------------------------------------------------------------- */
/* FDO_CMD_SET_POLICER handler                                                */
/*                                                                            */
/* Programs one srTCM (RFC 2697) policer profile on a port via the exported   */
/* fman_pcd_plcr_install(). srTCM = single-rate two-color: committed rate +   */
/* committed burst. The genl request carries a nested FDO_ATTR_POLICER set    */
/* (port-id, rate-bps, burst-bytes) per kernel/fdo/uapi/fdo.yaml.             */
/*                                                                            */
/* Phase 1 (plans/FDO-PRODUCTION-ARCHITECTURE.md): genl is the production    */
/* control surface; this replaces any future debugfs policer knob. The        */
/* implementation is a thin wire of the already-exported kernel API — no      */
/* silicon encode logic lives in fdo.ko.                                      */
/* ------------------------------------------------------------------------- */
static int fdo_genl_set_policer_doit(struct sk_buff *skb, struct genl_info *info)
{
	/* G10 Phase 4: port-wide ingress policing is owned by the DPAA tc
	 * matchall offload (HWP->PLCR->downstream, per-port slot = port_id).
	 * Refuse direct genl writes so nothing clobbers FMPL_PMR or installs a
	 * pir_bps=0 profile behind tc's back. */
	NL_SET_ERR_MSG_MOD(info->extack,
			   "ingress policing is configured via tc ingress matchall action police");
	return -EOPNOTSUPP;
}
int fdo_genl_register(void)
{
int rc = genl_register_family(&fdo_genl_family);

if (rc) {
fdo_pr_err("genl family registration failed: %d\n", rc);
return rc;
}
fdo_pr_info("genl family '%s' registered, version %u, family id %d\n",
    fdo_genl_family.name, fdo_genl_family.version,
    fdo_genl_family.id);
return 0;
}

void fdo_genl_unregister(void)
{
genl_unregister_family(&fdo_genl_family);
fdo_pr_info("genl family unregistered\n");
}

/* ------------------------------------------------------------------------- */
/* PR5 stub doit/dumpit shared by the seven not-yet-implemented commands.    */
/*                                                                            */
/* The ratelimit (printk_ratelimited default: 10 messages per 5s) is          */
/* deliberately generous so a misconfigured caller hammering an unsupported  */
/* command does not flood dmesg, but the FIRST hit is always visible. PRs    */
/* that implement a command MUST replace its eopnotsupp doit/dumpit wiring   */
/* with the real handler — the ratelimit hides duplicates but never the      */
/* first occurrence.                                                          */
/* ------------------------------------------------------------------------- */
int fdo_genl_eopnotsupp_doit(struct sk_buff *skb,
    struct genl_info *info)
{
printk_ratelimited(KERN_INFO FDO_DRV_NAME
   ": FDO_CMD_%u not yet supported in this build\n",
   info->genlhdr->cmd);
return -EOPNOTSUPP;
}
EXPORT_SYMBOL_GPL(fdo_genl_eopnotsupp_doit);

int fdo_genl_eopnotsupp_dumpit(struct sk_buff *skb,
       struct netlink_callback *cb)
{
u8 cmd = cb->nlh ?
((struct genlmsghdr *)nlmsg_data(cb->nlh))->cmd : 0;

printk_ratelimited(KERN_INFO FDO_DRV_NAME
   ": FDO_CMD_%u (dump) not yet supported in this build\n",
   cmd);
return -EOPNOTSUPP;
}
EXPORT_SYMBOL_GPL(fdo_genl_eopnotsupp_dumpit);

/* ------------------------------------------------------------------------- */
/* PR7 (M1.3) flow command handlers.                                          */
/*                                                                            */
/* These wire FDO_CMD_DUMP_FLOWS / GET_FLOW / FLUSH_FLOWS to the              */
/* rhashtable + RCU table created in fdo_flow.c. The wire format is FLAT      */
/* (T-M7-5): each dumped flow is its own NLM_F_MULTI message and GET_FLOW     */
/* replies with a single message, both carrying the FDO_FLOW_ATTR_* set at    */
/* the genl message top level — matching the flat fdo.yaml `flow` set and the */
/* idiomatic mainline one-object-per-message dump. Per-flow content:          */
/*   FDO_FLOW_ATTR_COOKIE     (u64)                                           */
/*   FDO_FLOW_ATTR_OFFLOADED  (u8)   — 1 = in silicon, 0 = SW path only      */
/*   FDO_FLOW_ATTR_HW_FLOW_ID (u32)  — opaque; emitted only when offloaded   */
/*   FDO_FLOW_ATTR_OIF        (u32)                                           */
/*   FDO_FLOW_ATTR_ACTION_FLAGS (u32)                                         */
/*   FDO_FLOW_ATTR_PACKETS    (u64)                                           */
/*   FDO_FLOW_ATTR_BYTES      (u64)                                           */
/*   FDO_FLOW_ATTR_LAST_SEEN_NS (u64)                                         */
/*                                                                            */
/* Stats are read under u64_stats_fetch_begin / retry inside fdo_flow.c so    */
/* 32-bit readers cannot see torn 64-bit values.                              */
/* ------------------------------------------------------------------------- */

int fdo_genl_fill_one_flow(struct sk_buff *skb, struct fdo_flow *f)
{
u64 packets, bytes, last_seen_ns;
unsigned int seq;
u16 l3proto;
int iplen;

/*
 * T-M7-5: emit the flow's attributes FLAT (no FDO_ATTR_FLOW wrapper).
 * Each dumped flow is its own NLM_F_MULTI message (dump_one_cb frames one
 * genlmsg per flow) and get-flow returns a single message, so these
 * attributes sit directly at the genl message top level — matching the
 * flat genetlink-legacy layout fdo.yaml declares and the idiomatic
 * mainline one-object-per-message dump shape. Callers own the genlmsg
 * header/cancel; this helper only appends attributes.
 */
if (nla_put_u64_64bit(skb, FDO_FLOW_ATTR_ID, f->cookie,
      FDO_FLOW_ATTR_UNSPEC))
goto nla_put_failure;
/*
 * Only a HW-backed flow has a meaningful id. A software-fallback flow
 * carries a counter value drawn from a space that overlaps real xarray
 * cookies, so emitting it let two different flows report the same
 * hw-flow-id and gave operators no way to tell an offloaded flow from
 * one the hardware refused. Report the state explicitly and omit the
 * id when it would be meaningless.
 */
if (nla_put_u8(skb, FDO_FLOW_ATTR_OFFLOADED, f->hw_backed ? 1 : 0))
goto nla_put_failure;
if (f->hw_backed &&
    nla_put_u32(skb, FDO_FLOW_ATTR_HW_FLOW_ID, f->hw_flow_id))
goto nla_put_failure;
if (nla_put_u32(skb, FDO_FLOW_ATTR_OIF, f->oif))
goto nla_put_failure;

/*
 * T-M7-2: emit the 5-tuple + ingress ifindex so op-mode
 * `show interfaces ethernet eth<n> offload fdo flows` can render each
 * flow and filter by interface (iif/oif) without a second lookup.
 * key.l3_proto is the internal FDO_FLOW_L3_* enum; the UAPI attr carries
 * the EtherType (ETH_P_IP / ETH_P_IPV6) the fdo.yaml spec documents.
 * src_ip/dst_ip are u8[16] with the v4 address packed into the first 4.
 * sport/dport are already __be16, so nla_put_be16() keeps them on the
 * wire in the big-endian order the spec declares.
 */
l3proto = (f->key.l3_proto == FDO_FLOW_L3_IPV6) ? ETH_P_IPV6 : ETH_P_IP;
iplen   = (f->key.l3_proto == FDO_FLOW_L3_IPV6) ? 16 : 4;
if (nla_put_u16(skb, FDO_FLOW_ATTR_L3_PROTO, l3proto))
goto nla_put_failure;
if (nla_put_u8(skb, FDO_FLOW_ATTR_L4_PROTO, f->key.l4_proto))
goto nla_put_failure;
if (nla_put(skb, FDO_FLOW_ATTR_SRC_IP, iplen, f->key.src_ip))
goto nla_put_failure;
if (nla_put(skb, FDO_FLOW_ATTR_DST_IP, iplen, f->key.dst_ip))
goto nla_put_failure;
if (nla_put_be16(skb, FDO_FLOW_ATTR_SPORT, f->key.sport))
goto nla_put_failure;
if (nla_put_be16(skb, FDO_FLOW_ATTR_DPORT, f->key.dport))
goto nla_put_failure;
if (nla_put_u32(skb, FDO_FLOW_ATTR_IIF, f->key.iif))
goto nla_put_failure;
if (nla_put_u8(skb, FDO_FLOW_ATTR_PORT_ID, f->key.port_id))
goto nla_put_failure;

do {
seq = u64_stats_fetch_begin(&f->stats.syncp);
packets      = f->stats.packets;
bytes        = f->stats.bytes;
last_seen_ns = f->stats.last_seen_ns;
} while (u64_stats_fetch_retry(&f->stats.syncp, seq));

if (nla_put_u64_64bit(skb, FDO_FLOW_ATTR_PACKETS, packets,
      FDO_FLOW_ATTR_UNSPEC))
goto nla_put_failure;
if (nla_put_u64_64bit(skb, FDO_FLOW_ATTR_BYTES, bytes,
      FDO_FLOW_ATTR_UNSPEC))
goto nla_put_failure;
if (nla_put_u64_64bit(skb, FDO_FLOW_ATTR_LAST_SEEN_NS, last_seen_ns,
      FDO_FLOW_ATTR_UNSPEC))
goto nla_put_failure;
if (nla_put_u64_64bit(skb, FDO_FLOW_ATTR_FIRST_SEEN_NS, f->first_seen_ns,
      FDO_FLOW_ATTR_UNSPEC))
goto nla_put_failure;

/*
 * Phase 1.1 telemetry: emit NAT/PAT rewrite metadata carried on the stored
 * flow (original 5-tuple remains in src-ip/dst-ip/sport/dport; translated
 * values are conditional on FDO_NATF_* bits so non-NAT dumps stay compact).
 */
if (f->key.nat_flags) {
	if (nla_put_u8(skb, FDO_FLOW_ATTR_NAT_FLAGS, f->key.nat_flags))
		goto nla_put_failure;
	if ((f->key.nat_flags & FDO_NATF_SNAT) &&
	    nla_put(skb, FDO_FLOW_ATTR_NAT_SRC_IP, iplen, f->key.nat_src_ip))
		goto nla_put_failure;
	if ((f->key.nat_flags & FDO_NATF_DNAT) &&
	    nla_put(skb, FDO_FLOW_ATTR_NAT_DST_IP, iplen, f->key.nat_dst_ip))
		goto nla_put_failure;
	if ((f->key.nat_flags & FDO_NATF_SPAT) &&
	    nla_put_be16(skb, FDO_FLOW_ATTR_NAT_SPORT, f->key.nat_sport))
		goto nla_put_failure;
	if ((f->key.nat_flags & FDO_NATF_DPAT) &&
	    nla_put_be16(skb, FDO_FLOW_ATTR_NAT_DPORT, f->key.nat_dport))
		goto nla_put_failure;
}

/*
 * VLAN CC-path flows have no per-key silicon counters, so their per-flow
 * packets/bytes above stay 0.  Attach the port's HW-forwarded aggregate
 * (delta since the port's first VLAN flow) so `show offload flow` can
 * tell a working offload from a dead one.
 */
if (f->key.vlan_edit_flags) {
u64 apkts, abytes;

if (!fdo_vlan_cc_agg_stats(f->key.port_id, &apkts, &abytes)) {
if (nla_put_u64_64bit(skb, FDO_FLOW_ATTR_AGG_PACKETS, apkts,
      FDO_FLOW_ATTR_UNSPEC) ||
    nla_put_u64_64bit(skb, FDO_FLOW_ATTR_AGG_BYTES, abytes,
      FDO_FLOW_ATTR_UNSPEC))
goto nla_put_failure;
}
}

return 0;

nla_put_failure:
return -EMSGSIZE;
}
EXPORT_SYMBOL_GPL(fdo_genl_fill_one_flow);

/*
 * The struct fdo_genl_dump_ctx layout (and its narrative on snapshot vs.
 * iter-threaded walks) is forward-declared up top alongside the kunit
 * helper prototypes so tests/fdo_test_genl.c can construct one without
 * needing a private copy of the type.
 */
int fdo_genl_dump_one_cb(struct fdo_flow *f, void *arg)
{
struct fdo_genl_dump_ctx *ctx = arg;
void *hdr;
int rc;

if (ctx->seen < ctx->start) {
ctx->seen++;
return 0;
}

/*
 * One flow == one NLM_F_MULTI genl message, attributes emitted FLAT.
 * This is the idiomatic mainline dump shape and matches the flat
 * fdo.yaml `flow` attribute-set (ynl decodes each message's top-level
 * attributes against that set). A failed genlmsg_put / fill means the
 * dump skb is full: stop the walk with -EMSGSIZE so the dumpit re-runs
 * from ctx->seen on the next netlink invocation.
 */
hdr = genlmsg_put(ctx->skb, ctx->portid, ctx->seq, &fdo_genl_family,
  NLM_F_MULTI, FDO_CMD_DUMP_FLOWS);
if (!hdr) {
ctx->err = -EMSGSIZE;
return -EMSGSIZE;
}

rc = fdo_genl_fill_one_flow(ctx->skb, f);
if (rc) {
genlmsg_cancel(ctx->skb, hdr);
ctx->err = rc;
return rc;
}

genlmsg_end(ctx->skb, hdr);
ctx->count++;
ctx->seen++;
return 0;
}
EXPORT_SYMBOL_GPL(fdo_genl_dump_one_cb);

static int fdo_genl_dump_flows_dumpit(struct sk_buff *skb,
      struct netlink_callback *cb)
{
struct fdo_flow_table *t = fdo_flow_default_table();
struct fdo_genl_dump_ctx ctx = { 0 };

if (!t)
return 0; /* table not initialised → empty dump */

ctx.skb    = skb;
ctx.start  = cb->args[0];
ctx.portid = NETLINK_CB(cb->skb).portid;
ctx.seq    = cb->nlh->nlmsg_seq;

/*
 * Emit as many flows as fit into this skb, one genl message each, then
 * let netlink call us again (cb->args[0] advanced past what we emitted).
 * When the walker emits nothing this round the table is exhausted (or a
 * later call has skipped every entry): returning 0 ends the dump and
 * netlink appends NLMSG_DONE. This naturally terminates on an empty
 * table — no header is written when count == 0 — so there is no infinite
 * dump the way a bare genlmsg_put per call would produce.
 */
fdo_flow_walk(t, fdo_genl_dump_one_cb, &ctx);

if (ctx.count == 0)
return ctx.err ? ctx.err : 0;

cb->args[0] = ctx.seen;
return skb->len;
}

/*
 * Extract the GET_FLOW cookie from a request.
 *
 * fdo.yaml declares get-flow on the `flow` attribute set with a flat
 * request [id], so `ynl --do get-flow --json '{"id": N}'` sends
 * FDO_FLOW_ATTR_ID directly after the genl header (same flat layout as the
 * reply and as every dump-flows message). The family registers one
 * top-level policy for every command (fdo_top_policy), so the genl core
 * parsed that attribute with FDO_ATTR_* numbering: FDO_FLOW_ATTR_ID and
 * FDO_ATTR_INFO share value 1, and attrs[1] is the flat id validated as an
 * opaque nest. Re-parse the message with the flow policy to validate it as
 * a u64. The legacy request with the id nested in FDO_ATTR_FLOW is still
 * accepted; attrs[FDO_ATTR_FLOW] is checked only when no flat id is present,
 * so the two encodings never read the same attribute.
 *
 * Non-static for the kunit suite (tests/fdo_test_genl.c).
 */
int fdo_genl_get_flow_cookie(const struct nlmsghdr *nlh, struct nlattr **attrs,
			     u64 *cookie, struct netlink_ext_ack *extack)
{
	struct nlattr *flow_tb[FDO_FLOW_ATTR_MAX + 1];
	int rc;

	if (!nlh || !attrs || !cookie)
		return -EINVAL;

	if (attrs[FDO_FLOW_ATTR_ID] && attrs[FDO_ATTR_FLOW]) {
		NL_SET_ERR_MSG(extack, "get-flow accepts either id or nested flow, not both");
		return -EINVAL;
	}
	if (attrs[FDO_FLOW_ATTR_ID]) {
		rc = nlmsg_parse_deprecated(nlh, GENL_HDRLEN, flow_tb,
					    FDO_FLOW_ATTR_MAX,
					    fdo_flow_policy, extack);
	} else if (attrs[FDO_ATTR_FLOW]) {
		rc = nla_parse_nested(flow_tb, FDO_FLOW_ATTR_MAX,
				      attrs[FDO_ATTR_FLOW], fdo_flow_policy,
				      extack);
	} else {
		NL_SET_ERR_MSG(extack, "get-flow requires a flow id");
		return -EINVAL;
	}
	if (rc)
		return rc;

	if (!flow_tb[FDO_FLOW_ATTR_ID]) {
		NL_SET_ERR_MSG(extack, "get-flow requires a flow id");
		return -EINVAL;
	}
	*cookie = nla_get_u64(flow_tb[FDO_FLOW_ATTR_ID]);
	return 0;
}
EXPORT_SYMBOL_GPL(fdo_genl_get_flow_cookie);

static int fdo_genl_get_flow_doit(struct sk_buff *skb, struct genl_info *info)
{
struct fdo_flow_table *t = fdo_flow_default_table();
struct fdo_flow *f;
struct sk_buff *rep;
u64 cookie;
void *hdr;
int rc;

if (!t)
return -ENOENT;

rc = fdo_genl_get_flow_cookie(info->nlhdr, info->attrs, &cookie,
      info->extack);
if (rc)
return rc;

rep = genlmsg_new(NLMSG_DEFAULT_SIZE, GFP_KERNEL);
if (!rep)
return -ENOMEM;

hdr = genlmsg_put_reply(rep, info, &fdo_genl_family, 0,
FDO_CMD_GET_FLOW);
if (!hdr) {
rc = -EMSGSIZE;
goto err;
}

rcu_read_lock();
f = fdo_flow_lookup(t, cookie);
if (!f) {
rcu_read_unlock();
rc = -ENOENT;
goto err_cancel;
}
rc = fdo_genl_fill_one_flow(rep, f);
rcu_read_unlock();
if (rc)
goto err_cancel;

genlmsg_end(rep, hdr);
return genlmsg_reply(rep, info);

err_cancel:
genlmsg_cancel(rep, hdr);
err:
nlmsg_free(rep);
return rc;
}

static int fdo_genl_flush_flows_doit(struct sk_buff *skb,
     struct genl_info *info)
{
	return fdo_flow_policy_revoke();
}

/* ------------------------------------------------------------------------- */
/* FDO_CMD_ENGAGE / FDO_CMD_DISENGAGE handlers                                */
/*                                                                            */
/* These commands engage/disengage the FDO hardware offload on a specific     */
/* FMan port. The port_id parameter is the hardware port ID (e.g., 0x10 for   */
/* eth3, 0x11 for eth4 on LS1046A).                                           */
/*                                                                            */
/* Unlike the debugfs bridge (vyos-offload-fdo), these handlers use the       */
/* proper fman_pcd_offload_engage()/disengage() API which correctly manages   */
/* BMI port state and doesn't corrupt the RX path.                            */
/* ------------------------------------------------------------------------- */
static int fdo_genl_engage_doit(struct sk_buff *skb, struct genl_info *info)
{
	struct net_device *dev;
	struct nlattr *port_attr;
	struct nlattr *fam_attr;
	u8 port_id;
	u8 fam_mask;
	int rc;

	port_attr = info->attrs[FDO_ATTR_PORT_ID];
	if (!port_attr)
		return -EINVAL;

	port_id = nla_get_u8(port_attr);

	/*
	 * FDO_ATTR_FAMILY_MASK selects which L3 families this port offloads
	 * (CLI `offload ipv4` / `offload ipv6`). Absent => both. The hardware
	 * layer publishes the mask after a successful engage. This is
	 * the only per-port policy: VLAN, NAT, PPPoE and bridge offload are
	 * automatic capabilities of an engaged port (global module-param kill
	 * switches), so engage carries nothing else.
	 */
	fam_attr = info->attrs[FDO_ATTR_FAMILY_MASK];
	fam_mask = fam_attr ? nla_get_u8(fam_attr) : (FDO_FAM_V4 | FDO_FAM_V6);
	if (!fam_mask || (fam_mask & ~(FDO_FAM_V4 | FDO_FAM_V6)))
		return -EINVAL;	/* engage with no/unknown family is nonsensical */

	/* T-M6-2 B3a / G5b: mixed-profile IRB engages bridge members as ROUTED
	 * on row 0 and attaches a secondary 16B L2_DA class on ETH HXS slot 0;
	 * legacy irb_mixed_profile=0 falls back to pure L2_DA on row 0. rtnl
	 * keeps membership and MACs stable across engage + class sync. */
	rtnl_lock();
	dev = fdo_hw_port_netdev(port_id);
	rc = fdo_hw_offload_engage_role(port_id,
			dev ? fdo_bridge_port_profile(dev) :
			      FMAN_PCD_FE_PROFILE_ROUTED, false, fam_mask);
	if (!rc && dev)
		fdo_bridge_sync_port_class(dev);
	rtnl_unlock();
	if (rc) {
		fdo_pr_err("genl: engage port 0x%02x failed: %d\n", port_id, rc);
		return rc;
	}

	/* CR-012: safe here -- plain genl doit process context, never called
	 * with flow_block_lock held. Must NOT be called from inside
	 * fdo_hw_offload_engage() itself (see fdo_hw_prewarm_egress_fq()). */
	fdo_hw_prewarm_egress_fq(port_id);
	fdo_bridge_kick();

	fdo_pr_info("genl: engaged port 0x%02x family_mask=0x%x\n",
		    port_id, fam_mask);
	return 0;
}

static int fdo_genl_disengage_doit(struct sk_buff *skb, struct genl_info *info)
{
struct nlattr *port_attr;
u8 port_id;
int rc;

port_attr = info->attrs[FDO_ATTR_PORT_ID];
if (!port_attr)
return -EINVAL;

port_id = nla_get_u8(port_attr);

rtnl_lock();
rc = fdo_hw_offload_disengage_admin(port_id);
rtnl_unlock();
if (rc)
return rc;

fdo_pr_info("genl: disengaged port 0x%02x\n", port_id);
return 0;
}

/* ------------------------------------------------------------------------- */
/* FDO_CMD_GET_PORT_STATS handler (per-interface HW vs CPU traffic split)    */
/* ------------------------------------------------------------------------- */
static void fdo_genl_collect_dev_hw_stats(struct net_device *dev,
					  struct rtnl_link_stats64 *hw)
{
	memset(hw, 0, sizeof(*hw));
	if (netif_is_bond_master(dev)) {
		struct net_device *sdev;
		struct list_head *iter;

		rcu_read_lock();
		iter = &dev->adj_list.lower;
		while ((sdev = netdev_next_lower_dev_rcu(dev, &iter)) != NULL)
			fdo_port_stats_get(sdev->ifindex, hw);
		rcu_read_unlock();
		return;
	}
	fdo_port_stats_get(dev->ifindex, hw);
}

static bool fdo_genl_dev_wants_port_stats(struct net_device *dev)
{
	u8 pid;

	if (dev->flags & IFF_LOOPBACK)
		return false;
	if (!fdo_hw_dev_port(dev, &pid))
		return true;
	if (fdo_port_stats_present(dev->ifindex))
		return true;
	if (netif_is_bond_master(dev)) {
		struct rtnl_link_stats64 hw;

		fdo_genl_collect_dev_hw_stats(dev, &hw);
		return (hw.rx_packets | hw.rx_bytes |
			hw.tx_packets | hw.tx_bytes) != 0;
	}
	return false;
}

static int fdo_genl_fill_one_port_stats(struct sk_buff *skb,
					struct net_device *dev)
{
	struct rtnl_link_stats64 tot, hw;
	u64 cpu_rx_pkts, cpu_rx_bytes, cpu_tx_pkts, cpu_tx_bytes;

	memset(&tot, 0, sizeof(tot));
	dev_get_stats(dev, &tot);
	fdo_genl_collect_dev_hw_stats(dev, &hw);

	cpu_rx_pkts  = tot.rx_packets > hw.rx_packets ?
		       tot.rx_packets - hw.rx_packets : 0;
	cpu_rx_bytes = tot.rx_bytes > hw.rx_bytes ?
		       tot.rx_bytes - hw.rx_bytes : 0;
	cpu_tx_pkts  = tot.tx_packets > hw.tx_packets ?
		       tot.tx_packets - hw.tx_packets : 0;
	cpu_tx_bytes = tot.tx_bytes > hw.tx_bytes ?
		       tot.tx_bytes - hw.tx_bytes : 0;

	if (nla_put_u32(skb, FDO_PORT_STATS_ATTR_IFINDEX, dev->ifindex) ||
	    nla_put_string(skb, FDO_PORT_STATS_ATTR_IFNAME, dev->name) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_HW_RX_PACKETS,
			      hw.rx_packets, FDO_PORT_STATS_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_HW_RX_BYTES,
			      hw.rx_bytes, FDO_PORT_STATS_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_HW_TX_PACKETS,
			      hw.tx_packets, FDO_PORT_STATS_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_HW_TX_BYTES,
			      hw.tx_bytes, FDO_PORT_STATS_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_CPU_RX_PACKETS,
			      cpu_rx_pkts, FDO_PORT_STATS_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_CPU_RX_BYTES,
			      cpu_rx_bytes, FDO_PORT_STATS_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_CPU_TX_PACKETS,
			      cpu_tx_pkts, FDO_PORT_STATS_ATTR_UNSPEC) ||
	    nla_put_u64_64bit(skb, FDO_PORT_STATS_ATTR_CPU_TX_BYTES,
			      cpu_tx_bytes, FDO_PORT_STATS_ATTR_UNSPEC))
		return -EMSGSIZE;

	return 0;
}

static int fdo_genl_get_port_stats_doit(struct sk_buff *skb,
					struct genl_info *info)
{
	struct net_device *dev;
	struct sk_buff *rep;
	void *hdr;
	u32 ifindex;
	int rc;

	if (!info->attrs[FDO_PORT_STATS_ATTR_IFINDEX])
		return -EINVAL;
	ifindex = nla_get_u32(info->attrs[FDO_PORT_STATS_ATTR_IFINDEX]);
	if (!ifindex)
		return -EINVAL;

	dev = dev_get_by_index(&init_net, (int)ifindex);
	if (!dev)
		return -ENODEV;

	rep = genlmsg_new(NLMSG_DEFAULT_SIZE, GFP_KERNEL);
	if (!rep) {
		dev_put(dev);
		return -ENOMEM;
	}

	hdr = genlmsg_put_reply(rep, info, &fdo_genl_family, 0,
				FDO_CMD_GET_PORT_STATS);
	if (!hdr) {
		nlmsg_free(rep);
		dev_put(dev);
		return -EMSGSIZE;
	}

	rc = fdo_genl_fill_one_port_stats(rep, dev);
	dev_put(dev);
	if (rc) {
		genlmsg_cancel(rep, hdr);
		nlmsg_free(rep);
		return rc;
	}

	genlmsg_end(rep, hdr);
	return genlmsg_reply(rep, info);
}

static int fdo_genl_get_port_stats_dumpit(struct sk_buff *skb,
					  struct netlink_callback *cb)
{
	struct net_device *dev;
	int idx = 0, start = (int)cb->args[0];

	rcu_read_lock();
	for_each_netdev_rcu(&init_net, dev) {
		void *hdr;

		if (!fdo_genl_dev_wants_port_stats(dev))
			continue;
		if (idx < start) {
			idx++;
			continue;
		}
		hdr = genlmsg_put(skb, NETLINK_CB(cb->skb).portid,
				  cb->nlh->nlmsg_seq, &fdo_genl_family,
				  NLM_F_MULTI, FDO_CMD_GET_PORT_STATS);
		if (!hdr)
			break;
		if (fdo_genl_fill_one_port_stats(skb, dev)) {
			genlmsg_cancel(skb, hdr);
			break;
		}
		genlmsg_end(skb, hdr);
		idx++;
	}
	rcu_read_unlock();

	cb->args[0] = idx;
	return skb->len;
}
