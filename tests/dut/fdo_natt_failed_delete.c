// SPDX-License-Identifier: GPL-2.0
/* Host harness: a NAT-T slot whose delete failed is not handed to another SA.
 * The FMan side is a model of fman_pcd_fe_natt_add/del() (F-343): deleting the
 * last slot unlinks the record first and only then runs the barrier. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef u32 __be32;
typedef u16 __be16;
#define U16_MAX 0xffff
#define BIT(n) (1U << (n))
#define GFP_KERNEL 0
#define READ_ONCE(x) (x)
#define AF_INET 2
#define FDO_IPSEC_MAX_WAN_MTU 9000
#define FMAN_PCD_FE_OWNER_FDO 1
#define FDO_FE_KEY_SIZE_DUAL 40
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))

struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(n) struct list_head n = { &(n), &(n) }
static void list_add(struct list_head *n, struct list_head *h)
{ n->next = h->next; n->prev = h; h->next->prev = n; h->next = n; }
static void list_del(struct list_head *n) { n->next->prev = n->prev; n->prev->next = n->next; }
static void list_del_init(struct list_head *n) { list_del(n); n->next = n->prev = n; }
static bool list_empty(const struct list_head *h) { return h->next == h; }
#define list_entry(p, t, m) container_of(p, t, m)
#define list_for_each_entry(p, h, m) \
	for (p = list_entry((h)->next, __typeof__(*p), m); &p->m != (h); \
	     p = list_entry(p->m.next, __typeof__(*p), m))
#define list_for_each_entry_safe(p, n, h, m) \
	for (p = list_entry((h)->next, __typeof__(*p), m), \
	     n = list_entry(p->m.next, __typeof__(*p), m); &p->m != (h); \
	     p = n, n = list_entry(n->m.next, __typeof__(*n), m))

struct net_device { unsigned int mtu; };
struct fman { int unused; };
struct caam_esp_sa { u32 fqid; };

#include "root_type.h"

struct work_struct { int queued; };

struct fdo_xfrm_sa {
	struct list_head esp_list;
	struct work_struct work;
	struct caam_esp_sa *sec;
	struct net_device *dev;
	bool natt, esp_record_live, natt_del_failed, in_release_deferred;
	u8 family, wan_port, natt_in_table_idx, natt_in_slot;
	__be16 sport, dport;
	union { __be32 saddr; __be32 saddr6[4]; };
	union { __be32 daddr; __be32 daddr6[4]; };
	__be32 spi;
	u64 esp_fe_token;
	struct fdo_xfrm_in_natt_root *in_natt_root;
};

static LIST_HEAD(fdo_xfrm_esp_sas);
static LIST_HEAD(fdo_xfrm_in_natt_roots);
static int fdo_xfrm_lock, fdo_walk_wq;
static void spin_lock_bh(int *l) { (void)l; }
static void spin_unlock_bh(int *l) { (void)l; }
static void queue_work(int wq, struct work_struct *w) { (void)wq; w->queued++; }
static void *kzalloc(size_t n, int f) { (void)f; return calloc(1, n); }
static void kfree(void *p) { free(p); }
static struct fman fm;
static struct fman *fdo_hw_get_fman(void) { return &fm; }
static u32 caam_esp_sa_fqid(struct caam_esp_sa *s) { return s->fqid; }
static u64 tokens;
static u64 fman_pcd_fe_alloc_token(void) { return ++tokens; }
static bool fdo_xfrm_addr_eq(u8 f, const __be32 *a, const __be32 *b)
{ (void)f; return !memcmp(a, b, 16); }
static void fdo_xfrm_addr_copy(u8 f, __be32 *a, const __be32 *b) { (void)f; memcpy(a, b, 16); }
static void fdo_xfrm_build_natt_key(u8 idx, u8 family, const __be32 *s, const __be32 *d,
				    __be16 sp, __be16 dp, u8 *key, u8 *len)
{
	(void)idx; (void)family; (void)s; (void)d; (void)sp; (void)dp;
	memset(key, 0, FDO_FE_KEY_SIZE_DUAL);
	*len = FDO_FE_KEY_SIZE_DUAL;
}

static struct { bool live; u64 token; u16 mask; u32 spi[16]; } rec;
static bool poisoned;
static int failing;	/* barriers that will still fail */
static int barrier(void)
{
	if (failing) {
		failing--;
		poisoned = true;
		return -EBUSY;
	}
	poisoned = false;
	return 0;
}

