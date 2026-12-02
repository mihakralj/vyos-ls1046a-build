/* Host ASan/UBSan test for ask_bridge_nf_filtered() hook classification. */
#include <assert.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include <stddef.h>

#define IS_ENABLED(x) 1
#define CONFIG_NETFILTER_FAMILY_BRIDGE 1
#define CONFIG_NF_TABLES 1
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define BIT(n) (1U << (n))
#define NF_ACCEPT 1
#define NF_DROP 0
#define NFT_REG_VERDICT 0
#define NFT_JUMP (-3)

enum {
	NF_BR_PRE_ROUTING = 0,
	NF_BR_LOCAL_IN = 1,
	NF_BR_FORWARD = 2,
	NF_BR_LOCAL_OUT = 3,
	NF_BR_POST_ROUTING = 4,
	NF_INET_NUMHOOKS = 5,
};

enum nf_hook_ops_type {
	NF_HOOK_OP_UNDEFINED = 0,
	NF_HOOK_OP_NF_TABLES = 1,
	NF_HOOK_OP_BPF = 2,
	NF_HOOK_OP_NFT_FT = 3,
};

enum nf_br_hook_priorities {
	NF_BR_PRI_FIRST = INT_MIN,
	NF_BR_PRI_NAT_DST_BRIDGED = -300,
	NF_BR_PRI_FILTER_BRIDGED = -200,
	NF_BR_PRI_BRNF = 0,
	NF_BR_PRI_NAT_DST_OTHER = 100,
	NF_BR_PRI_FILTER_OTHER = 200,
	NF_BR_PRI_NAT_SRC = 300,
	NF_BR_PRI_LAST = INT_MAX,
};

struct nf_hook_ops {
	enum nf_hook_ops_type hook_ops_type;
	unsigned int hooknum;
	int priority;
	void *priv;
};

/* Minimal nf_tables model: base chain -> rule list -> fixed-size exprs. */
struct list_head { struct list_head *next, *prev; };
#define list_for_each_entry_rcu(pos, head, member)				\
	for (pos = (const void *)((const char *)(head)->next -			\
				  offsetof(typeof(*pos), member));		\
	     &pos->member != (head);						\
	     pos = (const void *)((const char *)pos->member.next -		\
				  offsetof(typeof(*pos), member)))

struct nft_expr_type { const char *name; };
struct nft_expr_ops { const struct nft_expr_type *type; };
struct nft_immediate_expr {
	struct { struct { int code; } verdict; } data;
	unsigned char dreg;
};
struct nft_expr { const struct nft_expr_ops *ops; struct nft_immediate_expr imm; };
#define nft_expr_priv(e) ((const void *)&(e)->imm)

struct nft_rule { struct list_head list; unsigned int genmask; unsigned int n; struct nft_expr e[3]; };
#define nft_is_active(net, r) ((void)(net), (r)->genmask == 0)
#define nft_rule_for_each_expr(expr, last, rule) \
	for ((expr) = (rule)->e, (last) = (rule)->e + (rule)->n; (expr) != (last); (expr)++)

struct nft_chain { struct list_head rules; };
struct nft_base_chain { unsigned char policy; struct nft_chain chain; };
#define nft_base_chain(c) \
	((const struct nft_base_chain *)((const char *)(c) - offsetof(struct nft_base_chain, chain)))

static const struct nft_expr_type counter_t = { "counter" }, imm_t = { "immediate" }, meta_t = { "meta" };
static const struct nft_expr_ops counter_ops = { &counter_t }, imm_ops = { &imm_t }, meta_ops = { &meta_t };

static void rule_add(struct nft_base_chain *bc, struct nft_rule *r)
{
	struct list_head *h = &bc->chain.rules;

	r->list.next = h;
	r->list.prev = h->prev;
	h->prev->next = &r->list;
	h->prev = &r->list;
}

static void chain_init(struct nft_base_chain *bc, unsigned char policy)
{
	memset(bc, 0, sizeof(*bc));
	bc->policy = policy;
	bc->chain.rules.next = bc->chain.rules.prev = &bc->chain.rules;
}

struct nf_hook_entries {
	unsigned int num_hook_entries;
	struct nf_hook_ops *ops[8];
};

static inline struct nf_hook_ops **
nf_hook_entries_get_hook_ops(const struct nf_hook_entries *e)
{
	return (struct nf_hook_ops **)e->ops;
}

struct netns_nf {
	struct nf_hook_entries *hooks_bridge[NF_INET_NUMHOOKS];
};

struct net {
	struct netns_nf nf;
};

static struct net init_net;
static const struct nf_hook_ops ask_bridge_nf_ops = {
	.hook_ops_type = NF_HOOK_OP_UNDEFINED,
	.hooknum = NF_BR_FORWARD,
	.priority = NF_BR_PRI_LAST,
};

static void rcu_read_lock(void) {}
static void rcu_read_unlock(void) {}
#define rcu_dereference(p) (p)
#define READ_ONCE(x) (x)

#include "br_nf_body.h"

