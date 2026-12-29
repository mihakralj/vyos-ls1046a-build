// SPDX-License-Identifier: GPL-2.0-only
/*
 * KUnit tests for the ML-KEM-768 library and its private Keccak sponge.
 *
 * The accumulated vectors are the C2SP CCTV ML-KEM-768 accumulated test,
 * as used by Go's crypto/mlkem: a SHAKE128 stream supplies seeds, messages
 * and random ciphertexts, and a second SHAKE128 absorbs every ek, ct, K and
 * implicit-rejection K.  SHA-3 and SHAKE vectors are from FIPS 202 /
 * Python hashlib.
 */

#include <crypto/mlkem.h>
#include <kunit/test.h>
#include <linux/slab.h>

MODULE_IMPORT_NS("EXPORTED_FOR_KUNIT_TESTING");

static void fill_counter(u8 *buf, size_t len)
{
	size_t i;

	for (i = 0; i < len; i++)
		buf[i] = i;
}

static void mlkem_sha3_vectors(struct kunit *test)
{
	static const u8 sha3_256_empty[32] = {
		0xa7, 0xff, 0xc6, 0xf8, 0xbf, 0x1e, 0xd7, 0x66,
		0x51, 0xc1, 0x47, 0x56, 0xa0, 0x61, 0xd6, 0x62,
		0xf5, 0x80, 0xff, 0x4d, 0xe4, 0x3b, 0x49, 0xfa,
		0x82, 0xd8, 0x0a, 0x4b, 0x80, 0xf8, 0x43, 0x4a,
	};
	static const u8 sha3_256_abc[32] = {
		0x3a, 0x98, 0x5d, 0xa7, 0x4f, 0xe2, 0x25, 0xb2,
		0x04, 0x5c, 0x17, 0x2d, 0x6b, 0xd3, 0x90, 0xbd,
		0x85, 0x5f, 0x08, 0x6e, 0x3e, 0x9d, 0x52, 0x5b,
		0x46, 0xbf, 0xe2, 0x45, 0x11, 0x43, 0x15, 0x32,
	};
	static const u8 sha3_512_abc[64] = {
		0xb7, 0x51, 0x85, 0x0b, 0x1a, 0x57, 0x16, 0x8a,
		0x56, 0x93, 0xcd, 0x92, 0x4b, 0x6b, 0x09, 0x6e,
		0x08, 0xf6, 0x21, 0x82, 0x74, 0x44, 0xf7, 0x0d,
		0x88, 0x4f, 0x5d, 0x02, 0x40, 0xd2, 0x71, 0x2e,
		0x10, 0xe1, 0x16, 0xe9, 0x19, 0x2a, 0xf3, 0xc9,
		0x1a, 0x7e, 0xc5, 0x76, 0x47, 0xe3, 0x93, 0x40,
		0x57, 0x34, 0x0b, 0x4c, 0xf4, 0x08, 0xd5, 0xa5,
		0x65, 0x92, 0xf8, 0x27, 0x4e, 0xec, 0x53, 0xf0,
	};
	/* Multi-block inputs: bytes 0, 1, ..., 499 (mod 256). */
	static const u8 sha3_256_500[32] = {
		0x0f, 0x96, 0x25, 0x9f, 0x82, 0xfb, 0x8c, 0x30,
		0xd3, 0xd7, 0x02, 0xe8, 0xa8, 0x9a, 0x47, 0x5d,
		0x2e, 0x96, 0x69, 0x0a, 0x5e, 0xe9, 0x89, 0x2a,
		0x48, 0x35, 0x18, 0x64, 0xfb, 0x49, 0x2a, 0xa5,
	};
	static const u8 sha3_512_500[64] = {
		0x5c, 0x37, 0x18, 0x29, 0xf7, 0x74, 0x95, 0x9d,
		0x04, 0xac, 0x4b, 0x4e, 0x49, 0x55, 0x7e, 0x43,
		0x55, 0x42, 0x74, 0x07, 0xca, 0x96, 0x0a, 0x3a,
		0xcc, 0x96, 0x43, 0xbb, 0x5b, 0x13, 0xcb, 0x69,
		0x2b, 0xbe, 0x28, 0x1f, 0x3f, 0x41, 0x37, 0x78,
		0x45, 0x51, 0x09, 0x2b, 0x46, 0x13, 0xe0, 0x16,
		0xa4, 0xf1, 0xff, 0x27, 0x14, 0xf8, 0xf6, 0x7f,
		0x97, 0xd1, 0x1e, 0x32, 0x33, 0xa9, 0xb6, 0x62,
	};
	static const u8 shake128_empty[32] = {
		0x7f, 0x9c, 0x2b, 0xa4, 0xe8, 0x8f, 0x82, 0x7d,
		0x61, 0x60, 0x45, 0x50, 0x76, 0x05, 0x85, 0x3e,
		0xd7, 0x3b, 0x80, 0x93, 0xf6, 0xef, 0xbc, 0x88,
		0xeb, 0x1a, 0x6e, 0xac, 0xfa, 0x66, 0xef, 0x26,
	};
	static const u8 shake256_empty[32] = {
		0x46, 0xb9, 0xdd, 0x2b, 0x0b, 0xa8, 0x8d, 0x13,
		0x23, 0x3b, 0x3f, 0xeb, 0x74, 0x3e, 0xeb, 0x24,
		0x3f, 0xcd, 0x52, 0xea, 0x62, 0xb8, 0x1b, 0x82,
		0xb5, 0x0c, 0x27, 0x64, 0x6e, 0xd5, 0x76, 0x2f,
	};
	struct mlkem_keccak ctx;
	u8 out[64], in[500];

	fill_counter(in, sizeof(in));

	mlkem_sha3_256(out, NULL, 0);
	KUNIT_EXPECT_MEMEQ(test, out, sha3_256_empty, 32);
	mlkem_sha3_256(out, (const u8 *)"abc", 3);
	KUNIT_EXPECT_MEMEQ(test, out, sha3_256_abc, 32);
	mlkem_sha3_512(out, (const u8 *)"abc", 3);
	KUNIT_EXPECT_MEMEQ(test, out, sha3_512_abc, 64);
	mlkem_sha3_256(out, in, sizeof(in));
	KUNIT_EXPECT_MEMEQ(test, out, sha3_256_500, 32);
	mlkem_sha3_512(out, in, sizeof(in));
	KUNIT_EXPECT_MEMEQ(test, out, sha3_512_500, 64);

	mlkem_shake128_init(&ctx);
	mlkem_keccak_squeeze(&ctx, out, 32);
	KUNIT_EXPECT_MEMEQ(test, out, shake128_empty, 32);
	mlkem_shake256_init(&ctx);
	mlkem_keccak_squeeze(&ctx, out, 32);
	KUNIT_EXPECT_MEMEQ(test, out, shake256_empty, 32);
}

