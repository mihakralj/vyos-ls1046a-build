// SPDX-License-Identifier: GPL-2.0
/* Host fault tests for the extracted PPPoE snapshot and publication paths. */
#include <arpa/inet.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define ETH_ALEN 6
#define ETH_P_IP 0x0800
#define ETH_P_IPV6 0x86dd
#define ETH_P_8021Q 0x8100
#define ETH_P_8021AD 0x88a8
#define ETH_P_PPP_SES 0x8864
#define VLAN_VID_MASK 0x0fff
#define NF_FLOW_TABLE_ENCAP_MAX 2
#define FLOW_OFFLOAD_DIR_MAX 2
#define FLOW_OFFLOAD_XMIT_DIRECT 1
#define FDO_PPPOE_DECAP 1
#define FDO_PPPOE_ENCAP 2
#define FDO_FE_KEY_SIZE_DUAL 50
#define FDO_FE_KEY_SIZE_G4_UDP 49
#define FDO_FLOW_L3_IPV4 0
#define FDO_FLOW_L3_IPV6 1
#define FDO_FAM_V4 1
#define FDO_FAM_V6 2
#define FDO_VLANF_POP 1
#define FDO_VLANF_PUSH 2
#define FDO_VLANF_PPPOE_STRIP 4
#define FDO_VLANF_PPPOE_INSERT 8
#define FDO_VLANF_PUSH2 16
#define FDO_VLANF_HW_MASK 15
#define FDO_IPSEC_OH_PORT 0x05
#define FDO_IPSEC_MIN_MTU 576
#define FMAN_PCD_VLANF_FRAG_DISABLE 0x10
#define FDO_FALLBACK_UNSUPPORTED_ACTION 0
#define FDO_MAX_BOND_PEERS 4
#define ARPHRD_PPP 512
#define NETREG_REGISTERED 1
#define NETREG_UNREGISTERING 2
#define BIT(n) (1U << (n))
#define READ_ONCE(x) (x)
#define __aligned(n) __attribute__((aligned(n)))
#define container_of(ptr, type, member) \
	((type *)((char *)(ptr) - offsetof(type, member)))
#define virt_addr_valid(ptr) ((ptr) != NULL)
#define lockdep_assert_held(lock) ((void)(lock))
#define fdo_pr_warn(...) ((void)0)
#define fdo_pr_dbg(...) ((void)0)

struct net_device {
	int ifindex, type, reg_state;
	u8 port;
	bool running;
	u8 dev_addr[ETH_ALEN] __aligned(2);
};

enum net_device_path_type {
	DEV_PATH_ETHERNET, DEV_PATH_VLAN, DEV_PATH_BRIDGE, DEV_PATH_PPPOE,
	DEV_PATH_DSA,
};

struct net_device_path {
	enum net_device_path_type type;
	const struct net_device *dev;
	struct {
		u16 id, proto;
		u8 h_dest[ETH_ALEN] __aligned(2);
	} encap;
};

struct net_device_path_stack {
	int num_paths;
	struct net_device_path path[5];
};

#include "fdo_pppoe_info.h"

struct fdo_flow_key {
	u8 l3_proto, l4_proto, port_id, nat_flags, vlan_edit_flags, table_idx;
	u8 next_hop_mac[ETH_ALEN], egress_mac[ETH_ALEN];
	u8 nat_src_ip[16], nat_dst_ip[16];
	u32 nh_ifindex;
	u8 nh_ip[16];
	u8 nh_family;
	u8 tnl_type, tnl_hdr_len, tnl_hdr[40];
	u16 nat_sport, nat_dport, egress_mtu, vlan_ingress_vid;
	u16 vlan_push_tci, vlan_push_tpid, vlan_push_tci2, vlan_push_tpid2;
	u16 pppoe_push_sid, in_xfrm_tag;
	struct fdo_pppoe_info pppoe_session;
	u64 pppoe_session_epoch;
	u32 ceetm_classid;
	u64 xfrm_id, in_xfrm_id, xfrm_policy_epoch;
	int oif_phys_ifindex;
	u8 n_bond_peers;
	u8 bond_peer_pids[FDO_MAX_BOND_PEERS];
	u8 bond_peer_tidx[FDO_MAX_BOND_PEERS];
} __attribute__((packed));