int main(void)
{
	struct nf_hook_entries pre = {}, fwd = {}, post = {};
	struct nf_hook_ops brnf_pre = { NF_HOOK_OP_UNDEFINED, NF_BR_PRE_ROUTING, NF_BR_PRI_BRNF, NULL };
	struct nf_hook_ops brnf_fwd = { NF_HOOK_OP_UNDEFINED, NF_BR_FORWARD, NF_BR_PRI_BRNF, NULL };
	struct nf_hook_ops brnf_post = { NF_HOOK_OP_UNDEFINED, NF_BR_POST_ROUTING, NF_BR_PRI_LAST, NULL };
	struct nft_base_chain bc;
	struct nft_rule r_inactive = { .genmask = 1, .n = 1, .e = { { &meta_ops, {} } } };
	struct nft_rule r_vyos_default = {
		.n = 2, .e = { { &counter_ops, {} }, { &imm_ops, { { { NF_ACCEPT } }, NFT_REG_VERDICT } } },
	};
	struct nft_rule r_jump = { .n = 1, .e = { { &imm_ops, { { { NFT_JUMP } }, NFT_REG_VERDICT } } } };
	struct nft_rule r_match = {
		.n = 2, .e = { { &meta_ops, {} }, { &imm_ops, { { { NF_DROP } }, NFT_REG_VERDICT } } },
	};
	struct nf_hook_ops nft_fwd = { NF_HOOK_OP_NF_TABLES, NF_BR_FORWARD, 0, &bc.chain };
	struct nf_hook_ops bpf_pre = { NF_HOOK_OP_BPF, NF_BR_PRE_ROUTING, 0, NULL };
	struct nf_hook_ops ebt_fwd = { NF_HOOK_OP_UNDEFINED, NF_BR_FORWARD, NF_BR_PRI_FILTER_BRIDGED, NULL };
	struct nf_hook_ops ebt_nat = { NF_HOOK_OP_UNDEFINED, NF_BR_POST_ROUTING, NF_BR_PRI_NAT_SRC, NULL };

	/* 1. Empty hooks -> allowed */
	memset(&init_net, 0, sizeof(init_net));
	assert(!ask_bridge_nf_filtered());

	/* 2. Only ask_bridge_nf_ops + default br_netfilter hooks -> allowed */
	pre.num_hook_entries = 1;
	pre.ops[0] = &brnf_pre;
	fwd.num_hook_entries = 2;
	fwd.ops[0] = &brnf_fwd;
	fwd.ops[1] = (struct nf_hook_ops *)&ask_bridge_nf_ops;
	post.num_hook_entries = 1;
	post.ops[0] = &brnf_post;
	init_net.nf.hooks_bridge[NF_BR_PRE_ROUTING] = &pre;
	init_net.nf.hooks_bridge[NF_BR_FORWARD] = &fwd;
	init_net.nf.hooks_bridge[NF_BR_POST_ROUTING] = &post;
	assert(!ask_bridge_nf_filtered());

	/* 3. nftables bridge chain with a matching rule -> filtered */
	chain_init(&bc, NF_ACCEPT);
	rule_add(&bc, &r_match);
	fwd.ops[2] = &nft_fwd;
	fwd.num_hook_entries = 3;
	assert(ask_bridge_nf_filtered());
	fwd.num_hook_entries = 2;
	assert(!ask_bridge_nf_filtered());

	/* 3b. nftables no-op chains (VyOS default-action accept) -> allowed */
	fwd.num_hook_entries = 3;
	chain_init(&bc, NF_ACCEPT);			/* empty, policy accept */
	assert(!ask_bridge_nf_filtered());
	rule_add(&bc, &r_inactive);			/* uncommitted rule ignored */
	rule_add(&bc, &r_vyos_default);		/* counter accept */
	rule_add(&bc, &r_match);			/* unreachable */
	assert(!ask_bridge_nf_filtered());

	/* 3c. policy drop, leading jump (state-policy), or leading match -> filtered */
	chain_init(&bc, NF_DROP);
	assert(ask_bridge_nf_filtered());
	chain_init(&bc, NF_ACCEPT);
	rule_add(&bc, &r_jump);
	rule_add(&bc, &r_vyos_default);
	assert(ask_bridge_nf_filtered());
	chain_init(&bc, NF_ACCEPT);
	rule_add(&bc, &r_match);
	rule_add(&bc, &r_vyos_default);
	assert(ask_bridge_nf_filtered());
	fwd.num_hook_entries = 2;
	assert(!ask_bridge_nf_filtered());

	/* 4. BPF bridge hook -> filtered */
	pre.ops[1] = &bpf_pre;
	pre.num_hook_entries = 2;
	assert(ask_bridge_nf_filtered());
	pre.num_hook_entries = 1;
	assert(!ask_bridge_nf_filtered());

	/* 5. ebtables filter hook -> filtered */
	fwd.ops[2] = &ebt_fwd;
	fwd.num_hook_entries = 3;
	assert(ask_bridge_nf_filtered());
	fwd.num_hook_entries = 2;

	/* 6. ebtables POST_ROUTING NAT hook -> filtered */
	post.ops[1] = &ebt_nat;
	post.num_hook_entries = 2;
	assert(ask_bridge_nf_filtered());

	puts("ask_bridge_nf_guard: PASS");
	return 0;
}
