"""Host regression tests for the parts FMan -> SEC -> FMan is built on (T-OA-C2)."""

from pathlib import Path
import os
import re
import subprocess

import pytest


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
TREE = Path(os.environ.get("KERNEL_TREE", ROOT / "work/linux-roundtrip"))
PORT = TREE / "drivers/net/ethernet/freescale/fman/fman_port.c"
PDB = TREE / "drivers/crypto/caam/pdb.h"
ESP = ROOT / "kernel/common/files/drivers/crypto/caam/esp_sa.c"
XFRM = ROOT / "kernel/ask/oot-modules/ask/ask_xfrm.c"

PORT_HARNESS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <errno.h>
typedef uint32_t u32;
#define __iomem
#define EXPORT_SYMBOL(x)
#define EXPORT_SYMBOL_GPL(x)
#define dev_dbg(...) ((void)0)
#define dev_warn_ratelimited(...) ((void)0)
#define udelay(x) ((void)0)
#define ioread32be(p) (*(p))
#define iowrite32be(v, p) (*(p) = (v))
#define is_init_done(cfg) (!(cfg))
#define QMI_PORT_CFG_EN 0x80000000u
#define QMI_PORT_STATUS_DEQ_FD_BSY 0x20000000u
#define BMI_PORT_CFG_EN 0x80000000u
#define BMI_PORT_STATUS_BSY 0x80000000u
enum { FMAN_PORT_TYPE_TX, FMAN_PORT_TYPE_RX, FMAN_PORT_TYPE_OH };
struct bmi { struct { u32 fmbm_rcfg, fmbm_rst; } rx; struct { u32 fmbm_tcfg, fmbm_tst; } tx;
	     struct { u32 fmbm_ocfg, fmbm_ost; } oh; };