/*
 * Absorb and squeeze in uneven chunks that straddle the rate boundary;
 * compare SHA3-256 of 400 output bytes of SHAKE(0..499).
 */
static void mlkem_shake_split(struct kunit *test)
{
	static const u8 shake128_400[32] = {
		0x53, 0xc2, 0x44, 0xb9, 0xfb, 0x1c, 0xa1, 0xce,
		0x9d, 0xd0, 0x39, 0xd7, 0x0c, 0x8f, 0x56, 0xb8,
		0xe1, 0xd5, 0x1d, 0xc9, 0x25, 0x47, 0xbf, 0xcd,
		0x84, 0x62, 0xa5, 0x5a, 0xcf, 0x57, 0x4c, 0x1f,
	};
	static const u8 shake256_400[32] = {
		0x1e, 0x48, 0x59, 0x5c, 0xe6, 0xc7, 0x3a, 0x8b,
		0x5a, 0xd8, 0xb9, 0x07, 0xf0, 0x31, 0x4b, 0x5b,
		0xbd, 0x86, 0x92, 0x3f, 0x51, 0xf8, 0x8b, 0x68,
		0x7f, 0x76, 0x93, 0x48, 0xa4, 0x82, 0xe8, 0xb7,
	};
	static const size_t chunks[] = { 1, 7, 167, 2, 136, 0, 87 };
	const u8 *expect[2] = { shake128_400, shake256_400 };
	struct mlkem_keccak ctx;
	u8 in[500], out[400], digest[32];
	size_t off, n, i;
	int v;

	fill_counter(in, sizeof(in));
	for (v = 0; v < 2; v++) {
		if (v)
			mlkem_shake256_init(&ctx);
		else
			mlkem_shake128_init(&ctx);

		for (off = 0, i = 0; off < sizeof(in); off += n, i++) {
			n = min(chunks[i % ARRAY_SIZE(chunks)],
				sizeof(in) - off);
			mlkem_keccak_absorb(&ctx, in + off, n);
		}
		for (off = 0, i = 0; off < sizeof(out); off += n, i++) {
			n = min(chunks[(i + 3) % ARRAY_SIZE(chunks)],
				sizeof(out) - off);
			mlkem_keccak_squeeze(&ctx, out + off, n);
		}
		mlkem_sha3_256(digest, out, sizeof(out));
		KUNIT_EXPECT_MEMEQ(test, digest, expect[v], 32);
	}
}

