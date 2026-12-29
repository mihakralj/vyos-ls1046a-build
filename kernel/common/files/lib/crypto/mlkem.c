// SPDX-License-Identifier: GPL-2.0-only
/*
 * ML-KEM-768 (FIPS 203) key encapsulation.
 *
 * The lattice arithmetic is ported from the pq-crystals reference
 * implementation (https://github.com/pq-crystals/kyber, ref/, commit 3edd5af5,
 * public domain / CC0), restructured to generate matrix entries on demand
 * and to keep the polynomial workspace on the heap.  The Keccak-f[1600]
 * round is the kernel's generic SHA-3 round by Jeff Garzik, Ard Biesheuvel
 * and David Howells.  Keccak, SHAKE and SHA-3 are private to this file so
 * the library does not depend on the crypto API's sha3 module.
 *
 * Added beyond the reference: the FIPS 203 section 7.2 encapsulation key
 * modulus check and the section 7.3 decapsulation key hash check.
 */

#include <crypto/mlkem.h>
#include <crypto/utils.h>
#include <kunit/visibility.h>
#include <linux/bitops.h>
#include <linux/build_bug.h>
#include <linux/compiler.h>
#include <linux/errno.h>
#include <linux/export.h>
#include <linux/module.h>
#include <linux/random.h>
#include <linux/slab.h>
#include <linux/string.h>

#define MLKEM_N		256
#define MLKEM_Q		3329
#define MLKEM_K		3
#define MLKEM_SYM	32
#define MLKEM_POLYBYTES	384
#define MLKEM_PVBYTES	(MLKEM_K * MLKEM_POLYBYTES)
#define MLKEM_PVCBYTES	(MLKEM_K * 320)		/* du = 10 */
#define MLKEM_PCBYTES	128			/* dv = 4 */
#define MLKEM_QINV	(-3327)			/* q^-1 mod 2^16 */
#define MLKEM_MONT	(-1044)			/* 2^16 mod q */

#define SHAKE128_RATE	168
#define SHAKE256_RATE	136
#define SHA3_256_RATE	136
#define SHA3_512_RATE	72

/* Enough SHAKE128 output to sample one uniform polynomial most of the time. */
#define GEN_NBLOCKS	((12 * MLKEM_N / 8 * (1 << 12) / MLKEM_Q + \
			  SHAKE128_RATE) / SHAKE128_RATE)

static_assert(MLKEM768_EK_SIZE == MLKEM_PVBYTES + MLKEM_SYM);
static_assert(MLKEM768_CT_SIZE == MLKEM_PVCBYTES + MLKEM_PCBYTES);
static_assert(MLKEM768_DK_SIZE ==
	      MLKEM_PVBYTES + MLKEM768_EK_SIZE + 2 * MLKEM_SYM);

/* Keccak-f[1600] and the sponge */

static const u64 keccakf_rndc[24] = {
	0x0000000000000001ULL, 0x0000000000008082ULL, 0x800000000000808aULL,
	0x8000000080008000ULL, 0x000000000000808bULL, 0x0000000080000001ULL,
	0x8000000080008081ULL, 0x8000000000008009ULL, 0x000000000000008aULL,
	0x0000000000000088ULL, 0x0000000080008009ULL, 0x000000008000000aULL,
	0x000000008000808bULL, 0x800000000000008bULL, 0x8000000000008089ULL,
	0x8000000000008003ULL, 0x8000000000008002ULL, 0x8000000000000080ULL,
	0x000000000000800aULL, 0x800000008000000aULL, 0x8000000080008081ULL,
	0x8000000000008080ULL, 0x0000000080000001ULL, 0x8000000080008008ULL
};