struct flow_offload_tuple {
	int dir, iifidx, xmit_type;
	u8 encap_num, in_vlan_ingress;
	struct { u16 proto, id; } encap[NF_FLOW_TABLE_ENCAP_MAX];
	struct {
		int ifidx, hw_ifidx;
		u8 h_dest[ETH_ALEN] __aligned(2);
		u8 h_source[ETH_ALEN] __aligned(2);
	} out;
};

struct flow_offload {
	struct { struct flow_offload_tuple tuple; } tuplehash[2];
};

struct fman {};
struct fdo_hw_pcd {};
struct fman_pcd_fe_flow_action {
	u8 key[FDO_FE_KEY_SIZE_DUAL], key_size, table_idx;
	u8 next_hop_mac[ETH_ALEN], egress_mac[ETH_ALEN];
	u8 nat_flags, nat_sip[16], nat_dip[16], vlan_flags;
	u16 eth_type, egress_mtu, nat_sport, nat_dport;
	u16 vlan_ingress_vid, vlan_push_tci, vlan_push_tpid, vlan_push_tci2;
	u16 vlan_push_tpid2, pppoe_sid, sec_plcr_pp_no;
	u32 enq_off, tx_fqid;
	u64 owner_token;
	bool dscp_fq_map, dscp_pcp_map, sec_police;
	u8 dscp_pcp_port;
};

enum fdo_hw_dir { FDO_HW_DIR_FWD };
struct fdo_flow_table {};
struct fdo_flow { u64 fe_token; bool hw_backed; };

static const u8 source_mac[ETH_ALEN] __aligned(2) = { 2, 0, 0, 0, 0, 7 };
static const u8 peer_mac[ETH_ALEN] __aligned(2) = { 2, 0, 0, 0, 0, 9 };
static struct net_device session_dev = {
	.ifindex = 12, .type = ARPHRD_PPP, .reg_state = NETREG_REGISTERED,
	.running = true,
};
static struct net_device physical_dev = {
	.ifindex = 7, .port = 0x11, .reg_state = NETREG_REGISTERED,
	.running = true, .dev_addr = { 2, 0, 0, 0, 0, 7 },
};
static struct net_device vlan_dev = {
	.ifindex = 10, .reg_state = NETREG_REGISTERED, .running = true,
	.dev_addr = { 2, 0, 0, 0, 0, 7 },
};
static struct net_device other_dev = {
	.ifindex = 8, .reg_state = NETREG_REGISTERED, .running = true,
	.dev_addr = { 2, 0, 0, 0, 0, 7 },
};
static struct net_device_path_stack live_path;
static bool path_live = true, pppoe_enabled = true, sessions_usable = true;
static bool session_port_enabled = true, fdo_ipv6_hw_frag = true;
static bool fdo_vlan_push_only = true, sw_live, model_error;
static bool fdo_qinq_offload, fdo_dscp_pcp_offload;
static u8 session_family = FDO_FAM_V4;
static u64 session_epoch = 4;
static unsigned int publications, withdrawals, dev_refs, rcu_depth;
static int init_net, fdo_flow_lifecycle_lock;
static struct fman fm;
static struct fdo_hw_pcd hardware;
static struct fdo_flow current_flow;
static struct fman_pcd_fe_flow_action last_action;

static void ether_addr_copy(u8 *dst, const u8 *src)
{
	memcpy(dst, src, ETH_ALEN);
}

static bool ether_addr_equal(const u8 *a, const u8 *b)
{
	return memcmp(a, b, ETH_ALEN) == 0;
}