struct mlkem_bufs {
	u8 seed[MLKEM768_SEED_SIZE];
	u8 msg[MLKEM768_MSG_SIZE];
	u8 ek[MLKEM768_EK_SIZE];
	u8 dk[MLKEM768_DK_SIZE];
	u8 ct[MLKEM768_CT_SIZE];
	u8 ct1[MLKEM768_CT_SIZE];
	u8 k[MLKEM768_SS_SIZE];
	u8 kk[MLKEM768_SS_SIZE];
	u8 k1[MLKEM768_SS_SIZE];
	struct mlkem_keccak s, o;
};

static void mlkem_accumulated(struct kunit *test, int n, const u8 expect[32])
{
	struct mlkem_bufs *b = kunit_kzalloc(test, sizeof(*b), GFP_KERNEL);
	u8 out[32];
	int i;

	KUNIT_ASSERT_NOT_NULL(test, b);
	mlkem_shake128_init(&b->s);
	mlkem_shake128_init(&b->o);

	for (i = 0; i < n; i++) {
		mlkem_keccak_squeeze(&b->s, b->seed, sizeof(b->seed));
		KUNIT_ASSERT_EQ(test, 0,
				mlkem768_keygen_derand(b->ek, b->dk, b->seed));
		mlkem_keccak_absorb(&b->o, b->ek, sizeof(b->ek));

		mlkem_keccak_squeeze(&b->s, b->msg, sizeof(b->msg));
		KUNIT_ASSERT_EQ(test, 0,
				mlkem768_encaps_derand(b->ct, b->k, b->ek,
						       b->msg));
		mlkem_keccak_absorb(&b->o, b->ct, sizeof(b->ct));
		mlkem_keccak_absorb(&b->o, b->k, sizeof(b->k));

		KUNIT_ASSERT_EQ(test, 0, mlkem768_decaps(b->kk, b->ct, b->dk));
		KUNIT_ASSERT_MEMEQ(test, b->kk, b->k, sizeof(b->k));

		mlkem_keccak_squeeze(&b->s, b->ct1, sizeof(b->ct1));
		KUNIT_ASSERT_EQ(test, 0, mlkem768_decaps(b->k1, b->ct1, b->dk));
		mlkem_keccak_absorb(&b->o, b->k1, sizeof(b->k1));
	}

	mlkem_keccak_squeeze(&b->o, out, sizeof(out));
	KUNIT_EXPECT_MEMEQ(test, out, expect, 32);
}

static void mlkem_accumulated_100(struct kunit *test)
{
	static const u8 expect[32] = {
		0x11, 0x14, 0xb1, 0xb6, 0x69, 0x9e, 0xd1, 0x91,
		0x73, 0x4f, 0xa3, 0x39, 0x37, 0x6a, 0xfa, 0x7e,
		0x28, 0x5c, 0x9e, 0x6a, 0xcf, 0x6f, 0xf0, 0x17,
		0x7d, 0x34, 0x66, 0x96, 0xce, 0x56, 0x44, 0x15,
	};

	mlkem_accumulated(test, 100, expect);
}

static void mlkem_accumulated_10000(struct kunit *test)
{
	static const u8 expect[32] = {
		0x8a, 0x51, 0x8c, 0xc6, 0x3d, 0xa3, 0x66, 0x32,
		0x2a, 0x8e, 0x7a, 0x81, 0x8c, 0x7a, 0x0d, 0x63,
		0x48, 0x3c, 0xb3, 0x52, 0x8d, 0x34, 0xa4, 0xcf,
		0x42, 0xf3, 0x5d, 0x5a, 0xd7, 0x3f, 0x22, 0xfc,
	};

	mlkem_accumulated(test, 10000, expect);
}

static struct mlkem_bufs *keypair_from_counter(struct kunit *test)
{
	struct mlkem_bufs *b = kunit_kzalloc(test, sizeof(*b), GFP_KERNEL);

	KUNIT_ASSERT_NOT_NULL(test, b);
	fill_counter(b->seed, sizeof(b->seed));
	fill_counter(b->msg, sizeof(b->msg));
	KUNIT_ASSERT_EQ(test, 0, mlkem768_keygen_derand(b->ek, b->dk, b->seed));
	return b;
}