static void keccakf_round(u64 st[25], int round)
{
	u64 t[5], tt, bc[5];
	int i;

	bc[0] = st[0] ^ st[5] ^ st[10] ^ st[15] ^ st[20];
	bc[1] = st[1] ^ st[6] ^ st[11] ^ st[16] ^ st[21];
	bc[2] = st[2] ^ st[7] ^ st[12] ^ st[17] ^ st[22];
	bc[3] = st[3] ^ st[8] ^ st[13] ^ st[18] ^ st[23];
	bc[4] = st[4] ^ st[9] ^ st[14] ^ st[19] ^ st[24];

	t[0] = bc[4] ^ rol64(bc[1], 1);
	t[1] = bc[0] ^ rol64(bc[2], 1);
	t[2] = bc[1] ^ rol64(bc[3], 1);
	t[3] = bc[2] ^ rol64(bc[4], 1);
	t[4] = bc[3] ^ rol64(bc[0], 1);

	st[0] ^= t[0];

	tt = st[1];
	st[ 1] = rol64(st[ 6] ^ t[1], 44);
	st[ 6] = rol64(st[ 9] ^ t[4], 20);
	st[ 9] = rol64(st[22] ^ t[2], 61);
	st[22] = rol64(st[14] ^ t[4], 39);
	st[14] = rol64(st[20] ^ t[0], 18);
	st[20] = rol64(st[ 2] ^ t[2], 62);
	st[ 2] = rol64(st[12] ^ t[2], 43);
	st[12] = rol64(st[13] ^ t[3], 25);
	st[13] = rol64(st[19] ^ t[4],  8);
	st[19] = rol64(st[23] ^ t[3], 56);
	st[23] = rol64(st[15] ^ t[0], 41);
	st[15] = rol64(st[ 4] ^ t[4], 27);
	st[ 4] = rol64(st[24] ^ t[4], 14);
	st[24] = rol64(st[21] ^ t[1],  2);
	st[21] = rol64(st[ 8] ^ t[3], 55);
	st[ 8] = rol64(st[16] ^ t[1], 45);
	st[16] = rol64(st[ 5] ^ t[0], 36);
	st[ 5] = rol64(st[ 3] ^ t[3], 28);
	st[ 3] = rol64(st[18] ^ t[3], 21);
	st[18] = rol64(st[17] ^ t[2], 15);
	st[17] = rol64(st[11] ^ t[1], 10);
	st[11] = rol64(st[ 7] ^ t[2],  6);
	st[ 7] = rol64(st[10] ^ t[0],  3);
	st[10] = rol64(    tt ^ t[1],  1);

	for (i = 0; i < 25; i += 5) {
		bc[0] = ~st[i + 1] & st[i + 2];
		bc[1] = ~st[i + 2] & st[i + 3];
		bc[2] = ~st[i + 3] & st[i + 4];
		bc[3] = ~st[i + 4] & st[i + 0];
		bc[4] = ~st[i + 0] & st[i + 1];
		st[i + 0] ^= bc[0];
		st[i + 1] ^= bc[1];
		st[i + 2] ^= bc[2];
		st[i + 3] ^= bc[3];
		st[i + 4] ^= bc[4];
	}

	st[0] ^= keccakf_rndc[round];
}

static void keccakf(u64 st[25])
{
	int round;

	for (round = 0; round < 24; round++)
		keccakf_round(st, round);
}

/* Lanes are kept native-endian; bytes map little-endian onto lanes. */
static void keccak_xor_byte(u64 st[25], unsigned int pos, u8 b)
{
	st[pos / 8] ^= (u64)b << (8 * (pos % 8));
}

static u8 keccak_get_byte(const u64 st[25], unsigned int pos)
{
	return st[pos / 8] >> (8 * (pos % 8));
}

static void keccak_init(struct mlkem_keccak *ctx, unsigned int rate, u8 dsep)
{
	memset(ctx, 0, sizeof(*ctx));
	ctx->rate = rate;
	ctx->dsep = dsep;
}

VISIBLE_IF_KUNIT void mlkem_shake128_init(struct mlkem_keccak *ctx)
{
	keccak_init(ctx, SHAKE128_RATE, 0x1f);
}
EXPORT_SYMBOL_IF_KUNIT(mlkem_shake128_init);

VISIBLE_IF_KUNIT void mlkem_shake256_init(struct mlkem_keccak *ctx)
{
	keccak_init(ctx, SHAKE256_RATE, 0x1f);
}
EXPORT_SYMBOL_IF_KUNIT(mlkem_shake256_init);

VISIBLE_IF_KUNIT void mlkem_keccak_absorb(struct mlkem_keccak *ctx,
					  const u8 *in, size_t len)
{
	WARN_ON_ONCE(ctx->squeezing);
	while (len--) {
		keccak_xor_byte(ctx->st, ctx->pos++, *in++);
		if (ctx->pos == ctx->rate) {
			keccakf(ctx->st);
			ctx->pos = 0;
		}
	}
}
EXPORT_SYMBOL_IF_KUNIT(mlkem_keccak_absorb);

