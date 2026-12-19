// testrig-aead-load: load one kernel AEAD driver (CAAM or CPU) without any network traffic, to find its own limit.
// AF_ALG encrypts are kept DEPTH deep in flight with Linux AIO, so a completion needs no thread wakeup of its own.
// usage: testrig-aead-load DRIVER SECS [LEN=1400] [DEPTH=64]   (used by bin/testrig-ipsec-crypto.sh)
#include <linux/aio_abi.h>
#include <linux/if_alg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>
#ifndef SOL_ALG
#define SOL_ALG 279
#endif

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }

int main(int argc, char **argv)
{
	if (argc < 3) { fprintf(stderr, "usage: %s DRIVER SECS [LEN] [DEPTH]\n", argv[0]); return 2; }
	double secs = atof(argv[2]);
	int len = argc > 3 ? atoi(argv[3]) : 1400, depth = argc > 4 ? atoi(argv[4]) : 64;
	if (len < 16 || len > 65536 || depth < 1 || depth > 1024) { fprintf(stderr, "bad len/depth\n"); return 2; }
	struct sockaddr_alg sa = { .salg_family = AF_ALG, .salg_type = "aead" };
	strncpy((char *)sa.salg_name, argv[1], sizeof(sa.salg_name) - 1);
	int s = socket(AF_ALG, SOCK_SEQPACKET, 0);
	unsigned char key[16] = { 1 };
	if (s < 0 || bind(s, (struct sockaddr *)&sa, sizeof(sa)) || setsockopt(s, SOL_ALG, ALG_SET_KEY, key, 16) ||
	    setsockopt(s, SOL_ALG, ALG_SET_AEAD_AUTHSIZE, NULL, 16)) { perror("alg setup"); return 1; }
	// one request socket per request in flight, all on the same key: an AF_ALG socket takes one request at a time
	int *op = calloc(depth, sizeof(*op));
	for (int i = 0; i < depth; i++)
		if ((op[i] = accept(s, NULL, 0)) < 0) { perror("accept"); return 1; }
	aio_context_t ctx = 0;
	if (syscall(SYS_io_setup, depth, &ctx)) { perror("io_setup"); return 1; }
	unsigned char *in = calloc(1, len), *out = calloc(depth, len + 16); // nosemgrep: cpp.lang.security.memory.allocation.tainted-allocation-size.tainted-allocation-size
	struct iocb *cb = calloc(depth, sizeof(*cb)), **free_cb = calloc(depth, sizeof(*free_cb));
	struct io_event *ev = calloc(depth, sizeof(*ev));
	int nfree = depth;
	for (int i = 0; i < depth; i++) {
		cb[i].aio_fildes = op[i]; cb[i].aio_lio_opcode = IOCB_CMD_PREAD;
		cb[i].aio_buf = (uint64_t)(uintptr_t)(out + (size_t)i * (len + 16)); cb[i].aio_nbytes = len + 16;
		cb[i].aio_data = i; free_cb[i] = &cb[i];
	}
	char cbuf[CMSG_SPACE(4) + CMSG_SPACE(sizeof(struct af_alg_iv) + 12) + CMSG_SPACE(4)] = { 0 };
	struct iovec iov = { in, (size_t)len };
	struct msghdr msg = { .msg_iov = &iov, .msg_iovlen = 1, .msg_control = cbuf, .msg_controllen = sizeof(cbuf) };
	struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
	c->cmsg_level = SOL_ALG; c->cmsg_type = ALG_SET_OP; c->cmsg_len = CMSG_LEN(4);
	*(unsigned int *)CMSG_DATA(c) = ALG_OP_ENCRYPT;
	c = CMSG_NXTHDR(&msg, c);
	c->cmsg_level = SOL_ALG; c->cmsg_type = ALG_SET_IV; c->cmsg_len = CMSG_LEN(sizeof(struct af_alg_iv) + 12);
	((struct af_alg_iv *)CMSG_DATA(c))->ivlen = 12;
	c = CMSG_NXTHDR(&msg, c);
	c->cmsg_level = SOL_ALG; c->cmsg_type = ALG_SET_AEAD_ASSOCLEN; c->cmsg_len = CMSG_LEN(4);
	*(unsigned int *)CMSG_DATA(c) = 0;
	unsigned long ops = 0, bad = 0;
	double t0 = now(), end = t0 + secs;
	while (now() < end || nfree < depth) {
		while (nfree && now() < end) {
			struct iocb *p = free_cb[--nfree];
			if (sendmsg(p->aio_fildes, &msg, 0) != len) { perror("sendmsg"); return 1; }
			if (syscall(SYS_io_submit, ctx, 1, &p) != 1) { perror("io_submit"); return 1; }
		}
		long n = syscall(SYS_io_getevents, ctx, 1, depth, ev, NULL);
		if (n < 0) { perror("io_getevents"); return 1; }
		for (long k = 0; k < n; k++) {
			if (ev[k].res != len + 16) bad++;
			ops++;
			free_cb[nfree++] = &cb[ev[k].data];
		}
	}
	double el = now() - t0;
	printf("%s ops %lu rate %.0f/s bad %lu depth %d %.2f Gbit/s\n", argv[1], ops, ops / el, bad, depth,
	       ops * (double)len * 8 / el / 1e9);
	return bad ? 1 : 0;
}