static bool is_zero_ether_addr(const u8 *addr)
{
	const u8 zero[ETH_ALEN] = {};

	return ether_addr_equal(addr, zero);
}

static void rcu_read_lock(void) { rcu_depth++; }
static void rcu_read_unlock(void) { rcu_depth--; }
static bool netif_running(const struct net_device *dev) { return dev->running; }

static struct net_device *dev_get_by_index_rcu(void *net, int ifindex)
{
	if (!rcu_depth)
		model_error = true;
	return ifindex == session_dev.ifindex ? &session_dev : NULL;
}

static struct net_device *dev_get_by_index(void *net, int ifindex)
{
	if (ifindex != physical_dev.ifindex)
		return NULL;
	dev_refs++;
	return &physical_dev;
}

static void dev_put(struct net_device *dev) { dev_refs--; }

static int dev_fill_forward_path(const struct net_device *dev, const u8 *daddr,
				 struct net_device_path_stack *stack)
{
	if (!rcu_depth || dev != &session_dev || !is_zero_ether_addr(daddr))
		model_error = true;
	if (!path_live)
		return -ENODEV;
	*stack = live_path;
	return 0;
}

static bool fdo_pppoe_session_is_current(u64 epoch)
{
	return sessions_usable && epoch == session_epoch;
}

static int fdo_fe_flow_remove_one_retain(const struct fdo_flow_key *key,
					u64 cookie, u64 fe_token,
					const char *reason)
{
	(void)key; (void)cookie; (void)fe_token; (void)reason;
	return 0;
}

static bool fdo_pppoe_sessions_usable(void) { return sessions_usable; }
static bool fdo_hw_pppoe_offload_armed(void) { return pppoe_enabled; }
static bool fdo_hw_pppoe_offload_armed_port(u8 port)
{
	return pppoe_enabled && session_port_enabled && port == physical_dev.port;
}
static u8 fdo_hw_port_family_mask(u8 port) { return session_family; }
static int fdo_dpaa_get_fman_port_id(struct net_device *dev, u8 *port)
{
	*port = dev->port;
	return 0;
}
static bool fdo_hw_vlan_offload_armed_port(u8 port) { return true; }
static bool fdo_hw_nat44_offload_armed(void) { return true; }
static bool fdo_hw_nat66_offload_armed(void) { return true; }
static u8 fdo_flow_hw_port(const struct fdo_flow_key *key)
{
	return key->in_xfrm_id ? FDO_IPSEC_OH_PORT : key->port_id;
}
static struct net_device *
fdo_find_push_vlan_dev_rcu(struct net_device *base, const struct fdo_flow_key *key)
{
	(void)base; (void)key;
	return NULL;
}
static bool fdo_vlan_port_dscp_pcp_homogeneous(const struct net_device *phys,
					       const struct net_device *egress,
					       bool *has_map)
{
	(void)phys; (void)egress;
	*has_map = false;
	return true;
}
static void fdo_fallback_inc(int reason) { (void)reason; }
static int fdo_dscp_pcp_decide(bool homogeneous, int port_state)
{
	(void)homogeneous;
	return port_state;
}
static struct fman *fdo_hw_get_fman(void) { return &fm; }
static int fman_pcd_dscp_pcp_port_state(struct fman *owner, u8 port)
{
	(void)owner; (void)port;
	return 0;	/* no DSCP->PCP map owner */
}
static bool fdo_hw_sec_plcr_get(u8 *pp_no) { (void)pp_no; return false; }
static u64 xfrm_fwd_policy_epoch(void) { return 1; }
static bool fdo_xfrm_id_live(u64 id) { return true; }
static bool fdo_xfrm_in_id_live(u64 id) { return true; }
static int fdo_xfrm_in_flow_check(u64 id, u16 tag, u64 policy_epoch) { return 0; }
static u8 fdo_flow_key_nh_family(const struct fdo_flow_key *key)
{
	return key->nh_family ? (u8)(key->nh_family - 1) : key->l3_proto;
}
static int fdo_hw_flow_family_ok(u8 port, const struct fdo_flow_key *key) { return 0; }
static int fdo_hw_flow_publish_begin(const struct fdo_flow_key *key, unsigned long enq_off,
				     struct fdo_hw_pcd **guard, struct fman **owner)
{
	*guard = &hardware;
	*owner = &fm;
	return 0;
}
static void fdo_hw_flow_publish_end(struct fdo_hw_pcd *guard) {}
static bool fdo_hw_tx_fqid_live_locked(struct fdo_hw_pcd *guard, u32 tx_fqid)
{
	(void)guard; (void)tx_fqid;
	return true;
}
static unsigned long fdo_hw_get_enq_fe_off(void) { return 1; }
static int fdo_hw_flow_get_sink_fqid(u32 hw_id, u32 *fqid)
{
	*fqid = 2;
	return 0;
}
static u8 fdo_hw_get_udp_class(u8 port) { (void)port; return 0; }
static void fdo_fe_build_key_g4_udp(const struct fdo_flow_key *key, u8 *buf)
{
	(void)key;
	memset(buf, 0, FDO_FE_KEY_SIZE_G4_UDP);
}
static void fdo_fe_build_key_dual(const struct fdo_flow_key *key, u8 *buf)
{
	memset(buf, 0, FDO_FE_KEY_SIZE_DUAL);
}
static int fdo_fe_flow_publish(struct fman *owner, u8 port, const u8 *key,
			       struct fman_pcd_fe_flow_action *action)
{
	if (rcu_depth)
		model_error = true;
	publications++;
	last_action = *action;
	return 0;
}