VISIBLE_IF_KUNIT void mlkem_keccak_squeeze(struct mlkem_keccak *ctx,
					   u8 *out, size_t len)
{
	if (!ctx->squeezing) {
		keccak_xor_byte(ctx->st, ctx->pos, ctx->dsep);
		keccak_xor_byte(ctx->st, ctx->rate - 1, 0x80);
		keccakf(ctx->st);
		ctx->pos = 0;
		ctx->squeezing = true;
	}
	while (len--) {
		if (ctx->pos == ctx->rate) {
			keccakf(ctx->st);
			ctx->pos = 0;
		}
		*out++ = keccak_get_byte(ctx->st, ctx->pos++);
	}
}
EXPORT_SYMBOL_IF_KUNIT(mlkem_keccak_squeeze);

static void keccak_oneshot(unsigned int rate, u8 dsep, u8 *out, size_t outlen,
			   const u8 *in, size_t inlen)
{
	struct mlkem_keccak ctx;

	keccak_init(&ctx, rate, dsep);
	mlkem_keccak_absorb(&ctx, in, inlen);
	mlkem_keccak_squeeze(&ctx, out, outlen);
	memzero_explicit(&ctx, sizeof(ctx));
}

VISIBLE_IF_KUNIT void mlkem_sha3_256(u8 out[32], const u8 *in, size_t len)
{
	keccak_oneshot(SHA3_256_RATE, 0x06, out, 32, in, len);
}
EXPORT_SYMBOL_IF_KUNIT(mlkem_sha3_256);

VISIBLE_IF_KUNIT void mlkem_sha3_512(u8 out[64], const u8 *in, size_t len)
{
	keccak_oneshot(SHA3_512_RATE, 0x06, out, 64, in, len);
}
EXPORT_SYMBOL_IF_KUNIT(mlkem_sha3_512);

/* Modular arithmetic and the NTT */

struct mlkem_poly {
	s16 c[MLKEM_N];
};

struct mlkem_polyvec {
	struct mlkem_poly v[MLKEM_K];
};

/* Workspace for one operation; every field may hold secret material. */
struct mlkem_ws {
	struct mlkem_polyvec pv0;	/* keygen s; enc/dec t or b */
	struct mlkem_polyvec pv1;	/* keygen t; enc r; dec s */
	struct mlkem_polyvec pv2;	/* enc u */
	struct mlkem_poly v;
	struct mlkem_poly k;
	struct mlkem_poly tmp;
	u8 rho[MLKEM_SYM];
	u8 buf[2 * MLKEM_SYM];
	u8 kr[2 * MLKEM_SYM];
	u8 cmp[MLKEM768_CT_SIZE];
};

static const s16 zetas[128] = {
	-1044,  -758,  -359, -1517,  1493,  1422,   287,   202,
	 -171,   622,  1577,   182,   962, -1202, -1474,  1468,
	  573, -1325,   264,   383,  -829,  1458, -1602,  -130,
	 -681,  1017,   732,   608, -1542,   411,  -205, -1571,
	 1223,   652,  -552,  1015, -1293,  1491,  -282, -1544,
	  516,    -8,  -320,  -666, -1618, -1162,   126,  1469,
	 -853,   -90,  -271,   830,   107, -1421,  -247,  -951,
	 -398,   961, -1508,  -725,   448, -1065,   677, -1275,
	-1103,   430,   555,   843, -1251,   871,  1550,   105,
	  422,   587,   177,  -235,  -291,  -460,  1574,  1653,
	 -246,   778,  1159,  -147,  -777,  1483,  -602,  1119,
	-1590,   644,  -872,   349,   418,   329,  -156,   -75,
	  817,  1097,   603,   610,  1322, -1285, -1465,   384,
	-1215,  -136,  1218, -1335,  -874,   220, -1187, -1659,
	-1185, -1530, -1278,   794, -1510,  -854,  -870,   478,
	 -108,  -308,   996,   991,   958, -1460,  1522,  1628
};

static s16 montgomery_reduce(s32 a)
{
	s16 t = (s16)a * MLKEM_QINV;

	return (a - (s32)t * MLKEM_Q) >> 16;
}

static s16 barrett_reduce(s16 a)
{
	const s16 v = ((1 << 26) + MLKEM_Q / 2) / MLKEM_Q;
	s16 t = ((s32)v * a + (1 << 25)) >> 26;

	return a - t * MLKEM_Q;
}

static s16 fqmul(s16 a, s16 b)
{
	return montgomery_reduce((s32)a * b);
}

static void poly_reduce(struct mlkem_poly *r)
{
	int i;

	for (i = 0; i < MLKEM_N; i++)
		r->c[i] = barrett_reduce(r->c[i]);
}

static void poly_add(struct mlkem_poly *r, const struct mlkem_poly *a)
{
	int i;

	for (i = 0; i < MLKEM_N; i++)
		r->c[i] += a->c[i];
}

