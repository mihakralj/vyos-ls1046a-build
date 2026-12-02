/* Host ASan/UBSan test for qman_ceetm_bps2tokenrate() 11-bit whole-part & u64 overflow bounds. */
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <limits.h>

typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define U64_MAX UINT64_MAX
#define EXPORT_SYMBOL_GPL(x)
#define BUILD_BUG_ON(cond) ((void)0)

struct qm_ceetm_rate {
	u32 whole;
	u32 fraction;
};

/* Stub wire structs sized to satisfy BUILD_BUG_ONs */
struct qm_mcc_ceetm_lfqmt_config { char b[63]; };
struct qm_mcc_ceetm_cq_config { char b[63]; };
struct qm_mcc_ceetm_dct_config { char b[63]; };
struct qm_mcc_ceetm_class_scheduler_config { char b[63]; };
struct qm_mcr_ceetm_class_scheduler_query { char b[64]; };
struct qm_mcc_ceetm_mapping_shaper_tcfc_config { char b[63]; };
struct qm_mcr_ceetm_mapping_shaper_tcfc_query { char b[64]; };
struct qm_mcc_ceetm_ccgr_config { char b[63]; };
struct qm_mcc_ceetm_cq_peek_pop_xsfdrread { char b[63]; };
struct qm_mcr_ceetm_cq_peek_pop_xsfdrread { char b[64]; };
struct qm_mcc_ceetm_statistics_query_write { char b[63]; };
struct qm_mcr_ceetm_statistics_query { char b[64]; };
struct qm_mcc_ceetm_cq_query { char b[63]; };
struct qm_mcr_ceetm_cq_query { char b[64]; };

static inline u64 div64_u64(u64 dividend, u64 divisor)
{
	return dividend / divisor;
}

#define ROUNDING(n, d, r) \
	(((r) < 0) ? div64_u64((n), (d)) : \
	(((r) > 0) ? div64_u64(((n) + (d) - 1), (d)) : \
	div64_u64(((n) + ((d) / 2)), (d))))

static u32 qman_clk = 350000000U;	/* 350 MHz (LS1046A) */
static u16 test_pres = 11983U;		/* (0x400000*100/1000)*10000000/350e6 */

static int qman_ceetm_get_prescaler(u16 *pres)
{
	*pres = test_pres;
	return 0;
}

#include "bps2tokenrate_body.h"

int main(void)
{
	struct qm_ceetm_rate tr;
	int rc;

	/* 0 bps is valid */
	rc = qman_ceetm_bps2tokenrate(0, &tr, 0);
	assert(rc == 0 && tr.whole == 0 && tr.fraction == 0);

	/* 10 Gbit/s line rate must succeed and fit in 11 bits */
	rc = qman_ceetm_bps2tokenrate(10000000000ULL, &tr, 0);
	assert(rc == 0 && tr.whole <= 0x7ffU && tr.fraction <= 0x1fffU);
	assert(tr.whole > 1000U);

	/* 16.5 Gbit/s and 20 Gbit/s exceed 11-bit whole field (0x7ff = ~16.38 Gbit/s) */
	rc = qman_ceetm_bps2tokenrate(16500000000ULL, &tr, 0);
	assert(rc == -ERANGE);
	rc = qman_ceetm_bps2tokenrate(20000000000ULL, &tr, 0);
	assert(rc == -ERANGE);

	/* Huge values that would overflow (bps << 16) or (temp << 16) must return -ERANGE */
	rc = qman_ceetm_bps2tokenrate((1ULL << 48), &tr, 0);
	assert(rc == -ERANGE);
	rc = qman_ceetm_bps2tokenrate(U64_MAX, &tr, 0);
	assert(rc == -ERANGE);

	/* Different QMan clock (400 MHz, pres=10485) */
	qman_clk = 400000000U;
	test_pres = 10485U;
	rc = qman_ceetm_bps2tokenrate(10000000000ULL, &tr, 0);
	assert(rc == 0 && tr.whole <= 0x7ffU);
	rc = qman_ceetm_bps2tokenrate(17000000000ULL, &tr, 0);
	assert(rc == -ERANGE);

	puts("ceetm_rate_bounds: PASS");
	return 0;
}
