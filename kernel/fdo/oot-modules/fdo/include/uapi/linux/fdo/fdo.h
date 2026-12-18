/* SPDX-License-Identifier: GPL-2.0 */
/*
 * FDO generic-netlink UAPI.
 *
 * The kernel module exposes a single GENL family named "fdo" (version 1)
 * with three multicast groups (events, flows, sas).
 *
 * Per spec §7: there are NO FDO_CMD_FLOW_ADD / FDO_CMD_SA_ADD operations.
 * Flow and SA insertion go through nf_flow_table + xfrmdev_ops which is
 * what mainline drivers do. Operators talk to mainline subsystems; the
 * kernel routes the work to fdo.ko via callbacks. This is the inversion
 * that matters: the legacy stack made userspace push flows; the modern
 * stack lets the kernel pull them through standard infrastructure.
 *
 * See specs/fdo-rewrite-spec.md §7 for the full protocol.
 */
#ifndef _UAPI_LINUX_FDO_H
#define _UAPI_LINUX_FDO_H

#include <linux/types.h>

#define FDO_GENL_NAME           "fdo"
#define FDO_GENL_VERSION        1

/* Multicast groups */
#define FDO_MCGRP_EVENTS_NAME   "events"
#define FDO_MCGRP_FLOWS_NAME    "flows"
#define FDO_MCGRP_SAS_NAME      "sas"

enum fdo_genl_mcgrp {
    FDO_MCGRP_EVENTS,       /* lifecycle, MURAM, ucode errors */
    FDO_MCGRP_FLOWS,        /* flow add/del/evict events */
    FDO_MCGRP_SAS,          /* SA add/del/expire events */

    __FDO_MCGRP_MAX,
};
#define FDO_MCGRP_MAX (__FDO_MCGRP_MAX - 1)

/* Commands */
enum fdo_genl_cmd {
    FDO_CMD_UNSPEC,

    /* Query operations (CAP_NET_ADMIN) */
    FDO_CMD_GET_INFO,       /* version, capabilities, ucode info */
    FDO_CMD_GET_MURAM,      /* MURAM allocation report */
    FDO_CMD_DUMP_FLOWS,     /* dump all installed flows */
    FDO_CMD_GET_FLOW,       /* query single flow by id */
    FDO_CMD_DUMP_SAS,       /* dump all installed SAs */

    /* Control operations (CAP_NET_ADMIN) */
    FDO_CMD_FLUSH_FLOWS,    /* admin: remove all flows */
    FDO_CMD_FLUSH_SAS,      /* admin: remove all SAs */
    FDO_CMD_SET_POLICER,    /* exception-rate-limit configuration */
    FDO_CMD_ENGAGE,         /* engage offload on a port */
    FDO_CMD_DISENGAGE,      /* disengage offload on a port */
    FDO_CMD_GET_PORT_STATS, /* per-interface HW vs CPU traffic split */

    __FDO_CMD_MAX,
};
#define FDO_CMD_MAX (__FDO_CMD_MAX - 1)

/* Top-level attributes */
enum fdo_genl_attr {
    FDO_ATTR_UNSPEC,

    FDO_ATTR_INFO,          /* nested fdo_info_attr */
    FDO_ATTR_MURAM,         /* nested fdo_muram_attr */
    FDO_ATTR_FLOW,          /* nested fdo_flow_attr */
    FDO_ATTR_SA,            /* nested fdo_sa_attr */
    FDO_ATTR_EVENT,         /* nested fdo_event_attr */
    FDO_ATTR_POLICER,       /* nested fdo_policer_attr */
    FDO_ATTR_PORT_ID,       /* u8, hardware port ID for engage/disengage */
    FDO_ATTR_FAMILY_MASK,   /* u8, FDO_FAM_* bitmask on engage; absent => both */
    FDO_ATTR_PORT_STATS,    /* nested fdo_port_stats_attr */

    __FDO_ATTR_MAX,
};
#define FDO_ATTR_MAX (__FDO_ATTR_MAX - 1)