struct qmi { u32 fmqm_pnc, fmqm_pns; };
struct fman_port { void *dev, *cfg; int port_type, port_id; struct bmi *bmi_regs; struct qmi *qmi_regs; };
int fman_port_disable(struct fman_port *port);
int fman_port_enable(struct fman_port *port);
#include "driver.h"
int main(void)
{
	struct bmi b = { 0 };
	struct qmi q = { .fmqm_pnc = 0x10000000 };
	struct fman_port p = { .port_type = FMAN_PORT_TYPE_OH, .bmi_regs = &b, .qmi_regs = &q };

	assert(!fman_port_oh_enable(&p, true));
	assert(b.oh.fmbm_ocfg & BMI_PORT_CFG_EN);
	assert(q.fmqm_pnc == 0x90000000);	/* without EN here the port never dequeues */
	assert(!b.rx.fmbm_rcfg && !b.tx.fmbm_tcfg);
	assert(!fman_port_oh_enable(&p, false));
	assert(!(b.oh.fmbm_ocfg & BMI_PORT_CFG_EN) && q.fmqm_pnc == 0x10000000);
	p.port_type = FMAN_PORT_TYPE_TX;
	assert(fman_port_oh_enable(&p, true) == -EINVAL && !b.tx.fmbm_tcfg);
	return 0;
}
"""

PDB_HARNESS = r"""
#include <stddef.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64; typedef u32 __be32;
#define __packed __attribute__((packed))
#define __aligned(x) __attribute__((aligned(x)))
#include "structs.h"
#define AT(field, word) _Static_assert(offsetof(struct ipsec_encap_pdb, field) == 4 * (word), #field)
/* SEC reference manual, tables 9-15 and 9-32 */
AT(options, 0); AT(seq_num_ext_hi, 1); AT(seq_num, 2); AT(gcm.salt, 3); AT(gcm.iv, 5); AT(cbc, 3);
AT(spi, 7); AT(ip_hdr_len, 8); AT(ip_hdr, 9);
_Static_assert(sizeof(struct ipsec_encap_pdb) == 36, "size");
/* table 9-20 */
_Static_assert(offsetof(struct ipsec_decap_pdb, seq_num) == 16, "decap seq_num");
_Static_assert(sizeof(struct ipsec_decap_pdb) == 36, "decap size");
int main(void) { return 0; }
"""


def build_and_run(tmp_path, harness):
    (tmp_path / "t.c").write_text(harness)
    made = subprocess.run(["cc", "-std=gnu11", "-Wall", "-Werror", f"-I{tmp_path}", str(tmp_path / "t.c"),
                           "-o", str(tmp_path / "t")], capture_output=True, text=True)
    assert made.returncode == 0, made.stderr
    ran = subprocess.run([str(tmp_path / "t")], capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr


def need(path):
    if not path.exists():
        pytest.skip("no patched kernel tree; set KERNEL_TREE")
    return path.read_text()


def test_offline_port_enable_also_enables_its_queue_interface(tmp_path):
    functions = re.findall(r"^int (?:fman_port_(?:oh_enable|enable|disable))\([^;{]*\)\n\{.*?^\}\n",
                           need(PORT), re.M | re.S)
    assert len(functions) == 3
    (tmp_path / "driver.h").write_text("\n".join(functions))
    build_and_run(tmp_path, PORT_HARNESS)


def test_esp_pdb_matches_the_sec_manual(tmp_path):
    structs = re.findall(r"^struct ipsec_(?:en|de)cap_\w+ \{.*?^\}[^;]*;\n", need(PDB), re.M | re.S)
    assert len(structs) == 10
    (tmp_path / "structs.h").write_text("\n".join(structs))
    build_and_run(tmp_path, PDB_HARNESS)


# Kernel names that the CAAM descriptor headers and esp_sa.c's builder need. The SEC is big-endian here.
ESP_SHIM = r"""
#include <arpa/inet.h>
#include <assert.h>
#include <endian.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <netinet/in.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64; typedef int32_t s32;
typedef u32 __be32; typedef u16 __be16; typedef u64 dma_addr_t; typedef u32 __le32; typedef u64 __le64; typedef u64 __be64;
#define __packed __attribute__((packed))
#define __aligned(x) __attribute__((aligned(x)))
#define __iomem
#define BIT(n) (1u << (n))
#define GENMASK(h, l) (((~0u) << (l)) & (~0u >> (31 - (h))))
#define U32_MAX 0xffffffffu
#define IPDEFTTL 64
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define ALIGN(x, a) (((x) + (a) - 1) & ~((a) - 1))
#define upper_32_bits(n) ((u32)((u64)(n) >> 32))
#define lower_32_bits(n) ((u32)(n))
#define be32_to_cpu be32toh
#define cpu_to_caam32(x) ((u32)htobe32((u32)(x)))
#define caam32_to_cpu(x) ((u32)be32toh(x))
#define cpu_to_caam64(x) ((u64)htobe64(x))
#define pr_debug(...) ((void)0)
#define cpu_to_caam_dma cpu_to_caam64
#define cpu_to_be32 htobe32
#define IS_ENABLED(x) 0
#define PRINT_POS
static bool caam_little_end; static size_t caam_ptr_sz = 8;
struct iphdr { u8 ihl:4, version:4; u8 tos; u16 tot_len, id, frag_off; u8 ttl, protocol; u16 check; u32 saddr, daddr; };
static u16 ip_fast_csum(const void *d, unsigned int ihl)
{ const u16 *w = d; u32 s = 0; for (unsigned int i = 0; i < ihl * 2; i++) s += w[i];
  s = (s & 0xffff) + (s >> 16); return ~(s + (s >> 16)); }
struct caam_esp_params { bool encap; const char *cipher; const u8 *key; unsigned int key_len; const char *auth;
  const u8 *auth_key; unsigned int auth_key_len, icv_len; __be32 spi, saddr, daddr; bool copy_df;
  u32 last_seq; unsigned int replay_window; u32 out_fqid; u8 bpid; u16 buf_size; };
