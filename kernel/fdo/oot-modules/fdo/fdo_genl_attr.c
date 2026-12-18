// SPDX-License-Identifier: GPL-2.0
/*
 * FDO - Generic netlink attribute policies
 *
 * Defines the nla_policy tables referenced by fdo_genl.c. Per spec v0.7 §7,
 * all top-level attributes are NLA_NESTED containers; the inner policies
 * validate the contents of each nested block.
 */

#include <linux/module.h>
#include <net/netlink.h>
#include <uapi/linux/fdo/fdo.h>
#include "include/fdo_internal.h"

/* Top-level: every command's payload is a single nested container. */
const struct nla_policy fdo_top_policy[FDO_ATTR_MAX + 1] = {
[FDO_ATTR_INFO]    = { .type = NLA_NESTED },
[FDO_ATTR_MURAM]   = { .type = NLA_NESTED },
[FDO_ATTR_FLOW]    = { .type = NLA_NESTED },
[FDO_ATTR_SA]      = { .type = NLA_NESTED },
[FDO_ATTR_EVENT]   = { .type = NLA_NESTED },
[FDO_ATTR_POLICER]     = { .type = NLA_NESTED },
[FDO_ATTR_PORT_ID]     = { .type = NLA_U8 },
[FDO_ATTR_FAMILY_MASK] = { .type = NLA_U8 },
[FDO_ATTR_PORT_STATS]  = { .type = NLA_NESTED },
};

const struct nla_policy fdo_fallback_policy[FDO_FALLBACK_ATTR_MAX + 1] = {
[FDO_FALLBACK_ATTR_ADMISSION_GATE]     = { .type = NLA_U64 },
[FDO_FALLBACK_ATTR_POLICY_FENCED]      = { .type = NLA_U64 },
[FDO_FALLBACK_ATTR_UNSUPPORTED_PROTO]  = { .type = NLA_U64 },
[FDO_FALLBACK_ATTR_UNSUPPORTED_ACTION] = { .type = NLA_U64 },
[FDO_FALLBACK_ATTR_NEIGH_UNRESOLVED]   = { .type = NLA_U64 },
[FDO_FALLBACK_ATTR_PORT_UNENGAGED]     = { .type = NLA_U64 },
[FDO_FALLBACK_ATTR_MAX_FLOWS]          = { .type = NLA_U64 },
[FDO_FALLBACK_ATTR_HW_ERROR]           = { .type = NLA_U64 },
};
EXPORT_SYMBOL_GPL(fdo_fallback_policy);

const struct nla_policy fdo_info_policy[FDO_INFO_ATTR_MAX + 1] = {
[FDO_INFO_ATTR_DRIVER_VERSION] = { .type = NLA_NUL_STRING, .len = 31 },
[FDO_INFO_ATTR_GENL_VERSION]   = { .type = NLA_U32 },
[FDO_INFO_ATTR_UCODE_FAMILY]   = { .type = NLA_U16 },
[FDO_INFO_ATTR_UCODE_MAJOR]    = { .type = NLA_U8 },
[FDO_INFO_ATTR_UCODE_MINOR]    = { .type = NLA_U8 },
[FDO_INFO_ATTR_UCODE_PATCH]    = { .type = NLA_U16 },
[FDO_INFO_ATTR_CAPABILITIES]   = { .type = NLA_U64 },
[FDO_INFO_ATTR_NUM_FMAN]       = { .type = NLA_U32 },
[FDO_INFO_ATTR_NUM_FLOWS]      = { .type = NLA_U32 },
[FDO_INFO_ATTR_MAX_FLOWS]      = { .type = NLA_U32 },
[FDO_INFO_ATTR_POLICY_EPOCH]   = { .type = NLA_U64 },
[FDO_INFO_ATTR_REVOKE_STATE]   = { .type = NLA_U8 },
[FDO_INFO_ATTR_UNRESOLVED_FLOWS] = { .type = NLA_U32 },
[FDO_INFO_ATTR_FALLBACK]       = NLA_POLICY_NESTED(fdo_fallback_policy),
};
EXPORT_SYMBOL_GPL(fdo_info_policy);