/*
 * Per-port offload family selection (FDO_ATTR_FAMILY_MASK on FDO_CMD_ENGAGE).
 * Selects which L3 families this port admits to hardware offload. Absent on
 * engage means both (back-compat with callers that predate the split). This
 * is the CLI `offload ipv4` / `offload ipv6` selector; a port engaged with
 * only FDO_FAM_V4 keeps IPv6 flows in software, and vice versa.
 *
 * Engage granularity is deliberately just (port, family mask): VLAN pop/push,
 * NAT, PPPoE and L2 bridge offload are automatic capabilities of an engaged
 * port, switched globally by the fdo.vlan_offload / nat44_offload /
 * nat66_offload / pppoe_offload / ipv6_hw_frag module parameters. There are no
 * per-port or per-L4 attributes.
 */
#define FDO_FAM_V4  (1u << 0)
#define FDO_FAM_V6  (1u << 1)

/* FDO_ATTR_INFO nested attributes */
enum fdo_info_attr {
    FDO_INFO_ATTR_UNSPEC,

    FDO_INFO_ATTR_DRIVER_VERSION,   /* string, e.g. "fdo 2.1.0" */
    FDO_INFO_ATTR_GENL_VERSION,     /* u32 */
    FDO_INFO_ATTR_UCODE_FAMILY,     /* u16 (e.g. 0x0210) */
    FDO_INFO_ATTR_UCODE_MAJOR,      /* u8 */
    FDO_INFO_ATTR_UCODE_MINOR,      /* u8 */
    FDO_INFO_ATTR_UCODE_PATCH,      /* u16 */
    FDO_INFO_ATTR_CAPABILITIES,     /* u64 bitmap */
    FDO_INFO_ATTR_NUM_FMAN,         /* u32 */
    FDO_INFO_ATTR_NUM_FLOWS,        /* u32 currently installed */
    FDO_INFO_ATTR_MAX_FLOWS,        /* u32 budget */
    FDO_INFO_ATTR_POLICY_EPOCH,     /* u64 monotonic policy/revocation epoch */
    FDO_INFO_ATTR_REVOKE_STATE,     /* u8 enum fdo_revoke_state */
    FDO_INFO_ATTR_UNRESOLVED_FLOWS, /* u32 unsettled HW/orphan count */
    FDO_INFO_ATTR_FALLBACK,         /* nested fdo_fallback_attr */

    __FDO_INFO_ATTR_MAX,
};
#define FDO_INFO_ATTR_MAX (__FDO_INFO_ATTR_MAX - 1)

/* FDO_INFO_ATTR_FALLBACK nested attributes (per-cause SW fallback counts) */
enum fdo_fallback_attr {
    FDO_FALLBACK_ATTR_UNSPEC,

    FDO_FALLBACK_ATTR_ADMISSION_GATE,     /* u64: offload_delay_ms / S6 volume */
    FDO_FALLBACK_ATTR_POLICY_FENCED,      /* u64: revocation fence / stale epoch */
    FDO_FALLBACK_ATTR_UNSUPPORTED_PROTO,  /* u64: non-TCP/UDP or non-IPv4/IPv6 */
    FDO_FALLBACK_ATTR_UNSUPPORTED_ACTION, /* u64: unsupported action / kill switch */
    FDO_FALLBACK_ATTR_NEIGH_UNRESOLVED,   /* u64: unresolved ARP/ND or bad MAC */
    FDO_FALLBACK_ATTR_PORT_UNENGAGED,     /* u64: port unengaged / family disabled */
    FDO_FALLBACK_ATTR_MAX_FLOWS,          /* u64: fdo.max_flows ceiling reached */
    FDO_FALLBACK_ATTR_HW_ERROR,           /* u64: preflight/HW/FE error / OOM */

    __FDO_FALLBACK_ATTR_MAX,
};
#define FDO_FALLBACK_ATTR_MAX (__FDO_FALLBACK_ATTR_MAX - 1)

/* Policy revocation completion state (FDO_INFO_ATTR_REVOKE_STATE, §3.1.1). */
enum fdo_revoke_state {
    FDO_REVOKE_IDLE = 0,        /* no revocation in progress, no unresolved state */
    FDO_REVOKE_FENCED = 1,      /* admission fenced, withdrawal in progress */
    FDO_REVOKE_RETIRED = 2,     /* both directions and in-flight work settled */
    FDO_REVOKE_CONTAINED = 3,   /* reserved: independently proven quarantine */
    FDO_REVOKE_UNRESOLVED = 4,  /* unsettled HW/orphan state; admission fenced */
};