/* G10 CEETM (4ec2fb73): a session device with a software qdisc stays in software;
 * no CEETM egress here, so no DSCP map */
static bool session_soft_qdisc;
static bool fdo_hw_dev_has_soft_qdisc(u32 ifindex) { return session_soft_qdisc && ifindex == (u32)session_dev.ifindex; }
static int fdo_xfrm_flow_fqid(u64 id, u8 in_port, u32 *fqid) { return -EOPNOTSUPP; }	/* no IPsec here */
static bool is_vlan_dev(const struct net_device *dev) { (void)dev; return false; }
static struct net_device *vlan_dev_real_dev(const struct net_device *dev) { return (struct net_device *)dev; }
static bool dpaa_ceetm_classid_is_live(struct net_device *dev, u32 classid) { (void)dev; (void)classid; return false; }
static bool dpaa_ceetm_dscp_map_active(struct net_device *dev) { (void)dev; return false; }
#include "fdo_pppoe_port_body.h"
#include "fdo_pppoe_cookie_body.h"
#include "fdo_pppoe_path_body.h"
#include "fdo_fe_insert_body.h"
#include "fdo_flow_fe_install_body.h"

static int fdo_flow_insert_owned_identified(struct fdo_flow_table *table,
		u64 cookie, const struct fdo_flow_key *key, u32 oif,
		u32 flags, enum fdo_hw_dir dir, u64 generation, u32 *hw_id,
		u64 *fe_token)
{
	current_flow.fe_token = 23;
	current_flow.hw_backed = true;
	sw_live = true;
	*hw_id = 1;
	*fe_token = current_flow.fe_token;
	return 0;
}
static struct fdo_flow *fdo_flow_lookup(struct fdo_flow_table *table, u64 cookie)
{
	return sw_live ? &current_flow : NULL;
}
static bool fdo_flow_gen_is_current(struct fdo_flow_table *table, u64 cookie,
				    u64 generation)
{
	return true;
}
static bool fdo_flow_token_is_current(struct fdo_flow_table *table, u64 cookie,
				      u64 token)
{
	return sw_live && current_flow.fe_token == token;
}
static int fdo_flow_remove_owned_identified(struct fdo_flow_table *table,
					    u64 cookie, u64 generation,
					    u64 token)
{
	sw_live = false;
	return 0;
}
static bool fdo_policy_epoch_is_current(u64 epoch)
{
	return epoch != 0;
}
static bool fdo_neigh_epoch_current(int ifindex, u8 l3_proto, const u8 *ip, u64 epoch)
{
	(void)ifindex; (void)l3_proto; (void)ip; (void)epoch;
	return true;
}
static int fdo_neigh_republish_fenced(struct fdo_flow_table *t, u64 cookie,
				      const struct fdo_flow_key *key, u32 oif,
				      u32 action_flags, enum fdo_hw_dir dir,
				      u64 generation, u64 policy_epoch,
				      u64 neigh_epoch, bool check_neigh);
