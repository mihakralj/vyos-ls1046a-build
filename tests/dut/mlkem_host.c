/* Runs the kernel's ML-KEM-768 KUnit suite, with its published vectors, on the build host. */
#include "mlkem_host.h"
#include "kernel/common/files/lib/crypto/mlkem.c"
#include "kernel/common/files/lib/crypto/tests/mlkem_kunit.c"

static void allocation_failure(struct kunit *test)
{
	struct mlkem_bufs *b = keypair_from_counter(test);

	alloc_fail = 1;
	KUNIT_EXPECT_EQ(test, -ENOMEM, mlkem768_keygen(b->ek, b->dk));
	KUNIT_EXPECT_EQ(test, -ENOMEM, mlkem768_encaps(b->ct, b->k, b->ek));
	KUNIT_EXPECT_EQ(test, -ENOMEM, mlkem768_decaps(b->kk, b->ct, b->dk));
	alloc_fail = 0;
}

static void run(const char *name, void (*fn)(struct kunit *test))
{
	struct kunit test = { 0 };

	fn(&test);
	while (test.used)
		free(test.mem[--test.used]);
	printf("ok %s\n", name);
}

int main(void)
{
	struct kunit_case *c;

	for (c = mlkem_test_suite.test_cases; c->run; c++)
		run(c->name, c->run);
	run("allocation_failure", allocation_failure);
	return 0;
}