/* FDO_ATTR_MURAM nested attributes */
enum fdo_muram_attr {
    FDO_MURAM_ATTR_UNSPEC,

    FDO_MURAM_ATTR_TOTAL_BYTES,     /* u32 */
    FDO_MURAM_ATTR_FREE_BYTES,      /* u32 */
    FDO_MURAM_ATTR_FLOW_TABLE_BYTES,/* u32 */

    __FDO_MURAM_ATTR_MAX,
};
#define FDO_MURAM_ATTR_MAX (__FDO_MURAM_ATTR_MAX - 1)

/* FDO_ATTR_FLOW nested attributes */
enum fdo_flow_attr {
    FDO_FLOW_ATTR_UNSPEC,

    FDO_FLOW_ATTR_ID,           /* u64 cookie (matches flow_offload) */
    FDO_FLOW_ATTR_L3_PROTO,     /* u16: ETH_P_IP | ETH_P_IPV6 */
    FDO_FLOW_ATTR_L4_PROTO,     /* u8 */
    FDO_FLOW_ATTR_SRC_IP,       /* binary, 4 or 16 bytes */
    FDO_FLOW_ATTR_DST_IP,       /* binary, 4 or 16 bytes */
    FDO_FLOW_ATTR_SPORT,        /* u16 NBO */
    FDO_FLOW_ATTR_DPORT,        /* u16 NBO */
    FDO_FLOW_ATTR_IIF,          /* u32 ifindex */
    FDO_FLOW_ATTR_OIF,          /* u32 ifindex */
    FDO_FLOW_ATTR_PACKETS,      /* u64 */
    FDO_FLOW_ATTR_BYTES,        /* u64 */
    FDO_FLOW_ATTR_LAST_SEEN_NS, /* u64 */
    FDO_FLOW_ATTR_HW_FLOW_ID,   /* u32, opaque; omitted when not offloaded */
    FDO_FLOW_ATTR_OFFLOADED,    /* u8, 1 = programmed into silicon */
    FDO_FLOW_ATTR_PORT_ID,      /* u8, FMan hardware port the flow lives on */
    FDO_FLOW_ATTR_AGG_PACKETS,  /* u64, VLAN CC flows only: HW-forwarded
				 * packet delta on the flow's port since the
				 * first VLAN flow was installed there */
    FDO_FLOW_ATTR_AGG_BYTES,    /* u64, ditto in bytes */
    FDO_FLOW_ATTR_FIRST_SEEN_NS,/* u64, host ktime_get_ns() at flow insert */
    FDO_FLOW_ATTR_NAT_FLAGS,    /* u8, FDO_NATF_* bitmask; omitted when 0 */
    FDO_FLOW_ATTR_NAT_SRC_IP,   /* binary, 4 or 16 B; present when SNAT set */
    FDO_FLOW_ATTR_NAT_DST_IP,   /* binary, 4 or 16 B; present when DNAT set */
    FDO_FLOW_ATTR_NAT_SPORT,    /* u16 NBO; present when SPAT set */
    FDO_FLOW_ATTR_NAT_DPORT,    /* u16 NBO; present when DPAT set */

    __FDO_FLOW_ATTR_MAX,
};
#define FDO_FLOW_ATTR_MAX (__FDO_FLOW_ATTR_MAX - 1)

/* NAT/PAT rewrite bitmask (FDO_FLOW_ATTR_NAT_FLAGS) */
#define FDO_NATF_SNAT           (1u << 0)
#define FDO_NATF_DNAT           (1u << 1)
#define FDO_NATF_SPAT           (1u << 2)
#define FDO_NATF_DPAT           (1u << 3)

/* FDO_ATTR_SA nested attributes */
enum fdo_sa_attr {
    FDO_SA_ATTR_UNSPEC,

    FDO_SA_ATTR_HW_SA_ID,       /* u32 */
    FDO_SA_ATTR_SPI,            /* u32 NBO */
    FDO_SA_ATTR_FAMILY,         /* u16: AF_INET | AF_INET6 */
    FDO_SA_ATTR_DST,            /* binary 4 or 16 bytes */
    FDO_SA_ATTR_REQID,          /* u32 */
    FDO_SA_ATTR_DIR,            /* u8: 0=in, 1=out */
    FDO_SA_ATTR_PACKETS,        /* u64 */
    FDO_SA_ATTR_BYTES,          /* u64 */