#define CAAM_ESP_HEADROOM 128
"""

ESP_HARNESS = r"""
#define W(i) be32toh(d[i])
#define AUTH_DMA 0x812345670ull
static void common(const u32 *d, int pdb_words, int key_words, bool hmac, int split_len, u32 op)
{
	int at = 1 + pdb_words, n = W(0) & 0x7f, skip = 2 + key_words + (hmac ? 3 : 0);

	assert((W(0) & 0x700) == HDR_SHARE_SERIAL);
	assert(!(W(0) & HDR_SAVECTX));			/* GCM state must not reach the next packet */
	assert(((W(0) >> HDR_START_IDX_SHIFT) & 0x3f) == at);
	assert((W(at) & 0xff) == skip);			/* the keys are skipped when already loaded */
	if (hmac) {
		assert(W(at + 1) == (u32)(CMD_KEY | CLASS_2 | KEY_DEST_MDHA_SPLIT | KEY_ENC | split_len));
		assert(W(at + 2) == 0x8 && W(at + 3) == 0x12345670);
	}
	at += skip;
	assert(W(at - key_words - 1) == (CMD_KEY | CLASS_1 | KEY_IMM | KEY_DEST_CLASS_REG | key_words * 4));
	assert(W(at - key_words) == 0x00010203);
	assert(W(at) == (CMD_OPERATION | 0x00110000 | op));
	/* Every job stores the whole PDB back, after the protocol. */
	assert(W(at + 2) == (CMD_STORE | LDST_CLASS_DECO | LDST_SRCDST_WORD_DESCBUF_SHARED | 1 << LDST_OFFSET_SHIFT | pdb_words));
	assert(at + 4 == n && n <= 50);			/* the queue interface adds up to 13 words of its own */
}
/* Expected values: SEC manual tables 9-15, 9-20 and 9-29 to 9-36, PROTINFO codes, RFC 3686, 4106 and 4309. */
static const struct { const char *cipher, *auth; int icv, salt; u32 proto, opt; int split; } suites[] = {
	{ "rfc4106(gcm(aes))", NULL, 8, 4, 0x1200, 0 }, { "rfc4106(gcm(aes))", NULL, 12, 4, 0x1300, 0 },
	{ "rfc4106(gcm(aes))", NULL, 16, 4, 0x1400, 0 }, { "rfc4309(ccm(aes))", NULL, 8, 3, 0x0e00, 0x5b030000 },
	{ "rfc4309(ccm(aes))", NULL, 12, 3, 0x0f00, 0x6b030000 }, { "rfc4309(ccm(aes))", NULL, 16, 3, 0x1000, 0x7b030000 },
	{ "rfc3686(ctr(aes))", "hmac(sha256)", 16, 4, 0x0d0c, 1, 64 }, { "cbc(aes)", "hmac(md5)", 12, 0, 0x0c01, 0, 32 },
	{ "cbc(aes)", "hmac(md5)", 16, 0, 0x0c06, 0, 32 }, { "cbc(aes)", "hmac(sha1)", 12, 0, 0x0c02, 0, 40 },
	{ "cbc(aes)", "hmac(sha1)", 20, 0, 0x0c07, 0, 40 }, { "cbc(aes)", "hmac(sha256)", 16, 0, 0x0c0c, 0, 64 },
	{ "cbc(aes)", "hmac(sha384)", 24, 0, 0x0c0d, 0, 128 }, { "cbc(aes)", "hmac(sha512)", 32, 0, 0x0c0e, 0, 128 },
	{ "cbc(des3_ede)", "hmac(sha1)", 12, 0, 0x0302, 0, 40 },
};
int main(void)
{
	u8 key[36]; u32 d[64]; struct esp_suite s;
	struct caam_esp_params good, p = { .key = key, .auth_key = key, .auth_key_len = 16, .spi = htobe32(0x1000),
		.saddr = inet_addr("192.0.2.1"), .daddr = inet_addr("192.0.2.2"), .out_fqid = 1, .buf_size = 2048 };

	for (int i = 0; i < 36; i++) key[i] = i;
	for (unsigned int n = 0; n < ARRAY_SIZE(suites); n++)
	for (int aes = 16; aes <= 32; aes += 8) {
		const bool ctr = suites[n].salt;
		u32 salt = 0;

		p.cipher = suites[n].cipher; p.auth = suites[n].auth; p.icv_len = suites[n].icv; p.key_len = aes + suites[n].salt;
		if (suites[n].proto >> 8 == 3 && aes != 24) {
			assert(esp_find_suite(&p, &s) == -EOPNOTSUPP);
			continue;
		}
		assert(!esp_find_suite(&p, &s));
		if (s.auth) {
			assert(split_key_len(s.auth->algsel) == (u32)suites[n].split);
			assert(split_key_pad_len(s.auth->algsel) <= ESP_SPLIT_KEY_MAX && s.auth->block_len <= ESP_SPLIT_KEY_MAX);
			s.auth_key = AUTH_DMA; s.auth_key_len = suites[n].split;
		}
		for (int i = 0; i < suites[n].salt; i++) salt = salt << 8 | (aes + i);

		memset(d, 0xff, sizeof(d));
		p.encap = true; p.last_seq = 0; p.replay_window = 0; p.copy_df = false;
		assert(!esp_check(&p));
		esp_build_encap(d, &p, &s, 0x1122334455660000ull);
		common(d, 14, aes / 4, s.auth, suites[n].split, OP_TYPE_ENCAP_PROTOCOL | suites[n].proto);
		/* IPv4 inside, header from the PDB, random IVs for CBC alone; the first number is 1 */
		assert(W(1) == (ctr ? 0x0004000c : 0x0004002c) && !W(2) && W(3) == 1);
		assert(W(4) == salt && W(5) == suites[n].opt);
		assert(W(6) == (ctr ? 0x11223344 : 0) && W(7) == (ctr ? 0x55660000 : 0));
		assert(W(8) == 0x1000 && W(9) == 20);
		assert(W(10) == 0x45000014 && !W(11) && W(12) >> 16 == 0x4032 && W(13) == 0xc0000201 && W(14) == 0xc0000202);
		assert(!ip_fast_csum(d + 10, 5));
		p.copy_df = true; p.last_seq = 41;
		esp_build_encap(d, &p, &s, 0);
		assert(W(1) == (ctr ? 0x4004000c : 0x4004002c) && W(3) == 42);

		p.encap = false; p.last_seq = 0;
		for (int i = 0; i < 4; i++) {
			p.replay_window = (int[]){ 0, 32, 64, 128 }[i];
			assert(!esp_check(&p));
			esp_build_decap(d, &p, &s);
			common(d, 9, aes / 4, s.auth, suites[n].split, OP_TYPE_DECAP_PROTOCOL | suites[n].proto);
			assert(W(1) == (0x00140000 | (u32[]){ 0, 0x40, 0xc0, 0x80 }[i]));
			assert(W(2) == salt && W(3) == suites[n].opt);
			for (int w = 4; w <= 9; w++) assert(!W(w));
		}
	}
	p.replay_window = 33; assert(esp_check(&p) == -EOPNOTSUPP);
	p.replay_window = 64; p.last_seq = 1; assert(esp_check(&p) == -EOPNOTSUPP);
	p.encap = true; p.last_seq = 0xfffffffd; assert(!esp_check(&p));
	p.last_seq = 0xfffffffe; assert(esp_check(&p) == -EOVERFLOW);
	p.last_seq = 0; p.out_fqid = 0; assert(esp_check(&p) == -EINVAL);

#define REFUSE(change) do { p = good; p.change; assert(esp_find_suite(&p, &s) == -EOPNOTSUPP); } while (0)
	p.cipher = "cbc(aes)"; p.key_len = 16; p.auth = "hmac(sha256)"; p.icv_len = 16; p.auth_key_len = 64; good = p;
	assert(!esp_find_suite(&p, &s));
	REFUSE(icv_len = 12);				/* sha256_96: the SEC has no such ICV */
	REFUSE(auth = NULL); REFUSE(auth = "cmac(aes)"); REFUSE(auth_key_len = 65); REFUSE(auth_key_len = 0);
	REFUSE(key_len = 20); REFUSE(key_len = 0); REFUSE(cipher = "ecb(cipher_null)"); REFUSE(cipher = "cbc(camellia)");
	p = good; p.cipher = "rfc4106(gcm(aes))"; p.key_len = 20; p.auth = NULL; good = p;
	assert(!esp_find_suite(&p, &s));
	REFUSE(icv_len = 4); REFUSE(icv_len = 20); REFUSE(key_len = 16); REFUSE(key_len = 3); REFUSE(auth = "hmac(sha256)");
	REFUSE(cipher = "rfc4543(gcm(aes))"); REFUSE(cipher = "rfc7539esp(chacha20,poly1305)");
	return 0;
}
"""


def esp_harness(tmp_path, source):
    need(PDB)
    caam = PDB.parent
    for name in ("desc.h", "desc_constr.h", "pdb.h", "key_gen.h"):
        (tmp_path / name).write_text((caam / name).read_text())
    for name in ("regs.h", "compat.h"):
        (tmp_path / name).write_text("")
    defines = re.search(r"^#define ESP_PCLID_TUNNEL.*?(?=^struct esp_hwdesc)", source, re.M | re.S).group()
    builder = re.search(r"/\* esp_build_begin.*?/\* esp_build_end \*/", source, re.S).group()
    return (ESP_SHIM + '#pragma GCC diagnostic ignored "-Wunused-function"\n#include "desc.h"\n'
            '#include "desc_constr.h"\n#include "pdb.h"\nstruct device; struct completion { int done; };\n#include "key_gen.h"\n' + defines + builder + ESP_HARNESS)


def test_esp_descriptors_for_every_cipher(tmp_path):
    build_and_run(tmp_path, esp_harness(tmp_path, ESP.read_text()))


@pytest.mark.parametrize("old, new", [
    ("HDR_SHARE_SERIAL, pdb_len", "HDR_SHARE_SERIAL | HDR_SAVECTX, pdb_len"),
    ("p->last_seq + 1", "p->last_seq"),
    ("pdb_len / CAAM_CMD_SZ,", "4,"),
    ("options |= PDBOPTS_ESP_IVSRC;", ";"),
    ("salt + 4 - len", "salt"),
    ("word += s->icv_step << 28;", ";"),
])
def test_the_descriptor_test_notices_known_mistakes(tmp_path, old, new):
    source = ESP.read_text()
    assert source.count(old) == 1
    with pytest.raises(AssertionError, match=r"main: Assertion|common: Assertion"):
        build_and_run(tmp_path, esp_harness(tmp_path, source.replace(old, new)))


XFRM_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <arpa/inet.h>
#include <linux/xfrm.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
enum { XFRM_DEV_OFFLOAD_IN = 1, XFRM_DEV_OFFLOAD_OUT, XFRM_DEV_OFFLOAD_FWD };
enum { XFRM_DEV_OFFLOAD_UNSPECIFIED, XFRM_DEV_OFFLOAD_CRYPTO, XFRM_DEV_OFFLOAD_PACKET };
#define XFRM_DEV_OFFLOAD_FLAG_ACQ 1
struct caam_esp_params { bool encap; const char *cipher; const u8 *key; unsigned int key_len; const char *auth;
  const u8 *auth_key; unsigned int auth_key_len, icv_len; __be32 spi, saddr, daddr; bool copy_df;
  u32 last_seq; unsigned int replay_window; u32 out_fqid; u8 bpid; u16 buf_size; };
struct xfrm_state {
	struct xfrm_id id; struct xfrm_mark mark; u32 if_id, tfcpad;
	struct { u8 mode, replay_window, flags; u16 family; xfrm_address_t saddr; u32 extra_flags; struct xfrm_mark smark; } props;
	struct xfrm_algo_aead *aead; struct xfrm_algo *ealg; struct xfrm_algo_auth *aalg; void *calg, *encap, *coaddr, *security;
	struct xfrm_replay_state replay; struct xfrm_replay_state_esn *replay_esn;
	struct { u8 dir, type, flags; } xso; struct { u8 family; } inner_mode;
};
#include "params.h"
int main(void)
{
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 36]; } alg = {
		.a = { "rfc4106(gcm(aes))", 288, 128 } };
	union { struct xfrm_algo a; char room[sizeof(struct xfrm_algo) + 32]; } enc = { .a = { "cbc(aes)", 256 } };
	union { struct xfrm_algo_auth a; char room[sizeof(struct xfrm_algo_auth) + 32]; } auth = {
		.a = { "hmac(sha256)", 256, 128 } };
	struct xfrm_replay_state_esn esn = { .oseq = 7, .seq = 9, .replay_window = 128 };
	struct caam_esp_params p;
	struct xfrm_state in, out = {
		.id = { .proto = IPPROTO_ESP, .spi = htonl(0x1000), .daddr.a4 = inet_addr("192.0.2.2") },
		.props = { .mode = XFRM_MODE_TUNNEL, .family = AF_INET, .flags = XFRM_STATE_AF_UNSPEC,
			   .replay_window = 32, .saddr.a4 = inet_addr("192.0.2.1") },
		.aead = &alg.a, .replay = { .oseq = 3, .seq = 5 }, .if_id = 4, .inner_mode.family = AF_INET,
		.xso = { XFRM_DEV_OFFLOAD_OUT, XFRM_DEV_OFFLOAD_PACKET } };

	assert(!ask_xfrm_params(&out, &p));
	assert(!strcmp(p.cipher, "rfc4106(gcm(aes))") && !p.auth && p.icv_len == 16);
	assert(p.encap && p.key == (u8 *)alg.a.alg_key && p.key_len == 36 && p.spi == htonl(0x1000) && p.copy_df);
	assert(p.saddr == inet_addr("192.0.2.1") && p.daddr == inet_addr("192.0.2.2"));
	assert(p.last_seq == 3 && !p.replay_window && !p.out_fqid);
	in = out; in.if_id = 0; in.xso.dir = XFRM_DEV_OFFLOAD_IN; in.props.flags |= XFRM_STATE_NOPMTUDISC;
	assert(!ask_xfrm_params(&in, &p) && !p.encap && !p.copy_df && p.last_seq == 5 && p.replay_window == 32);
	in.replay_esn = &esn;
	assert(!ask_xfrm_params(&in, &p) && p.last_seq == 9 && p.replay_window == 128);
	out.replay_esn = &esn;
	assert(!ask_xfrm_params(&out, &p) && p.last_seq == 7);
#define REFUSE(base, change) do { struct xfrm_state x = base; x.change; assert(ask_xfrm_params(&x, &p) == -EOPNOTSUPP); } while (0)
	REFUSE(out, xso.type = XFRM_DEV_OFFLOAD_CRYPTO); REFUSE(out, xso.dir = XFRM_DEV_OFFLOAD_FWD);
	REFUSE(out, xso.flags = XFRM_DEV_OFFLOAD_FLAG_ACQ); REFUSE(out, id.proto = IPPROTO_AH);
	REFUSE(out, props.mode = XFRM_MODE_TRANSPORT); REFUSE(out, props.family = AF_INET6);
	REFUSE(out, inner_mode.family = AF_INET6); REFUSE(out, aead = NULL);
	for (int bit = 1; bit < 256; bit <<= 1)
		if (bit != XFRM_STATE_NOPMTUDISC && bit != XFRM_STATE_AF_UNSPEC)
			REFUSE(out, props.flags |= bit);
	REFUSE(out, props.extra_flags = XFRM_SA_XFLAG_OSEQ_MAY_WRAP); REFUSE(out, encap = &p); REFUSE(out, calg = &p);
	REFUSE(out, coaddr = &p); REFUSE(out, tfcpad = 1); REFUSE(out, security = &p); REFUSE(out, mark.m = 1);
	REFUSE(out, props.smark.m = 1); REFUSE(in, if_id = 4);
	out.aead = NULL; out.ealg = &enc.a; REFUSE(out, if_id = 0);	/* encryption without authentication */
	out.aalg = &auth.a;
	assert(!ask_xfrm_params(&out, &p) && !strcmp(p.cipher, "cbc(aes)") && !strcmp(p.auth, "hmac(sha256)"));
	assert(p.key == (u8 *)enc.a.alg_key && p.key_len == 32 && p.icv_len == 16);
	assert(p.auth_key == (u8 *)auth.a.alg_key && p.auth_key_len == 32);
	return 0;
}
"""


def test_xfrm_states_the_sec_cannot_run_are_refused(tmp_path):
    function = re.search(r"^int ask_xfrm_params\(.*?^}\n", XFRM.read_text(), re.M | re.S).group()
    (tmp_path / "params.h").write_text(function)
    build_and_run(tmp_path, XFRM_HARNESS)