static void poly_ntt(struct mlkem_poly *p)
{
	unsigned int len, start, j, k = 1;
	s16 t, zeta;
	s16 *r = p->c;

	for (len = 128; len >= 2; len >>= 1) {
		for (start = 0; start < MLKEM_N; start = j + len) {
			zeta = zetas[k++];
			for (j = start; j < start + len; j++) {
				t = fqmul(zeta, r[j + len]);
				r[j + len] = r[j] - t;
				r[j] = r[j] + t;
			}
		}
	}
	poly_reduce(p);
}

static void poly_invntt_tomont(struct mlkem_poly *p)
{
	const s16 f = 1441;	/* mont^2 / 128 */
	unsigned int start, len, j, k = 127;
	s16 t, zeta;
	s16 *r = p->c;

	for (len = 2; len <= 128; len <<= 1) {
		for (start = 0; start < MLKEM_N; start = j + len) {
			zeta = zetas[k--];
			for (j = start; j < start + len; j++) {
				t = r[j];
				r[j] = barrett_reduce(t + r[j + len]);
				r[j + len] = r[j + len] - t;
				r[j + len] = fqmul(zeta, r[j + len]);
			}
		}
	}
	for (j = 0; j < MLKEM_N; j++)
		r[j] = fqmul(r[j], f);
}

static void poly_tomont(struct mlkem_poly *r)
{
	const s16 f = (1ULL << 32) % MLKEM_Q;
	int i;

	for (i = 0; i < MLKEM_N; i++)
		r->c[i] = montgomery_reduce((s32)r->c[i] * f);
}

/* r (+)= a * b in the NTT domain; overwrite r when @first. */
static void poly_basemul_acc(struct mlkem_poly *r, const struct mlkem_poly *a,
			     const struct mlkem_poly *b, bool first)
{
	unsigned int i, h;
	s16 r0, r1, zeta;

	for (i = 0; i < MLKEM_N / 4; i++) {
		for (h = 0; h < 2; h++) {
			const s16 *x = &a->c[4 * i + 2 * h];
			const s16 *y = &b->c[4 * i + 2 * h];
			s16 *z = &r->c[4 * i + 2 * h];

			zeta = h ? -zetas[64 + i] : zetas[64 + i];
			r0 = fqmul(fqmul(x[1], y[1]), zeta);
			r0 += fqmul(x[0], y[0]);
			r1 = fqmul(x[0], y[1]);
			r1 += fqmul(x[1], y[0]);
			if (first) {
				z[0] = r0;
				z[1] = r1;
			} else {
				z[0] += r0;
				z[1] += r1;
			}
		}
	}
}

static void polyvec_dot(struct mlkem_poly *r, const struct mlkem_polyvec *a,
			const struct mlkem_polyvec *b)
{
	int i;

	for (i = 0; i < MLKEM_K; i++)
		poly_basemul_acc(r, &a->v[i], &b->v[i], i == 0);
	poly_reduce(r);
}

/* Encoding */

static void poly_tobytes(u8 r[MLKEM_POLYBYTES], const struct mlkem_poly *a)
{
	unsigned int i;
	u16 t0, t1;

	for (i = 0; i < MLKEM_N / 2; i++) {
		t0 = a->c[2 * i];
		t0 += ((s16)t0 >> 15) & MLKEM_Q;
		t1 = a->c[2 * i + 1];
		t1 += ((s16)t1 >> 15) & MLKEM_Q;
		r[3 * i + 0] = t0;
		r[3 * i + 1] = (t0 >> 8) | (t1 << 4);
		r[3 * i + 2] = t1 >> 4;
	}
}

static void poly_frombytes(struct mlkem_poly *r, const u8 a[MLKEM_POLYBYTES])
{
	unsigned int i;

	for (i = 0; i < MLKEM_N / 2; i++) {
		r->c[2 * i] = (a[3 * i] | ((u16)a[3 * i + 1] << 8)) & 0xfff;
		r->c[2 * i + 1] = ((a[3 * i + 1] >> 4) |
				   ((u16)a[3 * i + 2] << 4)) & 0xfff;
	}
}

static void polyvec_tobytes(u8 *r, const struct mlkem_polyvec *a)
{
	int i;

	for (i = 0; i < MLKEM_K; i++)
		poly_tobytes(r + i * MLKEM_POLYBYTES, &a->v[i]);
}

static void polyvec_frombytes(struct mlkem_polyvec *r, const u8 *a)
{
	int i;

	for (i = 0; i < MLKEM_K; i++)
		poly_frombytes(&r->v[i], a + i * MLKEM_POLYBYTES);
}