/* FIPS 203 section 7.2: a coefficient of q is rejected, q - 1 is not. */
static void mlkem_ek_modulus_check(struct kunit *test)
{
	struct mlkem_bufs *b = keypair_from_counter(test);

	/* Coefficient 0 is ek[0] | (ek[1] & 0x0f) << 8. */
	b->ek[0] = 0x00;
	b->ek[1] = (b->ek[1] & 0xf0) | 0x0d;	/* 3328 = q - 1 */
	KUNIT_EXPECT_TRUE(test, mlkem768_ek_valid(b->ek));
	KUNIT_EXPECT_EQ(test, 0,
			mlkem768_encaps_derand(b->ct, b->k, b->ek, b->msg));

	b->ek[0] = 0x01;			/* 3329 = q */
	KUNIT_EXPECT_FALSE(test, mlkem768_ek_valid(b->ek));
	KUNIT_EXPECT_EQ(test, -EINVAL,
			mlkem768_encaps_derand(b->ct, b->k, b->ek, b->msg));
	KUNIT_EXPECT_EQ(test, -EINVAL, mlkem768_encaps(b->ct, b->k, b->ek));

	/* Last coefficient: ek[1150] >> 4 | ek[1151] << 4 = 0xfff. */
	fill_counter(b->seed, sizeof(b->seed));
	KUNIT_ASSERT_EQ(test, 0, mlkem768_keygen_derand(b->ek, b->dk, b->seed));
	b->ek[1150] |= 0xf0;
	b->ek[1151] = 0xff;
	KUNIT_EXPECT_FALSE(test, mlkem768_ek_valid(b->ek));
	KUNIT_EXPECT_EQ(test, -EINVAL,
			mlkem768_encaps_derand(b->ct, b->k, b->ek, b->msg));
}

/* A tampered ciphertext yields J(z || ct), not an error, across all word lanes. */
static void mlkem_implicit_rejection(struct kunit *test)
{
	static const size_t pos[] = { 0, 1, 2, 3, 4, 5, 6, 7, MLKEM768_CT_SIZE - 1 };
	struct mlkem_bufs *b = keypair_from_counter(test);
	struct mlkem_keccak ctx;
	size_t i;

	for (i = 0; i < ARRAY_SIZE(pos); i++) {
		KUNIT_ASSERT_EQ(test, 0,
				mlkem768_encaps_derand(b->ct, b->k, b->ek, b->msg));
		b->ct[pos[i]] ^= (u8)(0x01U << (i & 7));
		KUNIT_ASSERT_EQ(test, 0, mlkem768_decaps(b->kk, b->ct, b->dk));
		KUNIT_EXPECT_MEMNEQ(test, b->kk, b->k, MLKEM768_SS_SIZE);

		mlkem_shake256_init(&ctx);
		mlkem_keccak_absorb(&ctx, b->dk + MLKEM768_DK_SIZE - 32, 32);
		mlkem_keccak_absorb(&ctx, b->ct, MLKEM768_CT_SIZE);
		mlkem_keccak_squeeze(&ctx, b->k1, MLKEM768_SS_SIZE);
		KUNIT_EXPECT_MEMEQ(test, b->kk, b->k1, MLKEM768_SS_SIZE);
	}
}

/* FIPS 203 section 7.3: dk whose stored H(ek) mismatches is rejected. */
static void mlkem_dk_hash_check(struct kunit *test)
{
	struct mlkem_bufs *b = keypair_from_counter(test);

	KUNIT_ASSERT_EQ(test, 0,
			mlkem768_encaps_derand(b->ct, b->k, b->ek, b->msg));
	b->dk[MLKEM768_DK_SIZE - 64] ^= 0x80;
	KUNIT_EXPECT_EQ(test, -EINVAL, mlkem768_decaps(b->kk, b->ct, b->dk));
}

static void mlkem_random_roundtrip(struct kunit *test)
{
	struct mlkem_bufs *b = kunit_kzalloc(test, sizeof(*b), GFP_KERNEL);
	int i;

	KUNIT_ASSERT_NOT_NULL(test, b);
	for (i = 0; i < 8; i++) {
		KUNIT_ASSERT_EQ(test, 0, mlkem768_keygen(b->ek, b->dk));
		KUNIT_ASSERT_EQ(test, 0, mlkem768_encaps(b->ct, b->k, b->ek));
		KUNIT_ASSERT_EQ(test, 0, mlkem768_decaps(b->kk, b->ct, b->dk));
		KUNIT_EXPECT_MEMEQ(test, b->kk, b->k, MLKEM768_SS_SIZE);
	}
}

static struct kunit_case mlkem_test_cases[] = {
	KUNIT_CASE(mlkem_sha3_vectors),
	KUNIT_CASE(mlkem_shake_split),
	KUNIT_CASE(mlkem_accumulated_100),
	KUNIT_CASE_SLOW(mlkem_accumulated_10000),
	KUNIT_CASE(mlkem_ek_modulus_check),
	KUNIT_CASE(mlkem_implicit_rejection),
	KUNIT_CASE(mlkem_dk_hash_check),
	KUNIT_CASE(mlkem_random_roundtrip),
	{},
};

static struct kunit_suite mlkem_test_suite = {
	.name = "mlkem768",
	.test_cases = mlkem_test_cases,
};
kunit_test_suite(mlkem_test_suite);

MODULE_DESCRIPTION("KUnit tests for ML-KEM-768");
MODULE_LICENSE("GPL");
