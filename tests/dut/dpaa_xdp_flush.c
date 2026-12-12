// SPDX-License-Identifier: GPL-2.0
/* Run the driver's dpaa_run_xdp() on a redirected frame. Any user of the
 * shared QMan portal may be polling, so the redirect must be flushed before
 * the function returns; the core does not queue the target again after a miss.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/types.h>

typedef uint32_t u32;
enum { XDP_ABORTED, XDP_DROP, XDP_PASS, XDP_TX, XDP_REDIRECT };
#define READ_ONCE(x) (x)
#define unlikely(x) (x)
#define fallthrough __attribute__((__fallthrough__))
#define XDP_PACKET_HEADROOM 256
#define DPAA_BP_RAW_SIZE 4096
#define DPAA_TX_PRIV_DATA_SIZE 16
#define DPAA_BP_ORDER 0

struct bpf_prog { u32 act; };
struct net_device { int unused; };
struct dpaa_priv { struct bpf_prog *xdp_prog; struct net_device *net_dev; };
struct qm_fd { int unused; };
struct dpaa_fq { int xdp_rxq; };
struct xdp_frame { int unused; };
struct xdp_buff { void *data, *data_end, *data_meta, *data_hard_start; u32 frame_sz; };

static int pending, freed, redirect_err;

static int qm_fd_get_offset(const struct qm_fd *fd) { (void)fd; return 256; }
static int qm_fd_get_length(const struct qm_fd *fd) { (void)fd; return 64; }
#define qm_fd_set_contig(fd, off, len) ((void)(fd), (void)(off), (void)(len))
#define xdp_init_buff(x, sz, q) ((void)(q), (x)->frame_sz = (sz))
static void xdp_prepare_buff(struct xdp_buff *x, void *start, int room, int len, bool meta)
{
	(void)meta;
	x->data_hard_start = start;
	x->data = x->data_meta = (char *)start + room;
	x->data_end = (char *)x->data + len;
}
static u32 bpf_prog_run_xdp(struct bpf_prog *p, struct xdp_buff *x) { (void)x; return p->act; }
static struct xdp_frame *xdp_convert_buff_to_frame(struct xdp_buff *x) { (void)x; return NULL; }
static int dpaa_xdp_xmit_frame(struct net_device *d, struct xdp_frame *f) { (void)d; (void)f; return 0; }
#define xdp_return_frame_rx_napi(f) ((void)(f))
#define trace_xdp_exception(d, p, a) ((void)(d), (void)(p), (void)(a))
#define bpf_warn_invalid_xdp_action(d, p, a) ((void)(d), (void)(p), (void)(a))
#define free_pages(a, o) ((void)(a), freed++)
static int xdp_do_redirect(struct net_device *d, struct xdp_buff *x, struct bpf_prog *p)
{
	(void)d; (void)x; (void)p;
	if (!redirect_err)
		pending++;
	return redirect_err;
}
static inline void xdp_do_flush(void) { pending = 0; }

#include "driver.h"

#define CHECK(c) do { if (!(c)) { fprintf(stderr, "FAIL: %s\n", #c); return 1; } } while (0)

int main(void)
{
	static char page[4096];
	struct bpf_prog prog = { XDP_REDIRECT };
	struct net_device dev;
	struct dpaa_priv priv = { &prog, &dev };
	struct dpaa_fq fq;
	struct qm_fd fd;
	unsigned int meta = 0;

	CHECK(dpaa_run_xdp(&priv, &fd, page, &fq, &meta) == XDP_REDIRECT);
	CHECK(!pending && !freed);
	redirect_err = -1;
	CHECK(dpaa_run_xdp(&priv, &fd, page, &fq, &meta) == XDP_REDIRECT);
	CHECK(!pending && freed == 1);
	return 0;
}