static int fman_pcd_fe_natt_add(struct fman *f, u8 port, u8 idx, const u8 *key, u8 len,
				u32 owner, u64 token, u32 spi, u32 fqid, u8 *slot)
{
	int i, rc = poisoned ? barrier() : 0;

	(void)f; (void)port; (void)idx; (void)key; (void)len; (void)owner; (void)fqid;
	if (rc)
		return rc;
	if (!rec.live) {
		memset(&rec, 0, sizeof(rec));
		rec.live = true;
		rec.token = token;
	} else if (rec.token != token) {
		return -EEXIST;
	}
	for (i = 0; i < 16 && ((rec.mask & BIT(i)) || rec.spi[i]); i++)
		;
	if (i == 16)
		return -ENOSPC;
	rec.mask |= BIT(i);
	rec.spi[i] = spi;
	*slot = i;
	return 0;
}

static int fman_pcd_fe_natt_del(struct fman *f, u8 port, u8 idx, const u8 *key, u8 len,
				u32 owner, u64 token, u8 slot)
{
	int rc = poisoned ? barrier() : 0;

	(void)f; (void)port; (void)idx; (void)key; (void)len; (void)owner;
	if (rc)
		return rc;
	if (!rec.live)
		return 0;
	if (rec.token != token)
		return -ESTALE;
	rec.mask &= ~BIT(slot);
	if (!rec.mask) {
		rec.live = false;
		return barrier();
	}
	rc = barrier();
	if (!rc)
		rec.spi[slot] = 0;
	return rc;
}

#include "natt.h"

static struct net_device dev = { 1500 };
static struct caam_esp_sa sec = { 7 };
static struct fdo_xfrm_sa sa(u32 spi)
{
	return (struct fdo_xfrm_sa){ .dev = &dev, .sec = &sec, .natt = true,
		.family = AF_INET, .wan_port = 0x10, .spi = spi, .saddr = 1, .daddr = 2 };
}
#define ADD(s) fdo_xfrm_in_natt_add_locked(&(s))
#define DEL(s) fdo_xfrm_in_natt_del_locked(&(s))
#define CLEAN() assert(!rec.live && list_empty(&fdo_xfrm_esp_sas) && \
		       list_empty(&fdo_xfrm_in_natt_roots))

int main(void)
{
	struct fdo_xfrm_sa a = sa(1), b = sa(2), c = sa(3);

	/* The only SA's delete fails once: the next add completes it. */
	assert(!ADD(a));
	failing = 1;
	assert(DEL(a) == -EBUSY);
	assert(!ADD(c));
	assert(!a.in_natt_root && !a.esp_fe_token && !a.esp_record_live);
	assert(!DEL(a));			/* late retry of the owner */
	assert(rec.live && rec.spi[c.natt_in_slot] == 3 && c.in_natt_root->used_mask);
	assert(!DEL(c));
	CLEAN();

	/* It keeps failing: the new SA stays in software, nothing is shared. */
	a = sa(1); c = sa(3);
	assert(!ADD(a));
	failing = 3;
	assert(DEL(a) == -EBUSY);
	assert(ADD(c) == -EBUSY && !c.in_natt_root && !c.esp_fe_token);
	assert(a.in_natt_root);
	failing = 0;
	assert(!DEL(a));
	CLEAN();

	/* Another SA still uses the record. */
	a = sa(1); b = sa(2); c = sa(3);
	assert(!ADD(a) && !ADD(b) && a.in_natt_root == b.in_natt_root);
	failing = 1;
	assert(DEL(b) == -EBUSY);
	assert(!ADD(c) && c.natt_in_slot != a.natt_in_slot && !b.in_natt_root);
	assert(!DEL(b) && !DEL(a));
	assert(rec.live && rec.spi[c.natt_in_slot] == 3);
	assert(!DEL(c));
	CLEAN();

	/* The same SPI comes back (a manually keyed SA), and deferred release runs. */
	a = sa(1); b = sa(1);
	assert(!ADD(a));
	failing = 1;
	assert(DEL(a) == -EBUSY);
	a.in_release_deferred = true;
	assert(!ADD(b) && !a.in_natt_root && !a.in_release_deferred && a.work.queued == 1 && b.in_natt_root);
	assert(ADD(a) == -EEXIST);
	assert(!DEL(b));
	CLEAN();
	puts("fdo_natt_failed_delete: OK");
	return 0;
}