/*
 * The fdo_top_policy and fdo_flow_policy tables are referenced by the kunit
 * suite (PR9 / M1.5) — the genl_attr coverage tests build hand-rolled nlattr
 * streams and validate them through nla_validate_nested(). Other policy
 * tables (muram, sa, event, policer) become exportable when their respective
 * subsystem PRs need them; for now they live only inside fdo.ko's address
 * space.
 */
EXPORT_SYMBOL_GPL(fdo_top_policy);
EXPORT_SYMBOL_GPL(fdo_flow_policy);

const struct nla_policy fdo_muram_policy[FDO_MURAM_ATTR_MAX + 1] = {
[FDO_MURAM_ATTR_TOTAL_BYTES]      = { .type = NLA_U32 },
[FDO_MURAM_ATTR_FREE_BYTES]       = { .type = NLA_U32 },
[FDO_MURAM_ATTR_FLOW_TABLE_BYTES] = { .type = NLA_U32 },
};

const struct nla_policy fdo_flow_policy[FDO_FLOW_ATTR_MAX + 1] = {
[FDO_FLOW_ATTR_ID]           = { .type = NLA_U64 },
[FDO_FLOW_ATTR_L3_PROTO]     = { .type = NLA_U16 },
[FDO_FLOW_ATTR_L4_PROTO]     = { .type = NLA_U8 },
[FDO_FLOW_ATTR_SRC_IP]       = { .type = NLA_BINARY, .len = 16 },
[FDO_FLOW_ATTR_DST_IP]       = { .type = NLA_BINARY, .len = 16 },
[FDO_FLOW_ATTR_SPORT]        = { .type = NLA_U16 },
[FDO_FLOW_ATTR_DPORT]        = { .type = NLA_U16 },
[FDO_FLOW_ATTR_IIF]          = { .type = NLA_U32 },
[FDO_FLOW_ATTR_OIF]          = { .type = NLA_U32 },
[FDO_FLOW_ATTR_PACKETS]      = { .type = NLA_U64 },
[FDO_FLOW_ATTR_BYTES]        = { .type = NLA_U64 },
[FDO_FLOW_ATTR_LAST_SEEN_NS] = { .type = NLA_U64 },
[FDO_FLOW_ATTR_HW_FLOW_ID]   = { .type = NLA_U32 },
/*
 * T-M7-2/T-M7-5 added these to the emitted flow attr stream; they must be
 * policied so a strict nla_parse() of our own fill output does not reject
 * them as unsupported (NLA_UNSPEC under NL_VALIDATE_STRICT -> -EINVAL).
 */
[FDO_FLOW_ATTR_OFFLOADED]   = { .type = NLA_U8 },
[FDO_FLOW_ATTR_PORT_ID]     = { .type = NLA_U8 },
[FDO_FLOW_ATTR_AGG_PACKETS]   = { .type = NLA_U64 },
[FDO_FLOW_ATTR_AGG_BYTES]     = { .type = NLA_U64 },
[FDO_FLOW_ATTR_FIRST_SEEN_NS] = { .type = NLA_U64 },
[FDO_FLOW_ATTR_NAT_FLAGS]     = { .type = NLA_U8 },
[FDO_FLOW_ATTR_NAT_SRC_IP]    = { .type = NLA_BINARY, .len = 16 },
[FDO_FLOW_ATTR_NAT_DST_IP]    = { .type = NLA_BINARY, .len = 16 },
[FDO_FLOW_ATTR_NAT_SPORT]     = { .type = NLA_U16 },
[FDO_FLOW_ATTR_NAT_DPORT]     = { .type = NLA_U16 },
};

const struct nla_policy fdo_sa_policy[FDO_SA_ATTR_MAX + 1] = {
[FDO_SA_ATTR_HW_SA_ID] = { .type = NLA_U32 },
[FDO_SA_ATTR_SPI]      = { .type = NLA_U32 },
[FDO_SA_ATTR_FAMILY]   = { .type = NLA_U16 },
[FDO_SA_ATTR_DST]      = { .type = NLA_BINARY, .len = 16 },
[FDO_SA_ATTR_REQID]    = { .type = NLA_U32 },
[FDO_SA_ATTR_DIR]      = { .type = NLA_U8 },
[FDO_SA_ATTR_PACKETS]  = { .type = NLA_U64 },
[FDO_SA_ATTR_BYTES]    = { .type = NLA_U64 },
};

