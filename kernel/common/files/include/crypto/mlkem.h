/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * ML-KEM-768 (FIPS 203) key encapsulation.
 *
 * All functions may sleep: they allocate a heap workspace with GFP_KERNEL.
 */
#ifndef _CRYPTO_MLKEM_H
#define _CRYPTO_MLKEM_H

#include <linux/types.h>

#define MLKEM768_SEED_SIZE	64	/* d || z */
#define MLKEM768_MSG_SIZE	32	/* encapsulation randomness m */
#define MLKEM768_EK_SIZE	1184	/* encapsulation (public) key */
#define MLKEM768_DK_SIZE	2400	/* expanded decapsulation key */
#define MLKEM768_CT_SIZE	1088	/* ciphertext */
#define MLKEM768_SS_SIZE	32	/* shared secret */

int mlkem768_keygen_derand(u8 ek[MLKEM768_EK_SIZE], u8 dk[MLKEM768_DK_SIZE],
			   const u8 seed[MLKEM768_SEED_SIZE]);
int mlkem768_keygen(u8 ek[MLKEM768_EK_SIZE], u8 dk[MLKEM768_DK_SIZE]);

/* FIPS 203 section 7.2 encapsulation key (modulus) check; never sleeps. */
bool mlkem768_ek_valid(const u8 ek[MLKEM768_EK_SIZE]);

/* Return -EINVAL if @ek fails the FIPS 203 encapsulation key check. */
int mlkem768_encaps_derand(u8 ct[MLKEM768_CT_SIZE], u8 ss[MLKEM768_SS_SIZE],
			   const u8 ek[MLKEM768_EK_SIZE],
			   const u8 m[MLKEM768_MSG_SIZE]);
int mlkem768_encaps(u8 ct[MLKEM768_CT_SIZE], u8 ss[MLKEM768_SS_SIZE],
		    const u8 ek[MLKEM768_EK_SIZE]);

/*
 * Return -EINVAL if @dk fails the FIPS 203 decapsulation key hash check.
 * An invalid ciphertext is not an error: it yields the implicit-rejection
 * secret, as the standard requires.
 */
int mlkem768_decaps(u8 ss[MLKEM768_SS_SIZE], const u8 ct[MLKEM768_CT_SIZE],
		    const u8 dk[MLKEM768_DK_SIZE]);

/* Keccak sponge state; the helpers below are visible only to KUnit. */
struct mlkem_keccak {
	u64 st[25];
	unsigned int rate;
	unsigned int pos;
	u8 dsep;
	bool squeezing;
};

#if IS_ENABLED(CONFIG_KUNIT)
void mlkem_shake128_init(struct mlkem_keccak *ctx);
void mlkem_shake256_init(struct mlkem_keccak *ctx);
void mlkem_keccak_absorb(struct mlkem_keccak *ctx, const u8 *in, size_t len);
void mlkem_keccak_squeeze(struct mlkem_keccak *ctx, u8 *out, size_t len);
void mlkem_sha3_256(u8 out[32], const u8 *in, size_t len);
void mlkem_sha3_512(u8 out[64], const u8 *in, size_t len);
#endif

#endif /* _CRYPTO_MLKEM_H */