static bool fdo_flow_gen_tombstone_if_current(struct fdo_flow_table *table,
					      u64 cookie, u64 generation)
{
	return true;
}
static void fdo_flow_gen_release(struct fdo_flow_table *table, u64 cookie,
				 u64 generation)
{
}
static void fdo_policy_note_unresolved(u32 count, bool identity_lost)
{
}
static int fdo_flow_withdraw_owned(struct fdo_flow_table *table, u64 cookie,
		u64 generation, u64 token, const struct fdo_flow_key *key,
		bool hw_backed, const char *what, bool *superseded)
{
	withdrawals++;
	sw_live = false;
	return 0;
}

#include "fdo_neigh_republish_body.h"

#define CHECK(condition) do { \
	if (!(condition)) { \
		fprintf(stderr, "%s:%d: failed: %s\n", __func__, __LINE__, #condition); \
		return 1; \
	} \
} while (0)

static void make_path(bool tagged)
{
	struct net_device_path *p;

	memset(&live_path, 0, sizeof(live_path));
	p = &live_path.path[live_path.num_paths++];
	p->type = DEV_PATH_PPPOE;
	p->dev = &session_dev;
	p->encap.proto = htons(ETH_P_PPP_SES);
	p->encap.id = 42;
	ether_addr_copy(p->encap.h_dest, peer_mac);
	if (tagged) {
		p = &live_path.path[live_path.num_paths++];
		p->type = DEV_PATH_VLAN;
		p->dev = &vlan_dev;
		p->encap.proto = htons(ETH_P_8021Q);
		p->encap.id = 100;
	}
	p = &live_path.path[live_path.num_paths++];
	p->type = DEV_PATH_ETHERNET;
	p->dev = &physical_dev;
}

static void make_flow(struct flow_offload *flow, bool tagged)
{
	struct flow_offload_tuple *out, *in;

	memset(flow, 0, sizeof(*flow));
	out = &flow->tuplehash[0].tuple;
	in = &flow->tuplehash[1].tuple;
	out->dir = 0;
	in->dir = 1;
	out->xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	out->out.ifidx = session_dev.ifindex;
	out->out.hw_ifidx = physical_dev.ifindex;
	ether_addr_copy(out->out.h_dest, peer_mac);
	ether_addr_copy(out->out.h_source, source_mac);
	in->iifidx = physical_dev.ifindex;
	in->encap_num = tagged ? 2 : 1;
	in->encap[0].proto = htons(ETH_P_PPP_SES);
	in->encap[0].id = 42;
	if (tagged) {
		in->encap[1].proto = htons(ETH_P_8021Q);
		in->encap[1].id = 100;
	}
}