const struct nla_policy fdo_event_policy[FDO_EVENT_ATTR_MAX + 1] = {
[FDO_EVENT_ATTR_TYPE]         = { .type = NLA_U32 },
[FDO_EVENT_ATTR_TIMESTAMP_NS] = { .type = NLA_U64 },
[FDO_EVENT_ATTR_FLOW_ID]      = { .type = NLA_U64 },
[FDO_EVENT_ATTR_SA_ID]        = { .type = NLA_U32 },
[FDO_EVENT_ATTR_REASON]       = { .type = NLA_U32 },
[FDO_EVENT_ATTR_MESSAGE]      = { .type = NLA_NUL_STRING },
};

const struct nla_policy fdo_policer_policy[FDO_POLICER_ATTR_MAX + 1] = {
[FDO_POLICER_ATTR_PORT_ID]     = { .type = NLA_U8 },
[FDO_POLICER_ATTR_RATE_BPS]    = { .type = NLA_U32 },
[FDO_POLICER_ATTR_BURST_BYTES] = { .type = NLA_U32 },
};

/*
 * Per-operation request policies (FDO-MASTER-PLAN §4.7).
 * Each genl_ops entry supplies its own policy and maxattr under strict
 * validation so commands never share one top-level attribute namespace
 * (avoiding the FDO_FLOW_ATTR_ID == FDO_ATTR_INFO == 1 collision).
 */
const struct nla_policy fdo_no_attr_policy[2] = {
	[0] = { .type = NLA_REJECT },
	[1] = { .type = NLA_REJECT },
};

const struct nla_policy fdo_get_flow_op_policy[FDO_ATTR_FLOW + 1] = {
	[FDO_FLOW_ATTR_ID] = { .type = NLA_U64 },
	[FDO_ATTR_FLOW]    = NLA_POLICY_NESTED(fdo_flow_policy),
};

const struct nla_policy fdo_set_policer_op_policy[FDO_ATTR_POLICER + 1] = {
	[FDO_POLICER_ATTR_PORT_ID]     = { .type = NLA_U8 },
	[FDO_POLICER_ATTR_RATE_BPS]    = { .type = NLA_U32 },
	[FDO_POLICER_ATTR_BURST_BYTES] = { .type = NLA_U32 },
	[FDO_ATTR_POLICER]             = NLA_POLICY_NESTED(fdo_policer_policy),
};

const struct nla_policy fdo_engage_op_policy[FDO_ATTR_FAMILY_MASK + 1] = {
	[FDO_ATTR_PORT_ID]     = { .type = NLA_U8 },
	[FDO_ATTR_FAMILY_MASK] = { .type = NLA_U8 },
};

const struct nla_policy fdo_disengage_op_policy[FDO_ATTR_PORT_ID + 1] = {
	[FDO_ATTR_PORT_ID] = { .type = NLA_U8 },
};

const struct nla_policy fdo_port_stats_policy[FDO_PORT_STATS_ATTR_MAX + 1] = {
	[FDO_PORT_STATS_ATTR_IFINDEX]        = { .type = NLA_U32 },
	[FDO_PORT_STATS_ATTR_IFNAME]         = { .type = NLA_NUL_STRING, .len = 15 },
	[FDO_PORT_STATS_ATTR_HW_RX_PACKETS]  = { .type = NLA_U64 },
	[FDO_PORT_STATS_ATTR_HW_RX_BYTES]    = { .type = NLA_U64 },
	[FDO_PORT_STATS_ATTR_HW_TX_PACKETS]  = { .type = NLA_U64 },
	[FDO_PORT_STATS_ATTR_HW_TX_BYTES]    = { .type = NLA_U64 },
	[FDO_PORT_STATS_ATTR_CPU_RX_PACKETS] = { .type = NLA_U64 },
	[FDO_PORT_STATS_ATTR_CPU_RX_BYTES]   = { .type = NLA_U64 },
	[FDO_PORT_STATS_ATTR_CPU_TX_PACKETS] = { .type = NLA_U64 },
	[FDO_PORT_STATS_ATTR_CPU_TX_BYTES]   = { .type = NLA_U64 },
};
EXPORT_SYMBOL_GPL(fdo_port_stats_policy);

const struct nla_policy fdo_get_port_stats_op_policy[FDO_PORT_STATS_ATTR_IFINDEX + 1] = {
	[FDO_PORT_STATS_ATTR_IFINDEX] = { .type = NLA_U32 },
};