/* FIPS 203 section 7.2: every 12-bit coefficient of ek must be below q. */
static bool ek_modulus_ok(const u8 *ek)
{
	unsigned int i;
	u16 c0, c1;

	for (i = 0; i < MLKEM_PVBYTES / 3; i++) {
		c0 = (ek[3 * i] | ((u16)ek[3 * i + 1] << 8)) & 0xfff;
		c1 = (ek[3 * i + 1] >> 4) | ((u16)ek[3 * i + 2] << 4);
		if (c0 >= MLKEM_Q || c1 >= MLKEM_Q)
			return false;
	}
	return true;
}

static void poly_compress(u8 r[MLKEM_PCBYTES], const struct mlkem_poly *a)
{
	unsigned int i, j;
	u8 t[8];
	s16 u;
	u32 d0;

	for (i = 0; i < MLKEM_N / 8; i++) {
		for (j = 0; j < 8; j++) {
			u = a->c[8 * i + j];
			u += (u >> 15) & MLKEM_Q;
			d0 = (u32)u << 4;
			d0 += 1665;
			d0 *= 80635;
			d0 >>= 28;
			t[j] = d0 & 0xf;
		}
		r[0] = t[0] | (t[1] << 4);
		r[1] = t[2] | (t[3] << 4);
		r[2] = t[4] | (t[5] << 4);
		r[3] = t[6] | (t[7] << 4);
		r += 4;
	}
}

static void poly_decompress(struct mlkem_poly *r, const u8 a[MLKEM_PCBYTES])
{
	unsigned int i;

	for (i = 0; i < MLKEM_N / 2; i++) {
		r->c[2 * i] = (((u16)(a[i] & 15) * MLKEM_Q) + 8) >> 4;
		r->c[2 * i + 1] = (((u16)(a[i] >> 4) * MLKEM_Q) + 8) >> 4;
	}
}

static void polyvec_compress(u8 *r, const struct mlkem_polyvec *a)
{
	unsigned int i, j, k;
	u16 t[4];
	u64 d0;

	for (i = 0; i < MLKEM_K; i++) {
		for (j = 0; j < MLKEM_N / 4; j++) {
			for (k = 0; k < 4; k++) {
				t[k] = a->v[i].c[4 * j + k];
				t[k] += ((s16)t[k] >> 15) & MLKEM_Q;
				d0 = t[k];
				d0 <<= 10;
				d0 += 1665;
				d0 *= 1290167;
				d0 >>= 32;
				t[k] = d0 & 0x3ff;
			}
			r[0] = t[0];
			r[1] = (t[0] >> 8) | (t[1] << 2);
			r[2] = (t[1] >> 6) | (t[2] << 4);
			r[3] = (t[2] >> 4) | (t[3] << 6);
			r[4] = t[3] >> 2;
			r += 5;
		}
	}
}

static void polyvec_decompress(struct mlkem_polyvec *r, const u8 *a)
{
	unsigned int i, j, k;
	u16 t[4];

	for (i = 0; i < MLKEM_K; i++) {
		for (j = 0; j < MLKEM_N / 4; j++) {
			t[0] = a[0] | ((u16)a[1] << 8);
			t[1] = (a[1] >> 2) | ((u16)a[2] << 6);
			t[2] = (a[2] >> 4) | ((u16)a[3] << 4);
			t[3] = (a[3] >> 6) | ((u16)a[4] << 2);
			a += 5;
			for (k = 0; k < 4; k++)
				r->v[i].c[4 * j + k] =
					((u32)(t[k] & 0x3ff) * MLKEM_Q + 512) >> 10;
		}
	}
}

/* Constant-time: set coefficient to (q + 1) / 2 for every set message bit. */
static void poly_frommsg(struct mlkem_poly *r, const u8 msg[MLKEM_SYM])
{
	unsigned int i, j;
	s16 mask;

	for (i = 0; i < MLKEM_N / 8; i++) {
		for (j = 0; j < 8; j++) {
			mask = -(s16)((msg[i] >> j) & 1);
			OPTIMIZER_HIDE_VAR(mask);
			r->c[8 * i + j] = mask & ((MLKEM_Q + 1) / 2);
		}
	}
}

static void poly_tomsg(u8 msg[MLKEM_SYM], const struct mlkem_poly *a)
{
	unsigned int i, j;
	u32 t;

	for (i = 0; i < MLKEM_N / 8; i++) {
		msg[i] = 0;
		for (j = 0; j < 8; j++) {
			t = a->c[8 * i + j];
			t <<= 1;
			t += 1665;
			t *= 80635;
			t >>= 28;
			t &= 1;
			msg[i] |= t << j;
		}
	}
}

