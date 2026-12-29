/* Host stand-ins for the kernel and KUnit APIs that mlkem.c and mlkem_kunit.c use. */
#ifndef MLKEM_HOST_H
#define MLKEM_HOST_H

#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int16_t s16;
typedef int32_t s32;

#define BITS_PER_LONG (8 * (int)sizeof(long))
#define IS_ENABLED(option) 1
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define OPTIMIZER_HIDE_VAR(v) __asm__("" : "=r" (v) : "0" (v))
#define WARN_ON_ONCE(cond) assert(!(cond))
#define EXPORT_SYMBOL_GPL(symbol)
#define EXPORT_SYMBOL_IF_KUNIT(symbol)
#define VISIBLE_IF_KUNIT
#define MODULE_IMPORT_NS(ns)
#define MODULE_DESCRIPTION(text)
#define MODULE_LICENSE(text)

static inline u64 rol64(u64 word, unsigned int shift)
{
	return (word << (shift & 63)) | (word >> (-shift & 63));
}

/* Allocation: alloc_fail makes the next kmalloc() fail; every workspace must be wiped on free. */
#define GFP_KERNEL 0
static int alloc_fail;
static size_t alloc_size;

static inline void *kmalloc(size_t size, int flags)
{
	(void)flags;
	if (alloc_fail)
		return NULL;
	alloc_size = size;
	return malloc(size);
}

static inline void memzero_explicit(void *p, size_t len)
{
	memset(p, 0, len);
	__asm__ __volatile__("" : : "r" (p) : "memory");
}

static inline void free_kfree_sensitive(void *slot)
{
	void *p = *(void **)slot;

	if (p) {
		memzero_explicit(p, alloc_size);
		free(p);
	}
}
#define __free(name) __attribute__((cleanup(free_##name)))

/* Nonzero when the buffers differ, as in the kernel: the caller may use any set bit. */
static inline unsigned long crypto_memneq(const void *a, const void *b, size_t len)
{
	const u8 *x = a, *y = b;
	unsigned long diff = 0;

	while (len--)
		diff |= *x++ ^ *y++;
	return diff;
}

static inline void get_random_bytes(void *buf, size_t len)
{
	FILE *f = fopen("/dev/urandom", "rb");

	assert(f && fread(buf, 1, len, f) == len);
	fclose(f);
}

/* KUnit: every failed expectation or assertion stops the run. */
struct kunit { void *mem[4]; unsigned int used; };
struct kunit_case { void (*run)(struct kunit *test); const char *name; };
struct kunit_suite { const char *name; struct kunit_case *test_cases; };

#define KUNIT_CHECK(cond) do { \
	if (!(cond)) { \
		fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #cond); \
		exit(1); \
	} \
} while (0)
#define KUNIT_EXPECT_MEMEQ(t, a, b, n) KUNIT_CHECK(!memcmp(a, b, n))
#define KUNIT_EXPECT_MEMNEQ(t, a, b, n) KUNIT_CHECK(memcmp(a, b, n))
#define KUNIT_ASSERT_MEMEQ KUNIT_EXPECT_MEMEQ
#define KUNIT_EXPECT_EQ(t, a, b) KUNIT_CHECK((a) == (b))
#define KUNIT_ASSERT_EQ KUNIT_EXPECT_EQ
#define KUNIT_EXPECT_TRUE(t, a) KUNIT_CHECK(a)
#define KUNIT_EXPECT_FALSE(t, a) KUNIT_CHECK(!(a))
#define KUNIT_ASSERT_NOT_NULL(t, p) KUNIT_CHECK((p) != NULL)
#define KUNIT_CASE(fn) { fn, #fn }
#define KUNIT_CASE_SLOW(fn) { fn, #fn }
#define kunit_test_suite(suite)

static inline void *kunit_kzalloc(struct kunit *test, size_t size, int flags)
{
	(void)flags;
	KUNIT_CHECK(test->used < ARRAY_SIZE(test->mem));
	return test->mem[test->used++] = calloc(1, size);
}

#endif