static int test_cookie_and_snapshot(void)
{
	struct flow_offload flow;
	struct fdo_pppoe_info encap, decap;
	struct fdo_flow_key key = { .l3_proto = FDO_FLOW_L3_IPV4 };

	make_flow(&flow, false);
	make_path(false);
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[0].tuple,
				    &encap) == FDO_PPPOE_ENCAP);
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[1].tuple,
				    &decap) == FDO_PPPOE_DECAP);
	CHECK(memcmp(&encap, &decap, sizeof(encap)) == 0);
	CHECK(encap.session_ifindex == session_dev.ifindex);
	CHECK(encap.ifindex == physical_dev.ifindex);
	key.pppoe_session = decap;
	key.pppoe_session_epoch = session_epoch;
	CHECK(fdo_pppoe_path_current(&key));

	flow.tuplehash[0].tuple.xmit_type = 0;
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[1].tuple,
				    &decap) == FDO_PPPOE_DECAP);
	key.pppoe_session = decap;
	CHECK(!fdo_pppoe_path_current(&key));
	flow.tuplehash[0].tuple.xmit_type = FLOW_OFFLOAD_XMIT_DIRECT;
	flow.tuplehash[0].tuple.out.hw_ifidx = other_dev.ifindex;
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[1].tuple,
				    &decap) == FDO_PPPOE_DECAP);
	key.pppoe_session = decap;
	CHECK(!fdo_pppoe_path_current(&key));

	make_flow(&flow, true);
	make_path(true);
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[0].tuple,
				    &encap) == FDO_PPPOE_ENCAP);
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[1].tuple,
				    &decap) == FDO_PPPOE_DECAP);
	CHECK(memcmp(&encap, &decap, sizeof(encap)) == 0);
	CHECK(encap.vid == 100);
	key.pppoe_session = decap;
	CHECK(fdo_pppoe_path_current(&key));
	return 0;
}

static int test_live_path_validation(void)
{
	struct flow_offload flow;
	struct fdo_pppoe_info info;
	struct fdo_flow_key key = { .l3_proto = FDO_FLOW_L3_IPV4 };

	make_flow(&flow, true);
	make_path(true);
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[0].tuple,
				    &info) == FDO_PPPOE_ENCAP);
	key.pppoe_session = info;
	key.pppoe_session_epoch = session_epoch;
	CHECK(fdo_pppoe_path_current(&key));

	path_live = false;
	CHECK(!fdo_pppoe_path_current(&key));
	path_live = true;
	session_soft_qdisc = true;
	CHECK(!fdo_pppoe_path_current(&key));
	session_soft_qdisc = false;
	live_path.path[0].encap.id++;
	CHECK(!fdo_pppoe_path_current(&key));
	live_path.path[0].encap.id--;
	live_path.path[0].encap.h_dest[5]++;
	CHECK(!fdo_pppoe_path_current(&key));
	live_path.path[0].encap.h_dest[5]--;
	live_path.path[1].encap.id++;
	CHECK(!fdo_pppoe_path_current(&key));
	live_path.path[1].encap.id--;
	live_path.path[1].encap.proto = htons(ETH_P_8021AD);
	CHECK(!fdo_pppoe_path_current(&key));
	live_path.path[1].encap.proto = htons(ETH_P_8021Q);
	vlan_dev.dev_addr[5]++;
	CHECK(!fdo_pppoe_path_current(&key));
	vlan_dev.dev_addr[5]--;
	live_path.path[2].dev = &other_dev;
	CHECK(!fdo_pppoe_path_current(&key));
	live_path.path[2].dev = &physical_dev;
	live_path.path[1].type = DEV_PATH_BRIDGE;
	CHECK(!fdo_pppoe_path_current(&key));
	live_path.path[1].type = DEV_PATH_VLAN;
	live_path.path[1].dev = NULL;
	CHECK(!fdo_pppoe_path_current(&key));
	live_path.path[1].dev = &vlan_dev;

	session_dev.running = false;
	CHECK(!fdo_pppoe_path_current(&key));
	session_dev.running = true;
	session_dev.reg_state = NETREG_UNREGISTERING;
	CHECK(!fdo_pppoe_path_current(&key));
	session_dev.reg_state = NETREG_REGISTERED;
	session_dev.type = 1;
	CHECK(!fdo_pppoe_path_current(&key));
	session_dev.type = ARPHRD_PPP;
	key.pppoe_session.session_ifindex++;
	CHECK(!fdo_pppoe_path_current(&key));
	key.pppoe_session.session_ifindex--;
	session_epoch++;
	CHECK(!fdo_pppoe_path_current(&key));
	session_epoch--;
	sessions_usable = false;
	CHECK(!fdo_pppoe_path_current(&key));
	sessions_usable = true;
	session_family = FDO_FAM_V6;
	CHECK(!fdo_pppoe_path_current(&key));
	key.l3_proto = FDO_FLOW_L3_IPV6;
	CHECK(fdo_pppoe_path_current(&key));
	key.l3_proto = FDO_FLOW_L3_IPV4;
	session_family = FDO_FAM_V4;
	session_port_enabled = false;
	CHECK(!fdo_pppoe_path_current(&key));
	session_port_enabled = true;

	make_path(false);
	CHECK(!fdo_pppoe_path_current(&key));
	key.pppoe_session.vid = 0;
	CHECK(fdo_pppoe_path_current(&key));
	key.pppoe_session.sid = 0;
	CHECK(!fdo_pppoe_path_current(&key));
	CHECK(!rcu_depth && !dev_refs && !model_error);
	return 0;
}