/* Sampling */

static unsigned int rej_uniform(s16 *r, unsigned int len, const u8 *buf,
				unsigned int buflen)
{
	unsigned int ctr = 0, pos = 0;
	u16 val0, val1;

	while (ctr < len && pos + 3 <= buflen) {
		val0 = (buf[pos] | ((u16)buf[pos + 1] << 8)) & 0xfff;
		val1 = (buf[pos + 1] >> 4) | ((u16)buf[pos + 2] << 4);
		pos += 3;
		if (val0 < MLKEM_Q)
			r[ctr++] = val0;
		if (ctr < len && val1 < MLKEM_Q)
			r[ctr++] = val1;
	}
	return ctr;
}

/* Sample matrix entry A[i][j] of FIPS 203 (SHAKE128(rho || j || i)). */
static void gen_entry(struct mlkem_poly *r, const u8 rho[MLKEM_SYM],
		      u8 x, u8 y)
{
	u8 buf[GEN_NBLOCKS * SHAKE128_RATE];
	struct mlkem_keccak ctx;
	unsigned int ctr;
	u8 xy[2] = { x, y };

	mlkem_shake128_init(&ctx);
	mlkem_keccak_absorb(&ctx, rho, MLKEM_SYM);
	mlkem_keccak_absorb(&ctx, xy, 2);
	mlkem_keccak_squeeze(&ctx, buf, sizeof(buf));
	ctr = rej_uniform(r->c, MLKEM_N, buf, sizeof(buf));
	while (ctr < MLKEM_N) {
		mlkem_keccak_squeeze(&ctx, buf, SHAKE128_RATE);
		ctr += rej_uniform(r->c + ctr, MLKEM_N - ctr, buf,
				   SHAKE128_RATE);
	}
}

/* CBD with eta = 2 over PRF(sigma, nonce) = SHAKE256(sigma || nonce). */
static void poly_getnoise(struct mlkem_poly *r, const u8 sigma[MLKEM_SYM],
			  u8 nonce)
{
	u8 buf[2 * MLKEM_N / 4];
	struct mlkem_keccak ctx;
	unsigned int i, j;
	u32 t, d;
	s16 a, b;

	mlkem_shake256_init(&ctx);
	mlkem_keccak_absorb(&ctx, sigma, MLKEM_SYM);
	mlkem_keccak_absorb(&ctx, &nonce, 1);
	mlkem_keccak_squeeze(&ctx, buf, sizeof(buf));
	memzero_explicit(&ctx, sizeof(ctx));

	for (i = 0; i < MLKEM_N / 8; i++) {
		t = (u32)buf[4 * i] | ((u32)buf[4 * i + 1] << 8) |
		    ((u32)buf[4 * i + 2] << 16) | ((u32)buf[4 * i + 3] << 24);
		d = t & 0x55555555;
		d += (t >> 1) & 0x55555555;
		for (j = 0; j < 8; j++) {
			a = (d >> (4 * j)) & 0x3;
			b = (d >> (4 * j + 2)) & 0x3;
			r->c[8 * i + j] = a - b;
		}
	}
	memzero_explicit(buf, sizeof(buf));
}

/* K-PKE (FIPS 203 section 5) */

static void kpke_keygen(struct mlkem_ws *ws, u8 *ek, u8 *dkpke,
			const u8 d[MLKEM_SYM])
{
	struct mlkem_polyvec *s = &ws->pv0, *t = &ws->pv1;
	const u8 *sigma = ws->buf + MLKEM_SYM;
	int i, j;

	memcpy(ws->buf, d, MLKEM_SYM);
	ws->buf[MLKEM_SYM] = MLKEM_K;
	mlkem_sha3_512(ws->buf, ws->buf, MLKEM_SYM + 1);
	memcpy(ws->rho, ws->buf, MLKEM_SYM);

	for (i = 0; i < MLKEM_K; i++) {
		poly_getnoise(&s->v[i], sigma, i);
		poly_ntt(&s->v[i]);
	}

	for (i = 0; i < MLKEM_K; i++) {
		for (j = 0; j < MLKEM_K; j++) {
			gen_entry(&ws->tmp, ws->rho, j, i);
			poly_basemul_acc(&t->v[i], &ws->tmp, &s->v[j], j == 0);
		}
		poly_reduce(&t->v[i]);
		poly_tomont(&t->v[i]);
		poly_getnoise(&ws->tmp, sigma, MLKEM_K + i);
		poly_ntt(&ws->tmp);
		poly_add(&t->v[i], &ws->tmp);
		poly_reduce(&t->v[i]);
	}

	polyvec_tobytes(dkpke, s);
	polyvec_tobytes(ek, t);
	memcpy(ek + MLKEM_PVBYTES, ws->rho, MLKEM_SYM);
}