    __FDO_SA_ATTR_MAX,
};
#define FDO_SA_ATTR_MAX (__FDO_SA_ATTR_MAX - 1)

/* FDO_CMD_GET_PORT_STATS attributes (flat per-interface HW vs CPU split) */
enum fdo_port_stats_attr {
    FDO_PORT_STATS_ATTR_UNSPEC,

    FDO_PORT_STATS_ATTR_IFINDEX,        /* u32 */
    FDO_PORT_STATS_ATTR_IFNAME,         /* string (IFNAMSIZ) */
    FDO_PORT_STATS_ATTR_HW_RX_PACKETS,  /* u64 */
    FDO_PORT_STATS_ATTR_HW_RX_BYTES,    /* u64 */
    FDO_PORT_STATS_ATTR_HW_TX_PACKETS,  /* u64 */
    FDO_PORT_STATS_ATTR_HW_TX_BYTES,    /* u64 */
    FDO_PORT_STATS_ATTR_CPU_RX_PACKETS, /* u64 */
    FDO_PORT_STATS_ATTR_CPU_RX_BYTES,   /* u64 */
    FDO_PORT_STATS_ATTR_CPU_TX_PACKETS, /* u64 */
    FDO_PORT_STATS_ATTR_CPU_TX_BYTES,   /* u64 */

    __FDO_PORT_STATS_ATTR_MAX,
};
#define FDO_PORT_STATS_ATTR_MAX (__FDO_PORT_STATS_ATTR_MAX - 1)

/* FDO_ATTR_EVENT nested attributes (multicast) */
enum fdo_event_attr {
    FDO_EVENT_ATTR_UNSPEC,

    FDO_EVENT_ATTR_TYPE,        /* u32, see fdo_event_type */
    FDO_EVENT_ATTR_TIMESTAMP_NS,/* u64 */
    FDO_EVENT_ATTR_FLOW_ID,     /* u64 (optional) */
    FDO_EVENT_ATTR_SA_ID,       /* u32 (optional) */
    FDO_EVENT_ATTR_REASON,      /* u32 (optional) */
    FDO_EVENT_ATTR_MESSAGE,     /* string (optional) */

    __FDO_EVENT_ATTR_MAX,
};
#define FDO_EVENT_ATTR_MAX (__FDO_EVENT_ATTR_MAX - 1)

enum fdo_event_type {
    FDO_EVENT_READY = 1,
    FDO_EVENT_GOING_DOWN,
    FDO_EVENT_FLOW_ADDED,
    FDO_EVENT_FLOW_REMOVED,
    FDO_EVENT_FLOW_EVICTED,
    FDO_EVENT_TABLE_FULL,
    FDO_EVENT_UCODE_ERROR,
    FDO_EVENT_SA_ADDED,
    FDO_EVENT_SA_REMOVED,
    FDO_EVENT_SA_EXPIRED,
};

/* FDO_ATTR_POLICER nested attributes */
enum fdo_policer_attr {
    FDO_POLICER_ATTR_UNSPEC,

    FDO_POLICER_ATTR_PORT_ID,       /* u8 */
    FDO_POLICER_ATTR_RATE_BPS,      /* u32 */
    FDO_POLICER_ATTR_BURST_BYTES,   /* u32 */

    __FDO_POLICER_ATTR_MAX,
};
#define FDO_POLICER_ATTR_MAX (__FDO_POLICER_ATTR_MAX - 1)

/* Capability bits (FDO_INFO_ATTR_CAPABILITIES) */
#define FDO_CAP_IPV4            (1ULL << 0)
#define FDO_CAP_IPV6            (1ULL << 1)
#define FDO_CAP_NAT             (1ULL << 2)
#define FDO_CAP_PAT             (1ULL << 3)
#define FDO_CAP_BRIDGE          (1ULL << 4)
#define FDO_CAP_MULTICAST       (1ULL << 5)
#define FDO_CAP_VLAN            (1ULL << 6)
#define FDO_CAP_ESP_OFFLOAD     (1ULL << 7)
#define FDO_CAP_POLICER         (1ULL << 8)

#endif /* _UAPI_LINUX_FDO_H */