static int test_direct_and_replay_publication(void)
{
	struct fdo_flow_table table;
	struct flow_offload flow;
	struct fdo_pppoe_info info;
	struct fdo_flow_key key = {
		.l3_proto = FDO_FLOW_L3_IPV4, .port_id = 0x10,
		.pppoe_push_sid = 42,
	};
	unsigned int before, previous_withdrawals;
	const u8 flags[] = { FDO_VLANF_PPPOE_STRIP, FDO_VLANF_PPPOE_INSERT };

	make_flow(&flow, false);
	make_path(false);
	CHECK(fdo_flow_cookie_pppoe((unsigned long)&flow.tuplehash[0].tuple,
				    &info) == FDO_PPPOE_ENCAP);
	key.pppoe_session = info;
	key.pppoe_session_epoch = session_epoch;
	for (unsigned int i = 0; i < sizeof(flags); i++) {
		struct fdo_flow_key replay = key;

		key.vlan_edit_flags = replay.vlan_edit_flags = flags[i];
		CHECK(fdo_flow_fe_install(&key, 1, NULL, 11, 12) == 0);
		CHECK(last_action.vlan_flags == flags[i]);
		CHECK(fdo_neigh_republish(&table, 11, &replay, 7, 0,
					  FDO_HW_DIR_FWD, 1, 1) == 0);
		before = publications;
		previous_withdrawals = withdrawals;
		path_live = false;
		CHECK(fdo_flow_fe_install(&key, 1, NULL, 11, 12) == -EOPNOTSUPP);
		CHECK(fdo_neigh_republish(&table, 11, &replay, 7, 0,
					  FDO_HW_DIR_FWD, 1, 1) == -EOPNOTSUPP);
		CHECK(publications == before && withdrawals == previous_withdrawals + 1);
		CHECK(!sw_live);
		path_live = true;
	}
	path_live = false;
	key.vlan_edit_flags = 0;
	CHECK(fdo_flow_fe_install(&key, 1, NULL, 11, 12) == 0);
	key.vlan_edit_flags = FDO_VLANF_POP;
	CHECK(fdo_flow_fe_install(&key, 1, NULL, 11, 12) == 0);
	CHECK(!rcu_depth && !dev_refs && !model_error);
	return 0;
}

int main(void)
{
	if (test_cookie_and_snapshot() || test_live_path_validation() ||
	    test_direct_and_replay_publication())
		return 1;
	puts("PPPoE live-path snapshot and direct/replay admission: passed");
	return 0;
}