static void kpke_encrypt(struct mlkem_ws *ws, u8 *ct, const u8 *ek,
			 const u8 m[MLKEM_SYM], const u8 coins[MLKEM_SYM])
{
	struct mlkem_polyvec *t = &ws->pv0, *r = &ws->pv1, *u = &ws->pv2;
	int i, j;

	polyvec_frombytes(t, ek);
	memcpy(ws->rho, ek + MLKEM_PVBYTES, MLKEM_SYM);
	poly_frommsg(&ws->k, m);

	for (i = 0; i < MLKEM_K; i++) {
		poly_getnoise(&r->v[i], coins, i);
		poly_ntt(&r->v[i]);
	}

	for (i = 0; i < MLKEM_K; i++) {
		for (j = 0; j < MLKEM_K; j++) {
			gen_entry(&ws->tmp, ws->rho, i, j);
			poly_basemul_acc(&u->v[i], &ws->tmp, &r->v[j], j == 0);
		}
		poly_reduce(&u->v[i]);
	}
	polyvec_dot(&ws->v, t, r);

	for (i = 0; i < MLKEM_K; i++) {
		poly_invntt_tomont(&u->v[i]);
		poly_getnoise(&ws->tmp, coins, MLKEM_K + i);
		poly_add(&u->v[i], &ws->tmp);
		poly_reduce(&u->v[i]);
	}
	poly_invntt_tomont(&ws->v);
	poly_getnoise(&ws->tmp, coins, 2 * MLKEM_K);
	poly_add(&ws->v, &ws->tmp);
	poly_add(&ws->v, &ws->k);
	poly_reduce(&ws->v);

	polyvec_compress(ct, u);
	poly_compress(ct + MLKEM_PVCBYTES, &ws->v);
}

static void kpke_decrypt(struct mlkem_ws *ws, u8 m[MLKEM_SYM], const u8 *ct,
			 const u8 *dkpke)
{
	struct mlkem_polyvec *u = &ws->pv0, *s = &ws->pv1;
	int i;

	polyvec_decompress(u, ct);
	poly_decompress(&ws->v, ct + MLKEM_PVCBYTES);
	polyvec_frombytes(s, dkpke);

	for (i = 0; i < MLKEM_K; i++)
		poly_ntt(&u->v[i]);
	polyvec_dot(&ws->tmp, s, u);
	poly_invntt_tomont(&ws->tmp);

	for (i = 0; i < MLKEM_N; i++)
		ws->tmp.c[i] = ws->v.c[i] - ws->tmp.c[i];
	poly_reduce(&ws->tmp);
	poly_tomsg(m, &ws->tmp);
}

/* ML-KEM (FIPS 203 section 6) */

static struct mlkem_ws *ws_alloc(void)
{
	return kmalloc(sizeof(struct mlkem_ws), GFP_KERNEL);
}

int mlkem768_keygen_derand(u8 ek[MLKEM768_EK_SIZE], u8 dk[MLKEM768_DK_SIZE],
			   const u8 seed[MLKEM768_SEED_SIZE])
{
	struct mlkem_ws *ws __free(kfree_sensitive) = ws_alloc();

	if (!ws)
		return -ENOMEM;

	kpke_keygen(ws, ek, dk, seed);
	memcpy(dk + MLKEM_PVBYTES, ek, MLKEM768_EK_SIZE);
	mlkem_sha3_256(dk + MLKEM768_DK_SIZE - 2 * MLKEM_SYM, ek,
		       MLKEM768_EK_SIZE);
	memcpy(dk + MLKEM768_DK_SIZE - MLKEM_SYM, seed + MLKEM_SYM, MLKEM_SYM);
	return 0;
}
EXPORT_SYMBOL_GPL(mlkem768_keygen_derand);

int mlkem768_keygen(u8 ek[MLKEM768_EK_SIZE], u8 dk[MLKEM768_DK_SIZE])
{
	u8 seed[MLKEM768_SEED_SIZE];
	int ret;

	get_random_bytes(seed, sizeof(seed));
	ret = mlkem768_keygen_derand(ek, dk, seed);
	memzero_explicit(seed, sizeof(seed));
	return ret;
}
EXPORT_SYMBOL_GPL(mlkem768_keygen);

