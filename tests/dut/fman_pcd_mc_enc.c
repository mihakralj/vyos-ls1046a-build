/*
 * Host ASan/UBSan harness for the F-355 record encoders
 * (kernel/common/files/include/linux/fsl/fman_pcd_mc.h). Prints the encoded
 * records as hex for tests/test_w3_5_multicast.py, which compares them with
 * an independent byte model of specs/w3-5-multicast-replicate-spec.md A3.
 */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <linux/fsl/fman_pcd_mc.h>

#define CHECK(c)							\
	do {								\
		if (!(c)) {						\
			fprintf(stderr, "%s:%d: CHECK(%s) failed\n",	\
				__FILE__, __LINE__, #c);		\
			exit(1);					\
		}							\
	} while (0)

static void dump(const char *tag, const u8 *r)
{
	unsigned int i;

	printf("%s ", tag);
	for (i = 0; i < FMAN_PCD_MC_REC_USED; i++)
		printf("%02x", r[i]);
	printf("\n");
}

static struct fman_pcd_mc_member mem(u32 fqid, u16 eth_type)
{
	struct fman_pcd_mc_member m = {
		.tx_fqid = fqid,
		.eth_type = eth_type,
		.dst = { 0x01, 0x00, 0x5e, 0x01, 0x02, 0x03 },
		.src = { 0x02, 0x11, 0x22, 0x33, 0x44, 0x55 },
	};

	return m;
}

int main(void)
{
	struct fman_pcd_mc_member m[FMAN_PCD_MC_MAX_MEMBERS + 1];
	u8 r[FMAN_PCD_MC_REC_USED + 8];
	u8 key[FMAN_PCD_MC_ROOT_KEY_SIZE];
	unsigned int i;

	/* Layout invariants the swap and the walker depend on. */
	CHECK(FMAN_PCD_MC_ROOT_REPL_OFF % 8 == 0);
	CHECK(FMAN_PCD_MC_ROOT_OPC_OFF == 8 + ((FMAN_PCD_MC_ROOT_KEY_SIZE + 3) & ~3));
	CHECK(FMAN_PCD_MC_ROOT_PARAM_OFF == FMAN_PCD_MC_ROOT_OPC_OFF + 16);
	CHECK(FMAN_PCD_MC_ROOT_CTX_PTR_OFF + 8 <= FMAN_PCD_MC_REC_USED);
	CHECK(FMAN_PCD_MC_MEMBER_CTX_PTR_OFF + 8 <= FMAN_PCD_MC_REC_USED);

	for (i = 0; i < FMAN_PCD_MC_MAX_MEMBERS + 1; i++)
		m[i] = mem(0x1000 + i, 0x0800);
	CHECK(fman_pcd_mc_members_check(m, 0) == -EINVAL);
	CHECK(fman_pcd_mc_members_check(m, 1) == 0);
	CHECK(fman_pcd_mc_members_check(m, FMAN_PCD_MC_MAX_MEMBERS) == 0);
	CHECK(fman_pcd_mc_members_check(m, FMAN_PCD_MC_MAX_MEMBERS + 1) == -EINVAL);
	m[3].tx_fqid = m[1].tx_fqid;
	CHECK(fman_pcd_mc_members_check(m, 4) == -EEXIST);
	m[3].tx_fqid = 0x1003;
	m[2].eth_type = 0x86dd;
	CHECK(fman_pcd_mc_members_check(m, 4) == -EINVAL);	/* mixed */
	m[2].eth_type = 0x0800;
	m[0].tx_fqid = 0x01000000;
	CHECK(fman_pcd_mc_members_check(m, 1) == -EINVAL);
	m[0].tx_fqid = 0x1000;

	CHECK(fman_pcd_mc_addr_ok(0x0000fffffffffff8ULL));
	CHECK(!fman_pcd_mc_addr_ok(0));
	CHECK(!fman_pcd_mc_addr_ok(0x1004));
	CHECK(!fman_pcd_mc_addr_ok(0x0001000000000000ULL));

	/* Member with a successor, then the terminator. */
	memset(r, 0, sizeof(r));
	CHECK(fman_pcd_mc_encode_member(r, &m[0], 0x0000001234567800ULL,
					0x0000001234567540ULL) == 0);
	dump("member_next", r);
	memset(r, 0, sizeof(r));
	m[1] = mem(0xabcdef, 0x86dd);
	m[1].dst[0] = 0x33;
	m[1].dst[1] = 0x33;
	CHECK(fman_pcd_mc_encode_member(r, &m[1], 0, 0x0000000087654340ULL) == 0);
	dump("member_last", r);
	CHECK(fman_pcd_mc_encode_member(r, &m[0], 0x1004, 0) == -EINVAL);

	for (i = 0; i < sizeof(key); i++)
		key[i] = (u8)(0xa0 + i);
	memset(r, 0, sizeof(r));
	CHECK(fman_pcd_mc_encode_root(r, key, 0x0800, 0x00123456,
				      0x0000004000000200ULL,
				      0x0000004000000140ULL) == 0);
	dump("root_v4", r);
	memset(r, 0, sizeof(r));
	CHECK(fman_pcd_mc_encode_root(r, key, 0x86dd, 0x7f001000,
				      0x0000ffffffffff00ULL, 0x40ULL) == 0);
	dump("root_v6", r);
	CHECK(fman_pcd_mc_encode_root(r, key, 0x8100, 0x10, 0x200, 0) == -EINVAL);
	CHECK(fman_pcd_mc_encode_root(r, key, 0x0800, 0x10, 0x204, 0) == -EINVAL);
	CHECK(fman_pcd_mc_encode_root(r, key, 0x0800, 0, 0x200, 0) == -EINVAL);

	printf("fman_pcd_mc_enc: all checks passed\n");
	return 0;
}