bool mlkem768_ek_valid(const u8 ek[MLKEM768_EK_SIZE])
{
	return ek_modulus_ok(ek);
}
EXPORT_SYMBOL_GPL(mlkem768_ek_valid);

int mlkem768_encaps_derand(u8 ct[MLKEM768_CT_SIZE], u8 ss[MLKEM768_SS_SIZE],
			   const u8 ek[MLKEM768_EK_SIZE],
			   const u8 m[MLKEM768_MSG_SIZE])
{
	struct mlkem_ws *ws __free(kfree_sensitive) = NULL;

	if (!ek_modulus_ok(ek))
		return -EINVAL;

	ws = ws_alloc();
	if (!ws)
		return -ENOMEM;

	/* (K, r) = G(m || H(ek)) */
	memcpy(ws->buf, m, MLKEM_SYM);
	mlkem_sha3_256(ws->buf + MLKEM_SYM, ek, MLKEM768_EK_SIZE);
	mlkem_sha3_512(ws->kr, ws->buf, 2 * MLKEM_SYM);

	kpke_encrypt(ws, ct, ek, ws->buf, ws->kr + MLKEM_SYM);
	memcpy(ss, ws->kr, MLKEM768_SS_SIZE);
	return 0;
}
EXPORT_SYMBOL_GPL(mlkem768_encaps_derand);

int mlkem768_encaps(u8 ct[MLKEM768_CT_SIZE], u8 ss[MLKEM768_SS_SIZE],
		    const u8 ek[MLKEM768_EK_SIZE])
{
	u8 m[MLKEM768_MSG_SIZE];
	int ret;

	get_random_bytes(m, sizeof(m));
	ret = mlkem768_encaps_derand(ct, ss, ek, m);
	memzero_explicit(m, sizeof(m));
	return ret;
}
EXPORT_SYMBOL_GPL(mlkem768_encaps);

int mlkem768_decaps(u8 ss[MLKEM768_SS_SIZE], const u8 ct[MLKEM768_CT_SIZE],
		    const u8 dk[MLKEM768_DK_SIZE])
{
	struct mlkem_ws *ws __free(kfree_sensitive) = ws_alloc();
	const u8 *ek = dk + MLKEM_PVBYTES;
	const u8 *h = dk + MLKEM768_DK_SIZE - 2 * MLKEM_SYM;
	const u8 *z = dk + MLKEM768_DK_SIZE - MLKEM_SYM;
	struct mlkem_keccak ctx;
	unsigned long neq;
	unsigned int i;
	u8 mask;

	if (!ws)
		return -ENOMEM;

	/* FIPS 203 section 7.3: H(ek) stored in dk must match. */
	mlkem_sha3_256(ws->kr, ek, MLKEM768_EK_SIZE);
	if (crypto_memneq(ws->kr, h, MLKEM_SYM))
		return -EINVAL;

	/* m' = Decrypt(ct); (K', r') = G(m' || h) */
	kpke_decrypt(ws, ws->buf, ct, dk);
	memcpy(ws->buf + MLKEM_SYM, h, MLKEM_SYM);
	mlkem_sha3_512(ws->kr, ws->buf, 2 * MLKEM_SYM);
	kpke_encrypt(ws, ws->cmp, ek, ws->buf, ws->kr + MLKEM_SYM);

	neq = crypto_memneq(ct, ws->cmp, MLKEM768_CT_SIZE);
	OPTIMIZER_HIDE_VAR(neq);

	/* Implicit rejection key J(z || ct) = SHAKE256(z || ct, 32) */
	mlkem_shake256_init(&ctx);
	mlkem_keccak_absorb(&ctx, z, MLKEM_SYM);
	mlkem_keccak_absorb(&ctx, ct, MLKEM768_CT_SIZE);
	mlkem_keccak_squeeze(&ctx, ss, MLKEM768_SS_SIZE);
	memzero_explicit(&ctx, sizeof(ctx));

	/* mask = 0xff when neq == 0 (ct matched), 0x00 otherwise; branch-free */
	mask = (u8)(((neq | (0UL - neq)) >> (BITS_PER_LONG - 1)) - 1UL);
	OPTIMIZER_HIDE_VAR(mask);
	for (i = 0; i < MLKEM768_SS_SIZE; i++)
		ss[i] ^= mask & (ss[i] ^ ws->kr[i]);
	return 0;
}
EXPORT_SYMBOL_GPL(mlkem768_decaps);

MODULE_DESCRIPTION("ML-KEM-768 (FIPS 203) key encapsulation");
MODULE_LICENSE("GPL");
