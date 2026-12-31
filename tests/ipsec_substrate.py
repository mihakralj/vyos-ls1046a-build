"""Host regression tests for the parts FMan -> SEC -> FMan is built on (T-OA-C2)."""

import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
TREE = Path(os.environ.get("KERNEL_TREE", ROOT / "work/linux-roundtrip"))
PORT = TREE / "drivers/net/ethernet/freescale/fman/fman_port.c"
PDB = TREE / "drivers/crypto/caam/pdb.h"
ESP = ROOT / "kernel/common/files/drivers/crypto/caam/esp_sa.c"
XFRM = ROOT / "kernel/fdo/oot-modules/fdo/fdo_xfrm.c"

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
                           "-o", str(tmp_path / "t")], capture_output=True, text=True, check=False)
    assert made.returncode == 0, made.stderr
    ran = subprocess.run([str(tmp_path / "t")], capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stderr


def need(path):
    if not path.exists():
        pytest.skip("no patched kernel tree; set KERNEL_TREE")
    return path.read_text()


def test_offline_port_enable_also_enables_its_queue_interface(tmp_path):
    functions = re.findall(r"^int (?:fman_port_(?:oh_enable|enable|disable))\([^;{]*\)\n\{.*?^\}\n",
                           need(PORT), re.MULTILINE | re.DOTALL)
    assert len(functions) == 3
    (tmp_path / "driver.h").write_text("\n".join(functions))
    build_and_run(tmp_path, PORT_HARNESS)


def test_esp_pdb_matches_the_sec_manual(tmp_path):
    structs = re.findall(r"^struct ipsec_(?:en|de)cap_\w+ \{.*?^\}[^;]*;\n", need(PDB), re.MULTILINE | re.DOTALL)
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
#define U64_MAX (~0ULL)
#define IPDEFTTL 64
#define ETH_ALEN 6
#define ETH_HLEN 14
#define ETH_P_IP 0x0800
#define ETH_P_IPV6 0x86dd
#define VLAN_HLEN 4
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
struct ipv6hdr { union { struct { u8 priority:4, version:4; u8 flow_lbl[3]; }; __be32 flow; }; __be16 payload_len; u8 nexthdr, hop_limit; __be32 saddr[4], daddr[4]; };
struct udphdr { __be16 source, dest, len, check; };
static u16 ip_fast_csum(const void *d, unsigned int ihl)
{ const u16 *w = d; u32 s = 0; for (unsigned int i = 0; i < ihl * 2; i++) s += w[i];
  s = (s & 0xffff) + (s >> 16); return ~(s + (s >> 16)); }
struct caam_esp_params { bool encap; const char *cipher; const u8 *key; unsigned int key_len; const char *auth;
  const u8 *auth_key; unsigned int auth_key_len, icv_len; __be32 spi; bool outer_v6; u8 inner_family;
  __be32 saddr, daddr; __be32 saddr6[4], daddr6[4]; bool copy_df;
  bool esn, natt; __be16 sport, dport; u64 last_seq; unsigned int replay_window; u32 out_fqid; u8 bpid; u16 buf_size, vlan_tag;
  bool transport, inner_any; };
#define CAAM_ESP_HEADROOM 128
"""

ESP_HARNESS = r"""
#define W(i) be32toh(d[i])
#define AUTH_DMA 0x812345670ull
static bool any_family;	/* the SEC writes the EtherType: only MACs and tag are copied */
static void common_ex(const u32 *d, int pdb_words, int key_words, bool hmac, int split_len, u32 op, bool eth, u16 vlan_tag, u16 patch_eth)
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
	if (eth && vlan_tag) {
		assert(W(at) == (0x18000000u | 3u << 25 | 0x38 << 16 | 12));
		if (any_family)
			at--;
		else
			assert(W(at + 1) == (0x18000000u | 3u << 25 | 0x3a << 16 | 2));
		assert(W(at + 2) == 0xa1001001);	/* wait for seq loads, RM 7.10 */
		assert(W(at + 3) == (CMD_LOAD | LDST_IMM | LDST_CLASS_DECO | (0x39 << 16) | (4 << 8) | 4));
		assert(W(at + 4) == (0x81000000u | vlan_tag));
		at += 5;
		if (patch_eth) {
			assert(W(at) == (CMD_LOAD | LDST_IMM | LDST_CLASS_DECO | (0x3a << 16) | 2));
			assert((W(at + 1) >> 16) == patch_eth);
			at += 2;
		}
		assert(W(at) == (0x78000000u | 1 << 24 | 4 << 20 | 2 << 16 | (any_family ? 16 : 18)));
		assert(W(at + 1) == (0x68000000u | 0x30 << 16 | (any_family ? 16 : 18)));
		at += 2;
	} else if (eth) {	/* RM tables 7-18, 7-30 and 7-47: 14 bytes to Math 0, on to the output FIFO, to the output */
		assert(W(at) == (0x18000000u | 3u << 25 | 0x38 << 16 | 14));
		assert(W(at + 1) == 0xa1001001);	/* wait for that load, RM 7.10 */
		at += 2;
		if (patch_eth) {
			assert(W(at) == (CMD_LOAD | LDST_IMM | LDST_CLASS_DECO | (0x39 << 16) | (4 << 8) | 2));
			assert((W(at + 1) >> 16) == patch_eth);
			at += 2;
		}
		assert(W(at) == (0x78000000 | 1 << 24 | 4 << 20 | 2 << 16 | 14));
		assert(W(at + 1) == (0x68000000 | 0x30 << 16 | 14));
		at += 2;
	}
	assert(W(at) == (CMD_OPERATION | 0x00110000 | op));
	/* Every job stores the whole PDB back, after the protocol. */
	assert(W(at + 2) == (CMD_STORE | LDST_CLASS_DECO | LDST_SRCDST_WORD_DESCBUF_SHARED | 1 << LDST_OFFSET_SHIFT | pdb_words));
	assert(at + 4 == n && n <= 50);			/* the queue interface adds up to 13 words of its own */
}
static void common(const u32 *d, int pdb_words, int key_words, bool hmac, int split_len, u32 op, bool eth, u16 vlan_tag)
{
	common_ex(d, pdb_words, key_words, hmac, split_len, op, eth, vlan_tag, 0);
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
/* W1-8 transport: the legacy protocol (PROTID 01h), a 9-word PDB, no Ethernet copy. */
static void common_trs(const u32 *d, int key_words, bool hmac, int split_len, u32 op)
{
	int at = 10, n = W(0) & 0x7f, skip = 2 + key_words + (hmac ? 3 : 0);

	assert((W(0) & 0x700) == HDR_SHARE_SERIAL && !(W(0) & HDR_SAVECTX));
	assert(((W(0) >> HDR_START_IDX_SHIFT) & 0x3f) == at);
	assert((W(at) & 0xff) == skip);
	if (hmac)
		assert(W(at + 1) == (u32)(CMD_KEY | CLASS_2 | KEY_DEST_MDHA_SPLIT | KEY_ENC | split_len));
	at += skip;
	assert(W(at) == (CMD_OPERATION | OP_PCLID_IPSEC | op));
	assert(W(at + 2) == (CMD_STORE | LDST_CLASS_DECO | LDST_SRCDST_WORD_DESCBUF_SHARED | 1 << LDST_OFFSET_SHIFT | 9));
	assert(at + 4 == n);
}
/*
 * Every tunnel descriptor the builder makes, hashed word by word: transport mode
 * must leave all of them bit for bit as they were before it existed.
 */
static u32 tunnel_golden(void)
{
	static const u32 s6[4] = { 0x01000120, 0, 0, 0x01000000 }, d6[4] = { 0x01000120, 0, 0, 0x02000000 };
	u8 key[36]; u32 d[64], h = 2166136261u; struct esp_suite s;
	struct caam_esp_params p = { .key = key, .auth_key = key, .auth_key_len = 16, .spi = htobe32(0x1000),
		.saddr = inet_addr("192.0.2.1"), .daddr = inet_addr("192.0.2.2"), .buf_size = 2048 };

	for (int i = 0; i < 36; i++) key[i] = i * 3 + 1;
	memcpy(p.saddr6, s6, sizeof(s6));
	memcpy(p.daddr6, d6, sizeof(d6));
	for (unsigned int n = 0; n < ARRAY_SIZE(suites); n++)
	for (int aes = 16; aes <= 32; aes += 8)
	for (int rw = 0; rw < 4; rw++)
	for (int cfg = 0; cfg < 256; cfg++) {
		p.cipher = suites[n].cipher; p.auth = suites[n].auth; p.icv_len = suites[n].icv; p.key_len = aes + suites[n].salt;
		p.encap = cfg & 1; p.outer_v6 = cfg & 2; p.inner_family = (cfg & 4) ? AF_INET6 : (cfg & 128) ? 0 : AF_INET;
		p.natt = cfg & 8; p.sport = p.natt ? htons(4500) : 0; p.dport = p.natt ? htons(14500) : 0;
		p.esn = cfg & 16; p.copy_df = cfg & 32; p.out_fqid = (cfg & 64) ? 0x123 : 0;
		p.vlan_tag = p.out_fqid && !p.encap ? 0x0123 : 0;
		p.last_seq = p.encap ? 41 : 0; p.replay_window = (unsigned int[]){ 0, 32, 64, 128 }[rw];
		if (esp_find_suite(&p, &s) || esp_check(&p))
			continue;
		if (s.auth) { s.auth_key = AUTH_DMA; s.auth_key_len = suites[n].split; }
		memset(d, 0xff, sizeof(d));
		if (p.encap)
			esp_build_encap(d, &p, &s, 0x1122334455660000ull);
		else
			esp_build_decap(d, &p, &s);
		for (int i = 0; i < (int)(W(0) & 0x7f); i++)
			h = (h ^ d[i]) * 16777619u;
	}
	return h;
}
int main(void)
{
	u8 key[36]; u32 d[64]; struct esp_suite s;
	assert(tunnel_golden() == 0x75845bc5);	/* hashed before transport mode was added */
	struct caam_esp_params good, p = { .key = key, .auth_key = key, .auth_key_len = 16, .spi = htobe32(0x1000),
		.saddr = inet_addr("192.0.2.1"), .daddr = inet_addr("192.0.2.2"), .buf_size = 2048 };

	for (int i = 0; i < 36; i++) key[i] = i;
	for (unsigned int n = 0; n < ARRAY_SIZE(suites); n++)
	for (int eth = 0; eth < 2; eth++)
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
		p.encap = true; p.last_seq = 0; p.replay_window = 0; p.copy_df = false; p.out_fqid = eth; p.vlan_tag = 0;
		assert(!esp_check(&p));
		esp_build_encap(d, &p, &s, 0x1122334455660000ull);
		common(d, 14, aes / 4, s.auth, suites[n].split, OP_TYPE_ENCAP_PROTOCOL | suites[n].proto, eth, 0);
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

		p.encap = false; p.last_seq = 0; p.out_fqid = eth; p.vlan_tag = eth ? 0x0123 : 0;
		for (int i = 0; i < 4; i++) {
			p.replay_window = (int[]){ 0, 32, 64, 128 }[i];
			assert(!esp_check(&p));
			esp_build_decap(d, &p, &s);
			common(d, 9, aes / 4, s.auth, suites[n].split, OP_TYPE_DECAP_PROTOCOL | suites[n].proto, eth, p.vlan_tag);
			assert(W(1) == (0x00140020 | (u32[]){ 0, 0x40, 0xc0, 0x80 }[i]));
			assert(W(2) == salt && W(3) == suites[n].opt);
			for (int w = 4; w <= 9; w++) assert(!W(w));
		}
	}
	p.out_fqid = 0; p.vlan_tag = 0;
	p.replay_window = 33; assert(esp_check(&p) == -EOPNOTSUPP);
	p.replay_window = 64; p.last_seq = 1; assert(esp_check(&p) == -EOPNOTSUPP);
	p.encap = true; p.last_seq = 0xfffffffd; assert(!esp_check(&p));
	p.last_seq = 0xfffffffe; assert(esp_check(&p) == -EOVERFLOW);
	p.last_seq = 0; p.out_fqid = 1; p.buf_size = 128; assert(esp_check(&p) == -EINVAL);
	p.out_fqid = 0; assert(!esp_check(&p));		/* packets from CPUs bring their own buffers */
	p.out_fqid = 1; p.buf_size = 2048; assert(!esp_check(&p));
	p.vlan_tag = 1; assert(esp_check(&p) == -EINVAL);	/* encap rejects vlan_tag */
	p.encap = false; p.replay_window = 0; p.vlan_tag = 0; assert(esp_check(&p) == -EINVAL);	/* decap+out_fqid needs tag */
	p.vlan_tag = 4095; assert(esp_check(&p) == -EINVAL);
	p.vlan_tag = 42; assert(!esp_check(&p));
	p.out_fqid = 0; assert(esp_check(&p) == -EINVAL);	/* tag without out_fqid rejected */
	p.vlan_tag = 0;

	/* W1-6b ESN: PDBOPTS_ESP_ESN, 64-bit seq_num_ext_hi/seq_num, 32-bit wrap & overflow bounds. */
	p.cipher = "rfc4106(gcm(aes))"; p.auth = NULL; p.key_len = 20; p.icv_len = 16;
	assert(!esp_find_suite(&p, &s));
	p.encap = true; p.copy_df = false; p.esn = true; p.last_seq = 0xffffffffULL;
	assert(!esp_check(&p));
	esp_build_encap(d, &p, &s, 0);
	assert(W(1) == (0x0004000c | PDBOPTS_ESP_ESN));
	assert(W(2) == 1 && W(3) == 0);
	p.last_seq = 0x123456789abcdef0ULL;
	esp_build_encap(d, &p, &s, 0);
	assert(W(2) == 0x12345678 && W(3) == 0x9abcdef1);
	p.encap = false; p.last_seq = 0; p.replay_window = 64;
	assert(!esp_check(&p));
	esp_build_decap(d, &p, &s);
	assert(W(1) == (0x001400e0 | PDBOPTS_ESP_ESN) && !W(4) && !W(5));
	p.last_seq = 0x123456789abcdef0ULL;
	esp_build_decap(d, &p, &s);
	assert(W(4) == 0x12345678 && W(5) == 0x9abcdef0);
	p.encap = true; p.replay_window = 0;
	p.esn = true; p.last_seq = U64_MAX - 2; assert(!esp_check(&p));
	p.last_seq = U64_MAX - 1; assert(esp_check(&p) == -EOVERFLOW);
	p.esn = false; p.last_seq = U32_MAX - 2; assert(!esp_check(&p));
	p.last_seq = U32_MAX - 1; assert(esp_check(&p) == -EOVERFLOW);
	p.last_seq = 0;

	/* W1-6c NAT-T: PDBOPTS_NAT|PDBOPTS_NAT_UDP_CHECKSM (0x03), 28B outer hdr + udphdr, decap +8, zero-port refusal. */
	for (int eth = 0; eth < 2; eth++) {
		memset(d, 0xff, sizeof(d));
		p.encap = true; p.copy_df = false; p.esn = false; p.last_seq = 0;
		p.natt = true; p.sport = htons(4500); p.dport = htons(14500);
		p.out_fqid = eth; p.vlan_tag = 0;
		assert(!esp_check(&p));
		esp_build_encap(d, &p, &s, 0x1122334455660000ull);
		common(d, 16, 4, false, 0, OP_TYPE_ENCAP_PROTOCOL | 0x1400, eth, 0);
		assert(W(1) == 0x0004000f && W(9) == 28);
		assert(W(10) == 0x4500001c && !W(11) && W(12) >> 16 == 0x4011);
		assert(W(13) == 0xc0000201 && W(14) == 0xc0000202 && !ip_fast_csum(d + 10, 5));
		assert(W(15) == ((4500u << 16) | 14500u) && W(16) == 0);
		p.encap = false; p.replay_window = 64; p.vlan_tag = eth ? 0x0123 : 0;
		assert(!esp_check(&p));
		esp_build_decap(d, &p, &s);
		common(d, 9, 4, false, 0, OP_TYPE_DECAP_PROTOCOL | 0x1400, eth, p.vlan_tag);
		assert(W(1) == 0x001c00e0);
	}
	p.out_fqid = 0; p.vlan_tag = 0; p.replay_window = 0;
	p.encap = true;
	p.sport = 0; p.dport = htons(4500); assert(esp_check(&p) == -EINVAL);
	p.sport = htons(4500); p.dport = 0; assert(esp_check(&p) == -EINVAL);
	p.encap = false;
	p.sport = 0; p.dport = htons(4500); assert(esp_check(&p) == -EINVAL);
	p.sport = htons(4500); p.dport = 0; assert(esp_check(&p) == -EINVAL);
	p.natt = false; p.sport = 0; p.dport = 0; p.encap = true;

	/* W1-6d: 4in6, 6in4, 6in6 (outer_v6, inner_family, no DFBIT/PDBOPTS_ESP_IPV6 on outer_v6, Math2 cross-family patch). */
	{
		static const u32 s6[4] = { 0x01000120, 0, 0, 0x01000000 }; /* 2001:db8-like BE u32s */
		static const u32 d6[4] = { 0x01000120, 0, 0, 0x02000000 };
		static const struct { bool ov6; u8 ifam; bool natt; u16 encap_patch; u16 decap_patch; } v6c[] = {
			{ true,  AF_INET,  false, ETH_P_IPV6, ETH_P_IP   }, /* 4in6 */
			{ true,  AF_INET,  true,  ETH_P_IPV6, ETH_P_IP   }, /* 4in6 + NAT-T */
			{ false, AF_INET6, false, ETH_P_IP,   ETH_P_IPV6 }, /* 6in4 */
			{ true,  AF_INET6, false, 0,          0          }, /* 6in6 */
			{ true,  AF_INET6, true,  0,          0          }, /* 6in6 + NAT-T */
		};

		memcpy(p.saddr6, s6, sizeof(s6));
		memcpy(p.daddr6, d6, sizeof(d6));
		for (unsigned int c = 0; c < ARRAY_SIZE(v6c); c++)
		for (int eth = 0; eth < 2; eth++) {
			u32 hdr_len = (v6c[c].ov6 ? 40u : 20u) + (v6c[c].natt ? 8u : 0u);
			u32 nh = (v6c[c].ifam == AF_INET6) ? 41u : 4u;
			u32 want_opt = (nh << 16) | 0x0c | (v6c[c].natt ? 0x03 : 0);

			memset(d, 0xff, sizeof(d));
			p.encap = true; p.copy_df = true; p.esn = false; p.last_seq = 0;
			p.outer_v6 = v6c[c].ov6; p.inner_family = v6c[c].ifam;
			p.natt = v6c[c].natt;
			p.sport = v6c[c].natt ? htons(4500) : 0;
			p.dport = v6c[c].natt ? htons(14500) : 0;
			p.out_fqid = eth; p.vlan_tag = 0;
			assert(!esp_check(&p));
			esp_build_encap(d, &p, &s, 0x1122334455660000ull);
			common_ex(d, 9 + hdr_len / 4, 4, false, 0, OP_TYPE_ENCAP_PROTOCOL | 0x1400, eth, 0,
				  eth ? v6c[c].encap_patch : 0);
			if (!v6c[c].ov6)
				want_opt |= PDBHMO_ESP_DFBIT;
			assert(W(1) == want_opt && W(9) == hdr_len);
			if (v6c[c].ov6) {
				assert(!(W(1) & PDBHMO_ESP_DFBIT));
				if (!v6c[c].natt)
					assert(!(W(1) & 0x02)); /* never set PDBOPTS_ESP_IPV6 */
				assert(W(10) == 0x60000000U);
				assert(W(11) == (((v6c[c].natt ? 17u : 50u) << 8) | 64u));
				assert(memcmp(d + 12, s6, 16) == 0 && memcmp(d + 16, d6, 16) == 0);
				if (v6c[c].natt)
					assert(W(20) == ((4500u << 16) | 14500u) && W(21) == 0);
			}

			memset(d, 0xff, sizeof(d));
			p.encap = false; p.replay_window = 64; p.vlan_tag = eth ? 0x0123 : 0;
			assert(!esp_check(&p));
			esp_build_decap(d, &p, &s);
			common_ex(d, 9, 4, false, 0, OP_TYPE_DECAP_PROTOCOL | 0x1400, eth, p.vlan_tag,
				  eth ? v6c[c].decap_patch : 0);
			assert(W(1) == ((hdr_len << 16) | 0x000000e0u));
		}
		p.inner_family = 99; p.out_fqid = 0; p.vlan_tag = 0; p.natt = false; p.sport = 0; p.dport = 0;
		assert(esp_check(&p) == -EINVAL);
		p.outer_v6 = false; p.inner_family = 0; p.encap = true; p.copy_df = false;
	}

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

	/* W1-6e: 3DES-CBC + SHA512 and AES-CTR + SHA512 split keys fit ESP_SPLIT_KEY_MAX (128B) & <= 50w. */
	_Static_assert(ESP_SPLIT_KEY_MAX == 128, "ESP_SPLIT_KEY_MAX");
	for (int is_ctr = 0; is_ctr < 2; is_ctr++) {
		p = good;
		p.cipher = is_ctr ? "rfc3686(ctr(aes))" : "cbc(des3_ede)";
		p.auth = "hmac(sha512)";
		p.key_len = is_ctr ? 36 : 24;
		p.icv_len = 32;
		p.auth_key_len = 64;
		assert(!esp_find_suite(&p, &s));
		assert(split_key_pad_len(s.auth->algsel) <= ESP_SPLIT_KEY_MAX);
		s.auth_key = AUTH_DMA; s.auth_key_len = 128;
		p.encap = true; p.outer_v6 = true; p.natt = true; p.sport = htons(4500); p.dport = htons(14500); p.out_fqid = 1; p.vlan_tag = 0;
		assert(!esp_check(&p));
		esp_build_encap(d, &p, &s, 0);
		common_ex(d, 21, (is_ctr ? 32 : 24) / 4, true, 128,
			  OP_TYPE_ENCAP_PROTOCOL | (is_ctr ? 0x0d0e : 0x030e), true, 0, 0);
		p.encap = false; p.replay_window = 32; p.vlan_tag = 42;
		assert(!esp_check(&p));
		esp_build_decap(d, &p, &s);
		common_ex(d, 9, (is_ctr ? 32 : 24) / 4, true, 128,
			  OP_TYPE_DECAP_PROTOCOL | (is_ctr ? 0x0d0e : 0x030e), true, 42, 0);
	}

	/* One SA for both inner versions: ETU, AOIPHO 2 and a header length that counts those 2 bytes (RM 9.1.8.2). */
	any_family = true;
	for (unsigned int n = 0; n < ARRAY_SIZE(suites); n++)
	for (int cfg = 0; cfg < 8; cfg++) {
		const bool v6 = cfg & 1, natt = (cfg & 2) && !v6, esn = cfg & 4;

		p = good; p.cipher = suites[n].cipher; p.auth = suites[n].auth; p.icv_len = suites[n].icv;
		p.key_len = 24 + suites[n].salt;
		assert(!esp_find_suite(&p, &s));
		if (s.auth) { s.auth_key = AUTH_DMA; s.auth_key_len = suites[n].split; }
		p.outer_v6 = v6; p.inner_family = v6 ? AF_INET6 : AF_INET; p.esn = esn; p.encap = false;
		p.natt = natt; p.sport = p.dport = natt ? htons(4500) : 0;
		p.last_seq = 0; p.replay_window = 64; p.out_fqid = 1; p.vlan_tag = 0x0123; p.inner_any = true;
		assert(!esp_check(&p));
		memset(d, 0xff, sizeof(d));
		esp_build_decap(d, &p, &s);
		common(d, 9, 6, s.auth, suites[n].split, OP_TYPE_DECAP_PROTOCOL | suites[n].proto, true, 0x0123);
		assert(W(1) == (((v6 ? 40u : 20u) + (natt ? 8 : 0) + 2) << 16 | 2 << 8 | 0xc0 | 0x20 | (esn ? 0x10 : 0) | 1));
	}
	any_family = false;
	p.encap = true; p.vlan_tag = 0; p.replay_window = 0; assert(esp_check(&p) == -EINVAL);
	p.encap = false; p.out_fqid = 0; assert(esp_check(&p) == -EINVAL);
	p.inner_any = false; assert(!esp_check(&p));

	/* W1-8 transport: legacy PDBs (RM tables 9-3 to 9-10), header from the frame, in-place decap. */
	p = good; p.natt = false; p.sport = p.dport = 0; p.out_fqid = 0; p.vlan_tag = 0; p.transport = true;
	for (unsigned int n = 0; n < ARRAY_SIZE(suites); n++)
	for (int v6 = 0; v6 < 2; v6++)
	for (int esn = 0; esn < 2; esn++) {
		const bool ctr = suites[n].salt;
		const u32 l3 = v6 ? 40 : 20;
		u32 salt = 0;

		p.cipher = suites[n].cipher; p.auth = suites[n].auth; p.icv_len = suites[n].icv;
		p.key_len = 24 + suites[n].salt;
		assert(!esp_find_suite(&p, &s));
		if (s.auth) { s.auth_key = AUTH_DMA; s.auth_key_len = suites[n].split; }
		for (int i = 0; i < suites[n].salt; i++) salt = salt << 8 | (24 + i);
		p.outer_v6 = v6; p.inner_family = v6 ? AF_INET6 : AF_INET; p.esn = esn;

		memset(d, 0xff, sizeof(d));
		p.encap = true; p.copy_df = true; p.last_seq = 41; p.replay_window = 0;
		assert(!esp_check(&p));
		esp_build_encap(d, &p, &s, 0x1122334455660000ull);
		common_trs(d, 6, s.auth, suites[n].split, OP_TYPE_ENCAP_PROTOCOL | suites[n].proto);
		/* NH 50, NH offset 1, IncIPHdr, Cksm (v4) or IPvsn (v6); never DFC in transport */
		assert(W(1) == ((50u << 16) | (1u << 8) | 0x04 | (v6 ? 0x02 : 0x80) |
				(ctr ? 0 : 0x20) | (esn ? 0x10 : 0)));
		assert(!W(2) && W(3) == 42 && W(4) == salt && W(5) == suites[n].opt);
		assert(W(6) == (ctr ? 0x11223344 : 0) && W(7) == (ctr ? 0x55660000 : 0));
		assert(W(8) == 0x1000 && W(9) == l3);

		memset(d, 0xff, sizeof(d));
		p.encap = false; p.copy_df = false; p.last_seq = 0;
		for (int i = 0; i < 3; i++) {
			p.replay_window = (int[]){ 0, 32, 64 }[i];
			assert(!esp_check(&p));
			esp_build_decap(d, &p, &s);
			common_trs(d, 6, s.auth, suites[n].split, OP_TYPE_DECAP_PROTOCOL | suites[n].proto);
			/* header length, NH offset 1, OUT_FMT, AOFL, CKSM (v4) or IPVSN (v6); no TECN */
			assert(W(1) == ((l3 << 16) | (1u << 8) | (u32[]){ 0, 0x40, 0xc0 }[i] |
					0x08 | 0x04 | (v6 ? 0x02 : 0x20) | (esn ? 0x10 : 0)));
			assert(W(2) == salt && W(3) == suites[n].opt);
			for (int w = 4; w <= 9; w++) assert(!W(w));
		}
		p.replay_window = 128; assert(esp_check(&p) == -EOPNOTSUPP);	/* T4, pending K3 */
		p.replay_window = 64;
		p.natt = true; p.sport = p.dport = htons(4500); assert(esp_check(&p) == -EOPNOTSUPP);
		p.natt = false; p.sport = p.dport = 0;
		p.out_fqid = 1; p.vlan_tag = 42; assert(esp_check(&p) == -EOPNOTSUPP);
		p.out_fqid = 0; p.vlan_tag = 0;
		p.inner_family = v6 ? AF_INET : AF_INET6; assert(esp_check(&p) == -EINVAL);
		p.inner_family = 0; assert(esp_check(&p) == -EINVAL);
		p.encap = true; p.inner_family = v6 ? AF_INET : AF_INET6; assert(esp_check(&p) == -EINVAL);
	}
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
    defines = re.search(r"^#define ESP_PCLID_TUNNEL.*?(?=^struct esp_hwdesc)", source, re.MULTILINE | re.DOTALL).group()
    builder = re.search(r"/\* esp_build_begin.*?/\* esp_build_end \*/", source, re.DOTALL).group()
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
    ("p->transport ? ESP_PCLID_TRANSPORT : ESP_PCLID_TUNNEL", "ESP_PCLID_TUNNEL"),
    ("PDBOPTS_ESP_OUTFMT | PDBOPTS_ESP_AOFL |", "PDBOPTS_ESP_OUTFMT |"),
    ("!p->outer_v6 && !p->transport)", "!p->outer_v6)"),
    ("if (!p->encap && p->replay_window == 128)", "if (0)"),
    ("(p->transport ? 0 : outer_len)", "outer_len"),
    ("(outer_len + ESP_ETU_AOIPHO)", "outer_len"),
    ("ESP_PDBOPTS_TECN | ESP_PDBOPTS_ETU", "ESP_PDBOPTS_TECN"),
    ("(p->inner_any ? 0 : 2)", "2"),
    ("if (p->inner_any && (p->encap || p->transport || !p->vlan_tag))", "if (false)"),
])
def test_the_descriptor_test_notices_known_mistakes(tmp_path, old, new):
    source = ESP.read_text()
    assert source.count(old) == 1
    with pytest.raises(AssertionError, match=r"main: Assertion|common(?:_ex|_trs)?: Assertion"):
        build_and_run(tmp_path, esp_harness(tmp_path, source.replace(old, new)))


JOB_SHIM = r"""
#include <stdlib.h>
typedef unsigned int gfp_t;
#define EXPORT_SYMBOL_GPL(x)
#define GFP_ATOMIC 0
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define DMA_BIDIRECTIONAL 0
#define DMA_TO_DEVICE 1
#define CHECKSUM_NONE 0
#define SKB_DATA_ALIGN(x) ALIGN(x, 64)
#define JRSTA_SSRC_MASK 0xf0000000
#define JRSTA_SSRC_CCB_ERROR 0x20000000
#define JRSTA_CCBERR_ERRID_MASK 0xff
#define JRSTA_CCBERR_ERRID_ICVCHK 0x0a
struct ip_esp_hdr { u32 spi, seq_no; };
struct xfrm_offload { u32 orig_mac_len; };
struct sk_buff { u8 *head, *data, *end, *net, *mac, *trans; unsigned int len; int ip_summed; struct xfrm_offload *xo; };
static struct xfrm_offload *xfrm_offload(struct sk_buff *s) { return s->xo; }
static bool skb_mac_header_was_set(const struct sk_buff *s) { return s->mac != NULL; }
static int skb_mac_header_len(const struct sk_buff *s) { return s->net - s->mac; }
static int skb_network_offset(const struct sk_buff *s) { return s->net - s->data; }
static u8 *skb_network_header(const struct sk_buff *s) { return s->net; }
static u8 *skb_mac_header(const struct sk_buff *s) { return s->mac; }
static struct iphdr *ip_hdr(const struct sk_buff *s) { return (void *)s->net; }
static struct ipv6hdr *ipv6_hdr(const struct sk_buff *s) { return (void *)s->net; }
static int skb_headroom(const struct sk_buff *s) { return s->data - s->head; }
static int skb_tailroom(const struct sk_buff *s) { return s->end - s->data - s->len; }
static void __skb_put(struct sk_buff *s, unsigned int n) { s->len += n; assert(s->data + s->len <= s->end); }
static void __skb_push(struct sk_buff *s, unsigned int n) { s->data -= n; s->len += n; assert(s->data >= s->head); }
static void __skb_pull(struct sk_buff *s, unsigned int n) { assert(n <= s->len); s->data += n; s->len -= n; }
static void __skb_trim(struct sk_buff *s, unsigned int n) { assert(n <= s->len); s->len = n; }
static void skb_reset_transport_header(struct sk_buff *s) { s->trans = s->data; }
static void skb_set_transport_header(struct sk_buff *s, int off) { s->trans = s->data + off; }
static int skb_linearize_cow(struct sk_buff *s) { (void)s; return 0; }
static int expanded;
static int pskb_expand_head(struct sk_buff *s, int h, int t, gfp_t g) { (void)t; (void)g; expanded++; assert(h >= 14); s->head -= h; return 0; }
static void *skb_to_full_sk(struct sk_buff *s) { (void)s; return NULL; }
static void local_bh_disable(void) {} static void local_bh_enable(void) {}
struct qm_sg_entry { u64 a; u32 len; bool last, ext; };
static void dma_to_qm_sg_one(struct qm_sg_entry *e, u64 a, u32 l, u16 o) { *e = (struct qm_sg_entry){ a + o, l, false }; }
static void dma_to_qm_sg_one_last(struct qm_sg_entry *e, u64 a, u32 l, u16 o) { *e = (struct qm_sg_entry){ a + o, l, true }; }
static void dma_to_qm_sg_one_last_ext(struct qm_sg_entry *e, u64 a, u32 l, u16 o) { *e = (struct qm_sg_entry){ a + o, l, true, true }; }
struct device; struct caam_drv_req; struct caam_drv_ctx { struct device *qidev; };
struct caam_drv_req { struct qm_sg_entry fd_sgt[2]; struct caam_drv_ctx *drv_ctx; void (*cbk)(struct caam_drv_req *, u32); };
struct caam_esp_sa { bool eth, outer_v6, transport; u8 inner_family; bool natt; u16 vlan_tag; u8 iv_len, block_len, icv_len; struct caam_drv_ctx qi; };
static int jobs, mapped, fail_enqueue;
static void *qi_cache_alloc(gfp_t g) { (void)g; jobs++; return malloc(768); }
static void qi_cache_free(void *p) { jobs--; free(p); }
static u64 dma_map_single(struct device *d, void *p, size_t n, int dir) { (void)d; (void)dir; mapped += n; return (uintptr_t)p; }
static void dma_unmap_single(struct device *d, u64 a, size_t n, int dir) { (void)d; (void)a; (void)dir; mapped -= n; }
static bool dma_mapping_error(struct device *d, u64 a) { (void)d; return !a; }
static struct sk_buff *out_skb, *in_skb; static int result;
static void xfrm_output_resume(void *sk, struct sk_buff *s, int err) { (void)sk; out_skb = s; result = err; }
static void xfrm_input_resume(struct sk_buff *s, int nh) { in_skb = s; result = nh; }
static int caam_qi_enqueue_cmd(struct device *d, struct caam_drv_req *req, u32 cmd);
"""

JOB_HARNESS = r"""
static u32 sec_status; static struct caam_esp_sa sa; static bool encrypting, in_v6;
/* A SEC that xors, byte by byte in stream order, as the real one works in place. */
static int caam_qi_enqueue_cmd(struct device *d, struct caam_drv_req *req, u32 cmd)
{
	u8 *out = (u8 *)(uintptr_t)req->fd_sgt[0].a, *in = (u8 *)(uintptr_t)req->fd_sgt[1].a;
	unsigned int out_len = req->fd_sgt[0].len, in_len = req->fd_sgt[1].len, n = 0, pad, i;

	(void)d;
	assert(!req->fd_sgt[0].last && req->fd_sgt[1].last);
	if (fail_enqueue)
		return -EAGAIN;
	if (sa.transport) {	/* legacy protocol: the IP header stays, its NH byte and length change */
		const unsigned int ihl = sa.outer_v6 ? 40 : 20, hlen = 8 + sa.iv_len;
		u8 *nhb = out + (sa.outer_v6 ? 6 : 9), proto;

		assert(!cmd);
		if (encrypting) {	/* RM 9.1.4: header and payload gathered, ESP inserted between them */
			struct qm_sg_entry *sg = (void *)(uintptr_t)req->fd_sgt[1].a;
			u8 *p = (u8 *)(uintptr_t)sg[1].a;
			unsigned int len = sg[1].len;

			pad = -(len + 2) & (sa.block_len - 1);
			assert(req->fd_sgt[1].ext && !sg[0].last && !sg[0].ext && sg[1].last && !sg[1].ext);
			assert((u8 *)(uintptr_t)sg[0].a == out && sg[0].len == ihl && in_len == ihl + len);
			assert(p == out + ihl + hlen && out_len == ihl + hlen + len + pad + 2 + sa.icv_len);
			proto = *nhb;
			*nhb = 50;
			memset(out + ihl, 0xee, hlen);
			for (n = ihl + hlen, i = 0; i < len; i++, n++)
				out[n] = p[i] ^ 0x5a;
			for (i = 1; i <= pad; i++)
				out[n++] = i ^ 0x5a;
			out[n++] = pad ^ 0x5a;
			out[n++] = proto ^ 0x5a;
			memset(out + n, 0xcc, sa.icv_len);
			n += sa.icv_len;
		} else {	/* RM 9.1.6.1, OUT_FMT and AOFL: header, then the payload, in place */
			u8 *ct = in + ihl + hlen;
			unsigned int ct_len = in_len - ihl - hlen - sa.icv_len, plain;

			assert(!req->fd_sgt[1].ext && out == in && ct_len >= 2);
			if (sa.outer_v6)
				assert((in[0] >> 4) == 6 && in_len == 40u + ntohs(((const struct ipv6hdr *)in)->payload_len));
			else
				assert(in[0] == 0x45 && in_len == ntohs(((struct iphdr *)in)->tot_len));
			plain = ct_len - 2 - (ct[ct_len - 2] ^ 0x5a);
			proto = ct[ct_len - 1] ^ 0x5a;
			assert(out_len >= ihl + ct_len - 2);
			for (i = 0; i < plain; i++)
				out[ihl + i] = ct[i] ^ 0x5a;
			*nhb = proto;
			n = ihl + plain;
		}
		if (sa.outer_v6) {
			((struct ipv6hdr *)out)->payload_len = htobe16(n - 40);
		} else {
			((struct iphdr *)out)->tot_len = htobe16(n);
			((struct iphdr *)out)->check = 0;
			((struct iphdr *)out)->check = ip_fast_csum(out, 5);
		}
		req->cbk(req, sec_status);
		return 0;
	}
	const unsigned int hdr_len = (sa.outer_v6 ? 40u : 20u) + (sa.natt ? 8u : 0u);
	if (sa.eth && sa.vlan_tag) {	/* decap with 18B L2+VLAN shim written BEFORE outer IP+ESP read */
		u8 l2[14];
		assert(!encrypting && out + 4 == in);
		memcpy(l2, in, 14);
		memcpy(out, l2, 12);
		out[12] = 0x81; out[13] = 0x00; out[14] = sa.vlan_tag >> 8; out[15] = sa.vlan_tag & 0xff;
		out[16] = l2[12]; out[17] = l2[13];
		out += 18; in += 14; out_len -= 18; in_len -= 14;
	} else if (sa.eth) {	/* copied before the rest of the output is written */
		assert(encrypting && out + hdr_len + 8 + sa.iv_len == in);
		memmove(out, in, 14);
		out += 14; in += 14; out_len -= 14; in_len -= 14;
	}
	if (encrypting) {
		u8 pdb_inner = (sa.inner_family == AF_INET6) ? 41 : 4;
		u8 pkt_inner = in_v6 ? 41 : 4;
		u32 want_cmd = (pkt_inner != pdb_inner) ? (0x80000000u | pkt_inner) : 0;

		pad = -(in_len + 2) & (sa.block_len - 1);
		assert(out_len == hdr_len + 8u + sa.iv_len + in_len + pad + 2 + sa.icv_len);
		memset(out, 0xee, hdr_len + 8 + sa.iv_len);		/* its own idea of the outer header */
		if (sa.outer_v6)
			((struct ipv6hdr *)out)->payload_len = htobe16(out_len - 40);
		else
			*(u16 *)(out + 2) = htobe16(out_len);
		for (n = hdr_len + 8 + sa.iv_len, i = 0; i < in_len; i++)
			out[n++] = in[i] ^ 0x5a;
		for (i = 1; i <= pad; i++)
			out[n++] = i ^ 0x5a;
		out[n++] = pad ^ 0x5a;
		/* RM table 9-26: override, outer_hdr bytes of outer header, next header */
		assert(cmd == want_cmd);
		out[n++] = (cmd ? cmd & 0xff : pdb_inner) ^ 0x5a;
		memset(out + n, 0xcc, sa.icv_len);
	} else {
		if (sa.outer_v6)
			assert((in[0] >> 4) == 6 && in_len == 40u + ntohs(((const struct ipv6hdr *)in)->payload_len));
		else
			assert(in[0] == 0x45 && in_len == ntohs(((struct iphdr *)in)->tot_len));
		if (sa.eth && sa.vlan_tag)
			assert(out == in && out + out_len <= in + in_len);
		else
			assert(out == in + hdr_len + 8 + sa.iv_len && out + out_len <= in + in_len);
		in += hdr_len + 8 + sa.iv_len;
		in_len -= hdr_len + 8 + sa.iv_len + sa.icv_len;
		assert(out_len >= in_len - 2);
		in_len -= 2 + (in[in_len - 2] ^ 0x5a);
		for (i = 0; i < in_len; i++)
			out[i] = in[i] ^ 0x5a;
	}
	req->cbk(req, sec_status);
	return 0;
}
int main(void)
{
	static const u8 kinds[][3] = { { 8, 4, 16 }, { 8, 4, 8 }, { 16, 16, 12 }, { 16, 16, 32 }, { 8, 8, 12 } };
	static u8 room[2048], orig[1500];

	for (unsigned int ov6 = 0; ov6 < 2; ov6++)
	for (unsigned int ifam_v6 = 0; ifam_v6 < 2; ifam_v6++)
	for (unsigned int natt = 0; natt < 2; natt++)
	for (unsigned int eth = 0; eth < 2; eth++)
	for (unsigned int v6 = 0; v6 < 2; v6++)
	for (unsigned int k = 0; k < ARRAY_SIZE(kinds); k++)
	for (unsigned int len = v6 ? 40 : 20; len <= 1400; len += (ov6 || ifam_v6 ? 199 : 1)) {
		unsigned int l3_len = ov6 ? 40 : 20;
		unsigned int hdr_len = l3_len + (natt ? 8 : 0);
		unsigned int hlen = hdr_len + 8 + kinds[k][0], tail;
		struct sk_buff s = { .head = room + 64 };
		struct iphdr *ip = (void *)orig, outer = { .version = 4, .ihl = 5, .tos = 0x2e, .ttl = 33, .id = 77 };
		struct ipv6hdr outer6 = { .flow = htonl(0x60000000u), .hop_limit = 64 };

		sa.outer_v6 = ov6; sa.inner_family = ifam_v6 ? AF_INET6 : AF_INET;
		sa.natt = natt; sa.iv_len = kinds[k][0]; sa.block_len = kinds[k][1]; sa.icv_len = kinds[k][2];
		for (unsigned int i = 0; i < len; i++) orig[i] = i * 7 + len;
		ip->version = 4; ip->ihl = 5; ip->tot_len = htons(len);
		in_v6 = v6;
		if (v6) { ip->version = 6; ((struct ipv6hdr *)orig)->payload_len = htons(len - 40); }
		tail = (-(len + 2) & (sa.block_len - 1)) + 2 + sa.icv_len;
		memset(room, 0xa5, sizeof(room));
		/* exactly the room XFRM reserves: a byte more overwrites a guard byte */
		s.net = s.head; s.data = s.net + hlen; s.mac = s.net + (ov6 ? 6 : 9); s.len = len; s.end = s.data + len + tail;
		if (ov6)
			memcpy(s.net, &outer6, 40);
		else
			memcpy(s.net, &outer, 20);
		memcpy(s.data, orig, len);
		encrypting = true; sec_status = 0; sa.eth = eth; sa.vlan_tag = 0; expanded = 0;
		assert(caam_esp_output(&sa, &s) == -EINPROGRESS && out_skb == &s && !result);
		if (ov6) {
			outer6.nexthdr = natt ? IPPROTO_UDP : IPPROTO_ESP;
			outer6.payload_len = htons(hlen + len + tail - 40);
			assert(s.data == s.net && s.len == hlen + len + tail && !memcmp(s.net, &outer6, 40));
		} else {
			outer.protocol = natt ? IPPROTO_UDP : IPPROTO_ESP;
			assert(s.data == s.net && s.len == hlen + len + tail && !memcmp(s.net, &outer, 20));	/* XFRM's header is back */
		}
		assert(expanded == eth);				/* XFRM's room does not include those 14 bytes */
		for (int i = 0; i < 64; i++) assert((room[i] == 0xa5 || (eth && i >= 50)) && s.end[i] == 0xa5);
		memset(room, 0xa5, 64);

		if (ov6)
			outer6 = *ipv6_hdr(&s);
		else {
			ip_hdr(&s)->tot_len = htons(s.len);			/* ip_local_out(), ip_rcv() */
			outer = *ip_hdr(&s);
		}
		if (eth) {
			static const u8 mac[14] = { 0xde, 0xad, 0xbe, 0xef, 0x00, 0x01,
						    0x02, 0x53, 0x00, 0x12, 0x34, 0x56, 0x08, 0x00 };
			s.head = room + 64; expanded = 0;
			memcpy(s.net - 14, mac, 14);
			__skb_pull(&s, hdr_len);
			encrypting = false; sa.eth = true; sa.vlan_tag = 42;
			assert(caam_esp_input(&sa, &s) == -EINPROGRESS && in_skb == &s && result == (v6 ? 41 : 4));
			assert(expanded == 1 && s.data == s.net && s.len == len && s.trans == s.data);
			assert(!memcmp(s.data, orig, len) && !memcmp(s.net - 14, mac, 14));
			for (int i = 0; i < 46; i++) assert(room[i] == 0xa5);
			assert(s.end[0] == 0xa5);
			sa.eth = false; sa.vlan_tag = 0;
		} else {
			sa.eth = false; sa.vlan_tag = 0;
			__skb_pull(&s, hdr_len);
			encrypting = false;
			assert(caam_esp_input(&sa, &s) == -EINPROGRESS && in_skb == &s && result == (v6 ? 41 : 4));
			assert(s.len == len && s.trans == s.data && !memcmp(s.data, orig, len));
			if (ov6)
				assert(!memcmp(s.net, &outer6, 40));
			else
				assert(!memcmp(s.net, &outer, 20));
			for (int i = 0; i < 64; i++) assert(room[i] == 0xa5 && s.end[i] == 0xa5);
		}
		assert(!jobs && !mapped);
	}
	{
		struct sk_buff s = { .head = room, .end = room + 2048, .net = room + 100, .data = room + 136, .mac = room + 109, .len = 100 }, t;
		struct iphdr *ip = (void *)s.data;

		sa.outer_v6 = false; sa.inner_family = AF_INET; sa.natt = false; sa.iv_len = 8; sa.block_len = 4; sa.icv_len = 16; encrypting = true; in_v6 = false;
		memset(room, 0, sizeof(room));
		ip->version = 4; ip->ihl = 5; ip->tot_len = htons(100);
		t = s; t.len = 0; assert(caam_esp_output(&sa, &t) == -EINVAL);
		t = s; sec_status = 0x50000008; assert(caam_esp_output(&sa, &t) == -EINPROGRESS && result == -EIO);
		memset(room, 0, sizeof(room)); sec_status = 0;
		ip->version = 5; ip->ihl = 5; ip->tot_len = htons(100); t = s; assert(caam_esp_output(&sa, &t) == -EINVAL);
		ip->version = 6; ((struct ipv6hdr *)ip)->payload_len = htons(61); t = s; assert(caam_esp_output(&sa, &t) == -EINVAL);
		memset(ip, 0, 40); ip->version = 4; ip->ihl = 5; ip->tot_len = htons(99); t = s; assert(caam_esp_output(&sa, &t) == -EINVAL);
		ip->tot_len = htons(100); t = s; t.net++; assert(caam_esp_output(&sa, &t) == -EINVAL);
		sa.natt = true; t = s; assert(caam_esp_output(&sa, &t) == -EINVAL); sa.natt = false;	/* -36 without UDP room */
		sa.outer_v6 = true; t = s; assert(caam_esp_output(&sa, &t) == -EINVAL); sa.outer_v6 = false;	/* outer_v6 needs -56 */
		fail_enqueue = 1; t = s; assert(caam_esp_output(&sa, &t) == -EAGAIN); fail_enqueue = 0;
		t = s; t.net = t.data - 24; assert(caam_esp_input(&sa, &t) == -EINVAL);		/* IP options */
		t = s; t.net = t.data - 20; t.len = 53; assert(caam_esp_input(&sa, &t) == -EINVAL);	/* too short */
		sa.natt = true; t = s; t.net = t.data - 20; assert(caam_esp_input(&sa, &t) == -EINVAL);	/* missing 8B UDP */
		sa.natt = false;
		sa.outer_v6 = true; t = s; t.net = t.data - 20; assert(caam_esp_input(&sa, &t) == -EINVAL);	/* missing 40B v6 */
		sa.outer_v6 = false;
		assert(!jobs && !mapped);
	}
	{	/* what the SEC hands back for a forged, replayed or non-IPv4 packet */
		struct esp_job *job; struct sk_buff s = { .head = room, .data = room + 100, .net = room + 80, .end = room + 2048, .len = 200 };
		static const struct { u32 status; int want; } bad[] = { { 0x2000000a, -EBADMSG }, { 0x40000084, -EINVAL }, { 0x40000083, -EINVAL }, { 0, -EINVAL } };

		memset(room, 0, sizeof(room));
		for (unsigned int i = 0; i < ARRAY_SIZE(bad); i++) {
			job = qi_cache_alloc(0); memset(job, 0, sizeof(*job)); job->skb = &s; job->req.drv_ctx = &sa.qi; job->out_len = 160; job->iv_len = 8;
			esp_input_job_done(&job->req, bad[i].status);
			assert(result == bad[i].want && in_skb == &s);
		}
		/* an authenticated packet whose IP header claims more than was decrypted */
		s.data = room + 100; s.len = 200;
		((struct iphdr *)(s.data + 16))->version = 4; ((struct iphdr *)(s.data + 16))->ihl = 5;
		((struct iphdr *)(s.data + 16))->tot_len = htons(161);
		job = qi_cache_alloc(0); memset(job, 0, sizeof(*job)); job->skb = &s; job->req.drv_ctx = &sa.qi; job->out_len = 160; job->iv_len = 8;
		esp_input_job_done(&job->req, 0);
		assert(result == -EINVAL);
		s.data = room + 100; s.len = 200;
		((struct iphdr *)(s.data + 16))->version = 6;
		((struct ipv6hdr *)(s.data + 16))->payload_len = htons(121);
		job = qi_cache_alloc(0); memset(job, 0, sizeof(*job)); job->skb = &s; job->req.drv_ctx = &sa.qi; job->out_len = 160; job->iv_len = 8;
		esp_input_job_done(&job->req, 0);
		assert(result == -EINVAL);
		/* bad ICV on a vlan_tag SA restores all 18B L2/VLAN bytes and outer IP header */
		{
			static const u8 mac18[18] = { 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 0x81, 0, 0, 100, 8, 0 };
			struct iphdr saved_outer = { .version = 4, .ihl = 5, .tot_len = htons(220), .protocol = 50, .saddr = htonl(0x0a000001) };
			s.head = room + 64; s.net = room + 84; s.data = room + 104; s.len = 200;
			memset(s.net - 18, 0xee, 38); /* simulate SEC overwrite of [nh-18..nh+19] */
			job = qi_cache_alloc(0); memset(job, 0, sizeof(*job));
			job->skb = &s; job->req.drv_ctx = &sa.qi; job->out_len = 160; job->iv_len = 8;
			job->has_mac = true; memcpy(job->mac, mac18, 18); job->ip4 = saved_outer;
			esp_input_job_done(&job->req, 0x2000000a);
			assert(result == -EBADMSG && !memcmp(s.net - 18, mac18, 18) && !memcmp(s.net, &saved_outer, 20));
			/* outer_v6 bad ICV restores full 40B outer IPv6 header */
			struct ipv6hdr saved_v6 = { .flow = htonl(0x60000000u), .payload_len = htons(200), .nexthdr = 50, .hop_limit = 64 };
			memset(s.net - 18, 0xee, 58);
			job = qi_cache_alloc(0); memset(job, 0, sizeof(*job));
			job->skb = &s; job->req.drv_ctx = &sa.qi; job->out_len = 160; job->iv_len = 8;
			job->has_mac = true; job->outer_v6 = true; memcpy(job->mac, mac18, 18); job->ip6 = saved_v6;
			esp_input_job_done(&job->req, 0x2000000a);
			assert(result == -EBADMSG && !memcmp(s.net - 18, mac18, 18) && !memcmp(s.net, &saved_v6, 40));
		}
	}

	/* W1-8 transport: XFRM's header stays in place, S/G out, in place back in. */
	for (unsigned int v6 = 0; v6 < 2; v6++)
	for (unsigned int k = 0; k < ARRAY_SIZE(kinds); k++)
	for (unsigned int len = 0; len <= 1400; len += 23) {
		const unsigned int ihl = v6 ? 40 : 20, hlen = 8 + kinds[k][0];
		const u8 proto = v6 ? 17 : 6;
		unsigned int tail;
		u8 hdr[40];
		struct sk_buff s = { .head = room + 64 };

		sa = (struct caam_esp_sa){ .transport = true, .outer_v6 = v6, .inner_family = v6 ? AF_INET6 : AF_INET,
					   .iv_len = kinds[k][0], .block_len = kinds[k][1], .icv_len = kinds[k][2] };
		tail = (-(len + 2) & (sa.block_len - 1)) + 2 + sa.icv_len;
		memset(hdr, 0, sizeof(hdr));
		if (v6) {
			struct ipv6hdr *h = (void *)hdr;
			h->version = 6; h->payload_len = htons(len); h->nexthdr = proto; h->hop_limit = 64;
			h->saddr[0] = htonl(0x20010db8); h->daddr[0] = htonl(0x20010db8); h->daddr[3] = 2;
		} else {
			struct iphdr *h = (void *)hdr;
			h->version = 4; h->ihl = 5; h->tot_len = htons(ihl + len); h->ttl = 64; h->protocol = proto;
			h->id = 77; h->saddr = htonl(0xc0000201); h->daddr = htonl(0xc0000202);
			h->check = ip_fast_csum(h, 5);
		}
		for (unsigned int i = 0; i < len; i++) orig[i] = i * 13 + len;
		memset(room, 0xa5, sizeof(room));
		/* after xfrm{4,6}_transport_output(): header moved down, a gap for ESP and IV */
		s.net = s.head; s.data = s.net + ihl + hlen; s.mac = s.net + (v6 ? 6 : 9); s.len = len;
		s.end = s.data + len + tail;
		memcpy(s.net, hdr, ihl);
		memcpy(s.data, orig, len);
		encrypting = true; sec_status = 0; expanded = 0; out_skb = NULL;
		assert(caam_esp_output(&sa, &s) == -EINPROGRESS && out_skb == &s && !result && !expanded);
		assert(s.data == s.net && s.len == ihl + hlen + len + tail);
		if (v6) {
			assert(ipv6_hdr(&s)->nexthdr == 50 && ntohs(ipv6_hdr(&s)->payload_len) == s.len - 40);
			assert(!memcmp(s.net, hdr, 4) && !memcmp(s.net + 7, hdr + 7, 33));
		} else {
			assert(ip_hdr(&s)->protocol == 50 && ntohs(ip_hdr(&s)->tot_len) == s.len && !ip_fast_csum(s.net, 5));
			assert(!memcmp(s.net, hdr, 2) && !memcmp(s.net + 4, hdr + 4, 5) && !memcmp(s.net + 12, hdr + 12, 8));
		}
		for (int i = 0; i < 64; i++) assert(room[i] == 0xa5 && s.end[i] == 0xa5);
		assert(!jobs && !mapped);

		__skb_pull(&s, ihl);				/* ip_rcv(), xfrm4_rcv() */
		{
			struct xfrm_offload xo = { .orig_mac_len = 0 };

			s.mac = s.net - 14;
			s.xo = &xo;
			encrypting = false; in_skb = NULL;
			assert(caam_esp_input(&sa, &s) == -EINPROGRESS && in_skb == &s && result == proto);
			assert(xo.orig_mac_len == 14);
			s.xo = NULL;
		}
		assert(s.trans == s.net && s.data == s.net + ihl && s.len == len && !memcmp(s.data, orig, len));
		assert(!memcmp(s.net, hdr, ihl));			/* NH byte, length and checksum restored */
		for (int i = 0; i < 64; i++) assert(room[i] == 0xa5 && s.end[i] == 0xa5);
		assert(!jobs && !mapped);
	}
	{	/* refusals: no wrong offset ever reaches the SEC (T2, pending K2) */
		struct sk_buff s = { .head = room, .end = room + 2048, .data = room + 200, .len = 100 }, t;
		struct esp_job *job;

		memset(room, 0, sizeof(room));
		for (unsigned int v6 = 0; v6 < 2; v6++) {
			const unsigned int ihl = v6 ? 40 : 20, hlen = 16, opt = v6 ? 8 : 4;

			sa = (struct caam_esp_sa){ .transport = true, .outer_v6 = v6, .inner_family = v6 ? AF_INET6 : AF_INET,
						   .iv_len = 8, .block_len = 4, .icv_len = 16 };
			encrypting = true;
			s.net = s.data - ihl - hlen; s.mac = s.net + (v6 ? 6 : 9);
			memset(s.net, 0, ihl); s.net[0] = v6 ? 0x60 : 0x45;
			t = s; t.net -= opt; t.mac -= opt; t.net[0] = v6 ? 0x60 : 0x46;
			assert(caam_esp_output(&sa, &t) == -EOPNOTSUPP);		/* options, extension headers */
			t = s; t.net += 4; assert(caam_esp_output(&sa, &t) == -EINVAL);
			t = s; t.mac++; assert(caam_esp_output(&sa, &t) == -EINVAL);
			s.net[0] = v6 ? 0x45 : 0x60; t = s; assert(caam_esp_output(&sa, &t) == -EINVAL);
			s.net[0] = v6 ? 0x60 : 0x45;
			if (!v6) { s.net[0] = 0x46; t = s; assert(caam_esp_output(&sa, &t) == -EINVAL); s.net[0] = 0x45; }
			sec_status = 0x50000008; t = s; assert(caam_esp_output(&sa, &t) == -EINPROGRESS && result == -EIO);
			sec_status = 0;
			fail_enqueue = 1; t = s; assert(caam_esp_output(&sa, &t) == -EAGAIN); fail_enqueue = 0;
			assert(!jobs && !mapped);

			encrypting = false;
			s.net = s.data - ihl; memset(s.net, 0, ihl); s.net[0] = v6 ? 0x60 : 0x45;
			t = s; t.net -= opt; assert(caam_esp_input(&sa, &t) == -EOPNOTSUPP);
			t = s; t.net += 4; assert(caam_esp_input(&sa, &t) == -EINVAL);
			t = s; t.len = hlen + 1 + sa.icv_len; assert(caam_esp_input(&sa, &t) == -EINVAL);	/* too short */
			s.net[0] = v6 ? 0x45 : 0x60; t = s; assert(caam_esp_input(&sa, &t) == -EINVAL);
			s.net[0] = v6 ? 0x60 : 0x45;
			fail_enqueue = 1; t = s; assert(caam_esp_input(&sa, &t) == -EAGAIN); fail_enqueue = 0;
			assert(!jobs && !mapped);

			/* what the SEC hands back: a bad ICV, and a header claiming more than was decrypted */
			for (int bad = 0; bad < 3; bad++) {
				t = s;
				if (v6 && bad == 1)	/* an IPv6 length cannot undercut its header */
					continue;
				if (v6)
					((struct ipv6hdr *)t.net)->payload_len = htons(bad == 2 ? 61 : 60);
				else
					((struct iphdr *)t.net)->tot_len = htons(bad == 2 ? 81 : bad == 1 ? 19 : 80);
				job = qi_cache_alloc(0); memset(job, 0, sizeof(*job));
				job->skb = &t; job->req.drv_ctx = &sa.qi; job->hdr_len = ihl; job->outer_v6 = v6;
				job->out_len = ihl + 60;
				esp_trs_input_job_done(&job->req, bad ? 0 : 0x2000000a);
				assert(in_skb == &t && result == (bad ? -EINVAL : -EBADMSG));
				assert(t.len == 100 && t.data == s.data);
			}
			assert(!jobs && !mapped);
		}
	}
	return 0;
}
"""


def job_harness(source):
    struct = re.search(r"^struct esp_job \{.*?^};\n", source, re.MULTILINE | re.DOTALL).group()
    code = source[source.index("static struct sk_buff *esp_job_done("):]
    word = "".join(re.findall(r"^#define ESP_DPOVRD.*\n", source, re.MULTILINE))
    quiet = "".join(f'#pragma GCC diagnostic ignored "-Wunused-{x}"\n' for x in ("function", "variable"))
    return quiet + ESP_SHIM + JOB_SHIM + word + struct + code + JOB_HARNESS


def test_packets_from_a_cpu_stay_inside_their_buffer(tmp_path):
    build_and_run(tmp_path, job_harness(ESP.read_text()))


@pytest.mark.parametrize("old,new", [
    ("*ip_hdr(skb) = job.ip4;\n\t\t\t__skb_put", ";\n\t\t\t__skb_put"),
    ("ALIGN(len + 2, sa->block_len)", "ALIGN(len + 1, sa->block_len)"),
    ("len < ip->ihl * 4 || len > room ? 0 : len", "len"),
    ("return len > room ? 0 : len;", "return len;"),
    ("cmd = ESP_DPOVRD | inner;", "cmd = ESP_DPOVRD | hdr_len << 16 | inner;"),
    ("job->out_len = skb->len - hlen - sa->icv_len;", "job->out_len = skb->len;"),
    ("skb_set_transport_header(skb, -(int)job.hdr_len);", "skb_reset_transport_header(skb);"),
    ("if (xo)", "if (0)"),
    ("dma_to_qm_sg_one(&job->sgt[0], job->dma, ihl, 0);", "dma_to_qm_sg_one(&job->sgt[0], job->dma, ihl + 4, 0);"),
    ("__skb_trim(skb, len - job.hdr_len);", "__skb_trim(skb, len);"),
    ("return off > (int)(ihl + hlen) ? -EOPNOTSUPP : -EINVAL;", "return -EINVAL;"),
    ("len >= job.hdr_len && len <= job.out_len", "len >= job.hdr_len"),
])
def test_the_packet_test_notices_known_mistakes(tmp_path, old, new):
    source = ESP.read_text()
    assert source.count(old) == 1
    with pytest.raises(AssertionError, match="Assertion"):
        build_and_run(tmp_path, job_harness(source.replace(old, new)))


XFRM_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <arpa/inet.h>
#include <linux/udp.h>
#include <linux/xfrm.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64;
typedef u16 __be16; typedef u32 __be32;
enum { XFRM_DEV_OFFLOAD_IN = 1, XFRM_DEV_OFFLOAD_OUT, XFRM_DEV_OFFLOAD_FWD };
enum { XFRM_DEV_OFFLOAD_UNSPECIFIED, XFRM_DEV_OFFLOAD_CRYPTO, XFRM_DEV_OFFLOAD_PACKET };
#define XFRM_DEV_OFFLOAD_FLAG_ACQ 1
#ifndef XFRM_STATE_ESN
#define XFRM_STATE_ESN 128
#endif
_Static_assert(XFRM_STATE_ESN == 128, "XFRM_STATE_ESN");
#define READ_ONCE(x) (x)
static bool fdo_ipsec_ccm_test;
struct caam_esp_params { bool encap, outer_v6; u8 inner_family; const char *cipher; const u8 *key; unsigned int key_len; const char *auth;
  const u8 *auth_key; unsigned int auth_key_len, icv_len; __be32 spi, saddr, daddr, saddr6[4], daddr6[4]; bool copy_df;
  bool esn, natt; __be16 sport, dport; u64 last_seq; unsigned int replay_window; u32 out_fqid; u8 bpid; u16 buf_size, vlan_tag; };
struct xfrm_state {
	struct xfrm_id id; struct xfrm_mark mark; u32 if_id, tfcpad;
	struct { u8 mode, replay_window, flags; u16 family; xfrm_address_t saddr; u32 extra_flags; struct xfrm_mark smark; } props;
	struct xfrm_algo_aead *aead; struct xfrm_algo *ealg; struct xfrm_algo_auth *aalg; void *calg;
	struct xfrm_encap_tmpl *encap; void *coaddr, *security;
	struct xfrm_replay_state replay; struct xfrm_replay_state_esn *replay_esn;
	struct { u8 dir, type, flags; } xso; struct { u8 family; } inner_mode;
};
#include "params.h"
int main(void)
{
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 36]; } alg = {
		.a = { "rfc4106(gcm(aes))", 288, 128 } };
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 20]; } gcm128 = {
		.a = { "rfc4106(gcm(aes))", 160, 128 } };
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 28]; } gcm192 = {
		.a = { "rfc4106(gcm(aes))", 224, 128 } };
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 20]; } gcm128_icv12 = {
		.a = { "rfc4106(gcm(aes))", 160, 96 } };
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 19]; } ccm128 = {
		.a = { "rfc4309(ccm(aes))", 152, 128 } };
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 20]; } gmac128 = {
		.a = { "rfc4543(gcm(aes))", 160, 128 } };
	union { struct xfrm_algo a; char room[sizeof(struct xfrm_algo) + 32]; } enc = { .a = { "cbc(aes)", 256 } };
	union { struct xfrm_algo_auth a; char room[sizeof(struct xfrm_algo_auth) + 32]; } auth = {
		.a = { "hmac(sha256)", 256, 128 } };
	union { struct xfrm_algo a; char room[sizeof(struct xfrm_algo) + 36]; } ctr = {
		.a = { "rfc3686(ctr(aes))", 288 } };
	struct xfrm_algo_auth other_auth = { "hmac(sha384)", 384, 128 };
	struct xfrm_algo_auth short_icv = { "hmac(sha256)", 256, 96 };
	struct xfrm_replay_state_esn esn = { .oseq_hi = 0x12, .oseq = 7, .seq_hi = 0x34, .seq = 9, .replay_window = 128 };
	struct caam_esp_params p;
	struct xfrm_state in, out = {
		.id = { .proto = IPPROTO_ESP, .spi = htonl(0x1000), .daddr.a4 = inet_addr("192.0.2.2") },
		.props = { .mode = XFRM_MODE_TUNNEL, .family = AF_INET, .flags = XFRM_STATE_AF_UNSPEC,
			   .replay_window = 32, .saddr.a4 = inet_addr("192.0.2.1") },
		.ealg = &enc.a, .aalg = &auth.a, .replay = { .oseq = 3, .seq = 5 }, .if_id = 4, .inner_mode.family = AF_INET,
		.xso = { XFRM_DEV_OFFLOAD_OUT, XFRM_DEV_OFFLOAD_PACKET } };

	assert(!fdo_xfrm_params(&out, &p));
	assert(!strcmp(p.cipher, "cbc(aes)") && !strcmp(p.auth, "hmac(sha256)") && p.icv_len == 16);
	assert(p.encap && p.key == (u8 *)enc.a.alg_key && p.key_len == 32 && p.spi == htonl(0x1000) && p.copy_df);
	assert(p.saddr == inet_addr("192.0.2.1") && p.daddr == inet_addr("192.0.2.2"));
	assert(p.auth_key == (u8 *)auth.a.alg_key && p.auth_key_len == 32);
	assert(p.last_seq == 3 && !p.replay_window && !p.out_fqid);
	in = out; in.if_id = 0; in.xso.dir = XFRM_DEV_OFFLOAD_IN; in.props.flags |= XFRM_STATE_NOPMTUDISC;
	assert(!fdo_xfrm_params(&in, &p) && !p.encap && !p.copy_df && p.last_seq == 5 && p.replay_window == 32);
	in.replay_esn = &esn;
	assert(!fdo_xfrm_params(&in, &p) && !p.esn && p.last_seq == 9 && p.replay_window == 128);
	out.replay_esn = &esn;
	assert(!fdo_xfrm_params(&out, &p) && !p.esn && p.last_seq == 7);
	{
		struct xfrm_state x_esn = out;
		x_esn.props.flags |= XFRM_STATE_ESN;
		x_esn.replay_esn = NULL;
		assert(fdo_xfrm_params(&x_esn, &p) == -EINVAL);
		x_esn.replay_esn = &esn;
		esn.oseq = 0x34;
		assert(!fdo_xfrm_params(&x_esn, &p) && p.esn && p.last_seq == 0x1200000034ULL);
		x_esn = in;
		x_esn.props.flags |= XFRM_STATE_ESN;
		x_esn.replay_esn = NULL;
		assert(fdo_xfrm_params(&x_esn, &p) == -EINVAL);
		x_esn.replay_esn = &esn;
		esn.seq_hi = 0x56; esn.seq = 0x78;
		assert(!fdo_xfrm_params(&x_esn, &p) && p.esn && p.last_seq == 0x5600000078ULL);
		esn.oseq = 7; esn.seq_hi = 0x34; esn.seq = 9;
	}
#define REFUSE(base, change) do { struct xfrm_state x = base; x.change; assert(fdo_xfrm_params(&x, &p) == -EOPNOTSUPP); } while (0)
	REFUSE(out, xso.type = XFRM_DEV_OFFLOAD_CRYPTO); REFUSE(out, xso.dir = XFRM_DEV_OFFLOAD_FWD);
	REFUSE(out, xso.flags = XFRM_DEV_OFFLOAD_FLAG_ACQ); REFUSE(out, id.proto = IPPROTO_AH);
	REFUSE(out, props.mode = XFRM_MODE_TRANSPORT);
	REFUSE(in, props.mode = XFRM_MODE_TRANSPORT);
	REFUSE(out, props.mode = XFRM_MODE_BEET); REFUSE(out, props.family = AF_UNIX);
	REFUSE(out, inner_mode.family = AF_UNSPEC); REFUSE(out, ealg = NULL);
	{
		static const __be32 v6_src[4] = { 0x00100120, 0, 0, 0x01000000 };
		static const __be32 v6_dst[4] = { 0x00100120, 0, 0, 0x02000000 };
		struct xfrm_state x6;

		/* 6in4 */
		x6 = out; x6.inner_mode.family = AF_INET6;
		assert(!fdo_xfrm_params(&x6, &p) && !p.outer_v6 && p.inner_family == AF_INET6);
		/* 4in6 */
		x6 = out; x6.props.family = AF_INET6;
		memcpy(x6.props.saddr.a6, v6_src, 16);
		memcpy(x6.id.daddr.a6, v6_dst, 16);
		assert(!fdo_xfrm_params(&x6, &p) && p.outer_v6 && p.inner_family == AF_INET);
		assert(!memcmp(p.saddr6, v6_src, 16) && !memcmp(p.daddr6, v6_dst, 16));
		/* 6in6 without NAT-T is admitted; outer-IPv6 NAT-T is refused cleanly
		 * (RFC 3948 NAT-T is IPv4-only; IPv6 UDP encap stays on SW XFRM). */
		x6.inner_mode.family = AF_INET6;
		assert(!fdo_xfrm_params(&x6, &p) && p.outer_v6 && p.inner_family == AF_INET6 && !p.natt);
		{
			struct xfrm_encap_tmpl natt6 = { UDP_ENCAP_ESPINUDP, htons(4500), htons(14500) };
			x6.encap = &natt6;
			assert(fdo_xfrm_params(&x6, &p) == -EOPNOTSUPP);
			/* 6in4 + NAT-T (outer IPv4, inner IPv6) stays admitted. */
			x6 = out; x6.inner_mode.family = AF_INET6; x6.encap = &natt6;
			assert(!fdo_xfrm_params(&x6, &p) && !p.outer_v6 && p.inner_family == AF_INET6 && p.natt);
			assert(p.sport == htons(4500) && p.dport == htons(14500));
		}
	}
	for (int bit = 1; bit < 256; bit <<= 1)
		if (bit != XFRM_STATE_NOPMTUDISC && bit != XFRM_STATE_AF_UNSPEC && bit != XFRM_STATE_ESN)
			REFUSE(out, props.flags |= bit);
	REFUSE(out, props.extra_flags = XFRM_SA_XFLAG_OSEQ_MAY_WRAP);
	{
		struct xfrm_encap_tmpl good_natt = { .encap_type = UDP_ENCAP_ESPINUDP, .encap_sport = htons(4500), .encap_dport = htons(14500) };
		struct xfrm_encap_tmpl bad_natt = good_natt;
		out.encap = &good_natt;
		assert(!fdo_xfrm_params(&out, &p) && p.natt && p.sport == htons(4500) && p.dport == htons(14500));
		in.encap = &good_natt;
		assert(!fdo_xfrm_params(&in, &p) && p.natt && p.sport == htons(4500) && p.dport == htons(14500));
		in.encap = NULL;
		bad_natt.encap_type = UDP_ENCAP_ESPINUDP_NON_IKE; REFUSE(out, encap = &bad_natt);
		bad_natt = good_natt; bad_natt.encap_sport = 0; REFUSE(out, encap = &bad_natt);
		bad_natt = good_natt; bad_natt.encap_dport = 0; REFUSE(out, encap = &bad_natt);
		{
			struct xfrm_state transport = out;
			transport.props.mode = XFRM_MODE_TRANSPORT;
			assert(fdo_xfrm_params(&transport, &p) == -EOPNOTSUPP);
		}
		out.encap = NULL;
	}
	REFUSE(out, calg = &p);
	REFUSE(out, coaddr = &p); REFUSE(out, tfcpad = 1); REFUSE(out, security = &p); REFUSE(out, mark.m = 1);
	REFUSE(out, props.smark.m = 1);
	in.if_id = 4; assert(!fdo_xfrm_params(&in, &p)); in.if_id = 0;	/* VTI */
	REFUSE(out, aalg = NULL);	/* encryption without authentication */
	REFUSE(out, aalg = &short_icv);
	REFUSE(out, aalg = &other_auth);

	/* W1-6e full cipher/HMAC/AEAD matrix + fdo_ipsec_ccm_test gate. */
	{
		static const unsigned int gcm_kbits[] = { 160, 224, 288 };
		static const unsigned int ccm_kbits[] = { 152, 216, 280 };
		static const unsigned int icv_bits[] = { 64, 96, 128 };
		static const struct { const char *name; unsigned int trunc; unsigned int max_key_bytes; } auths[] = {
			{ "hmac(md5)", 96, 64 }, { "hmac(md5)", 128, 64 },
			{ "hmac(sha1)", 96, 64 }, { "hmac(sha1)", 160, 64 },
			{ "hmac(sha256)", 128, 64 },
			{ "hmac(sha384)", 192, 128 },
			{ "hmac(sha512)", 256, 128 },
		};
		union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 64]; } aead_buf = { 0 };
		union { struct xfrm_algo e; char room[sizeof(struct xfrm_algo) + 64]; } enc_buf = { 0 };
		union { struct xfrm_algo_auth a; char room[sizeof(struct xfrm_algo_auth) + 160]; } auth_buf = { 0 };
		struct xfrm_state xw = out;

		/* AES-GCM 128/192/256 x ICV 8/12/16 */
		xw.ealg = NULL; xw.aalg = NULL; xw.aead = &aead_buf.a;
		strcpy(aead_buf.a.alg_name, "rfc4106(gcm(aes))");
		for (unsigned int i = 0; i < sizeof(gcm_kbits) / sizeof(gcm_kbits[0]); i++)
			for (unsigned int j = 0; j < sizeof(icv_bits) / sizeof(icv_bits[0]); j++) {
				aead_buf.a.alg_key_len = gcm_kbits[i];
				aead_buf.a.alg_icv_len = icv_bits[j];
				assert(!fdo_xfrm_params(&xw, &p));
				assert(p.key_len == gcm_kbits[i] / 8 && p.icv_len == icv_bits[j] / 8);
				assert(!p.auth && !p.auth_key && !p.auth_key_len);
			}
		aead_buf.a.alg_key_len = 128; aead_buf.a.alg_icv_len = 128;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		aead_buf.a.alg_key_len = 160; aead_buf.a.alg_icv_len = 160;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);

		/* AES-CCM refused by default (ask.ipsec_ccm_test=0), admitted when =1 */
		strcpy(aead_buf.a.alg_name, "rfc4309(ccm(aes))");
		for (unsigned int i = 0; i < sizeof(ccm_kbits) / sizeof(ccm_kbits[0]); i++)
			for (unsigned int j = 0; j < sizeof(icv_bits) / sizeof(icv_bits[0]); j++) {
				aead_buf.a.alg_key_len = ccm_kbits[i];
				aead_buf.a.alg_icv_len = icv_bits[j];
				fdo_ipsec_ccm_test = false;
				assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
				fdo_ipsec_ccm_test = true;
				assert(!fdo_xfrm_params(&xw, &p));
				assert(p.key_len == ccm_kbits[i] / 8 && p.icv_len == icv_bits[j] / 8);
			}
		aead_buf.a.alg_key_len = 160; aead_buf.a.alg_icv_len = 128;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		fdo_ipsec_ccm_test = false;

		/* AES-CBC (128/192/256), 3DES-CBC (192), AES-CTR (160/224/288) x all 7 HMAC variants */
		xw.aead = NULL; xw.ealg = &enc_buf.e; xw.aalg = &auth_buf.a;
		for (unsigned int ai = 0; ai < sizeof(auths) / sizeof(auths[0]); ai++) {
			strcpy(auth_buf.a.alg_name, auths[ai].name);
			auth_buf.a.alg_trunc_len = auths[ai].trunc;
			auth_buf.a.alg_key_len = auths[ai].max_key_bytes * 8;

			strcpy(enc_buf.e.alg_name, "cbc(aes)");
			for (unsigned int k = 128; k <= 256; k += 64) {
				enc_buf.e.alg_key_len = k;
				assert(!fdo_xfrm_params(&xw, &p));
				assert(p.key_len == k / 8 && p.icv_len == auths[ai].trunc / 8);
			}

			strcpy(enc_buf.e.alg_name, "rfc3686(ctr(aes))");
			for (unsigned int k = 160; k <= 288; k += 64) {
				enc_buf.e.alg_key_len = k;
				assert(!fdo_xfrm_params(&xw, &p));
				assert(p.key_len == k / 8 && p.icv_len == auths[ai].trunc / 8);
			}

			strcpy(enc_buf.e.alg_name, "cbc(des3_ede)");
			enc_buf.e.alg_key_len = 192;
			assert(!fdo_xfrm_params(&xw, &p));
			assert(p.key_len == 24 && p.icv_len == auths[ai].trunc / 8);
		}

		/* Invalid cipher/auth key lengths, truncation, and unknown algorithms stay refused. */
		strcpy(auth_buf.a.alg_name, "hmac(sha256)");
		auth_buf.a.alg_trunc_len = 128;
		auth_buf.a.alg_key_len = 65 * 8;	/* > 64B SHA-256 block */
		strcpy(enc_buf.e.alg_name, "cbc(aes)"); enc_buf.e.alg_key_len = 128;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		auth_buf.a.alg_key_len = 12;		/* non-byte-multiple */
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		auth_buf.a.alg_key_len = 0;		/* zero-length HMAC key */
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		auth_buf.a.alg_key_len = 256;
		enc_buf.e.alg_key_len = 512;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		strcpy(enc_buf.e.alg_name, "cbc(des3_ede)"); enc_buf.e.alg_key_len = 128;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		strcpy(enc_buf.e.alg_name, "rfc3686(ctr(aes))"); enc_buf.e.alg_key_len = 128;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		strcpy(enc_buf.e.alg_name, "blowfish"); enc_buf.e.alg_key_len = 128;
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
		strcpy(enc_buf.e.alg_name, "cbc(aes)");
		strcpy(auth_buf.a.alg_name, "xcbc(aes)");
		assert(fdo_xfrm_params(&xw, &p) == -EOPNOTSUPP);
	}

	out.ealg = &ctr.a; out.aalg = &auth.a;
	assert(!fdo_xfrm_params(&out, &p) && !strcmp(p.cipher, "rfc3686(ctr(aes))"));
	out.ealg = &enc.a;
	out.aead = &gcm128.a; out.ealg = NULL; out.aalg = NULL;
	assert(!fdo_xfrm_params(&out, &p));
	assert(!strcmp(p.cipher, "rfc4106(gcm(aes))") && p.key == (u8 *)gcm128.a.alg_key);
	assert(p.key_len == 20 && p.icv_len == 16 && !p.auth && !p.auth_key && !p.auth_key_len);
	in.aead = &gcm128.a; in.ealg = NULL; in.aalg = NULL;
	assert(!fdo_xfrm_params(&in, &p) && !p.encap && p.key_len == 20 && p.icv_len == 16 && !p.auth);
	out.aead = &alg.a; assert(!fdo_xfrm_params(&out, &p) && p.key_len == 36 && p.icv_len == 16);
	out.aead = &gcm192.a; assert(!fdo_xfrm_params(&out, &p) && p.key_len == 28 && p.icv_len == 16);
	out.aead = &gcm128_icv12.a; assert(!fdo_xfrm_params(&out, &p) && p.key_len == 20 && p.icv_len == 12);
	REFUSE(out, aead = &ccm128.a);		/* CCM refused when fdo_ipsec_ccm_test=0 */
	REFUSE(out, aead = &gmac128.a);		/* GMAC refused */
	REFUSE(out, ealg = &enc.a);		/* aead + ealg refused */
	REFUSE(out, aalg = &auth.a);		/* aead + aalg refused */
	return 0;
}
"""


def xfrm_admission(source):
    """fdo_xfrm_params() and the mode gate it calls."""
    return "".join(re.search(rf"^{head}\(.*?^}}\n", source, re.MULTILINE | re.DOTALL).group() for head in (
        r"static bool fdo_xfrm_transport_on", r"int fdo_xfrm_mode_check", r"int fdo_xfrm_params"))


def test_xfrm_states_the_sec_cannot_run_are_refused(tmp_path):
    (tmp_path / "params.h").write_text(xfrm_admission(XFRM.read_text()))
    build_and_run(tmp_path, "#define FDO_CAAM_ESP_TRANSPORT false\n" +
                  XFRM_HARNESS.replace("static bool fdo_ipsec_ccm_test;",
                                       "static bool fdo_ipsec_ccm_test, fdo_ipsec_transport = true;"))


TRANSPORT_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stddef.h>
#include <string.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#define NEXTHDR_HOP 0
#define NEXTHDR_ROUTING 43
#define NEXTHDR_DEST 60
#define BIT(n) (1UL << (n))
#define FDO_CAAM_ESP_TRANSPORT true
""" + XFRM_HARNESS.split("#include <assert.h>", 1)[1].split("#include \"params.h\"")[0].replace(
    "static bool fdo_ipsec_ccm_test;", "static bool fdo_ipsec_ccm_test, fdo_ipsec_transport;") + r"""
#include "trs.h"
static struct fdo_xfrm_trs_hdr h;
static int hdr(const u8 *ip, unsigned int len, u8 family, bool encap)
{
	memset(&h, 0xa5, sizeof(h));
	return fdo_xfrm_trs_hdr(ip, len, family, encap, &h);
}
int main(void)
{
	union { struct xfrm_algo_aead a; char room[sizeof(struct xfrm_algo_aead) + 20]; } gcm = {
		.a = { "rfc4106(gcm(aes))", 160, 128 } };
	struct xfrm_encap_tmpl natt = { UDP_ENCAP_ESPINUDP, htons(4500), htons(4500) };
	struct xfrm_replay_state_esn esn = { .replay_window = 128 };
	struct caam_esp_params p;
	struct xfrm_state x = {
		.id = { .proto = IPPROTO_ESP, .spi = htonl(0x1000), .daddr.a4 = inet_addr("192.0.2.2") },
		.props = { .mode = XFRM_MODE_TRANSPORT, .family = AF_INET, .replay_window = 32,
			   .saddr.a4 = inet_addr("192.0.2.1") },
		.aead = &gcm.a, .inner_mode.family = AF_INET,
		.xso = { XFRM_DEV_OFFLOAD_OUT, XFRM_DEV_OFFLOAD_PACKET } }, t;
	static const u8 other[] = { XFRM_MODE_BEET, XFRM_MODE_ROUTEOPTIMIZATION, XFRM_MODE_IN_TRIGGER, 5 };
	u8 ip[192] = { 0x45, [9] = IPPROTO_UDP };
	unsigned int i;

	/* admission: off by default, on only through the parameter */
	assert(fdo_xfrm_params(&x, &p) == -EOPNOTSUPP);
	fdo_ipsec_transport = true;
	assert(!fdo_xfrm_params(&x, &p) && p.encap && p.saddr == inet_addr("192.0.2.1") && !p.natt);
	x.xso.dir = XFRM_DEV_OFFLOAD_IN;
	assert(!fdo_xfrm_params(&x, &p) && !p.encap && p.replay_window == 32);
	x.replay_esn = &esn;			/* no ARS128 in the transport protocol */
	assert(fdo_xfrm_params(&x, &p) == -EOPNOTSUPP);
	esn.replay_window = 64;
	assert(!fdo_xfrm_params(&x, &p) && p.replay_window == 64);
	x.xso.dir = XFRM_DEV_OFFLOAD_OUT;
	esn.replay_window = 128;
	assert(!fdo_xfrm_params(&x, &p));
	x.replay_esn = NULL;
	t = x; t.encap = &natt; assert(fdo_xfrm_params(&t, &p) == -EOPNOTSUPP);
	t = x; t.inner_mode.family = AF_INET6; assert(fdo_xfrm_params(&t, &p) == -EOPNOTSUPP);
	t = x; t.props.flags = XFRM_STATE_AF_UNSPEC; assert(fdo_xfrm_params(&t, &p) == -EOPNOTSUPP);
	t = x; t.props.family = t.inner_mode.family = AF_INET6; assert(!fdo_xfrm_params(&t, &p) && p.outer_v6);
	t = x; t.props.mode = XFRM_MODE_TUNNEL; t.encap = &natt; t.inner_mode.family = AF_INET6;
	assert(!fdo_xfrm_params(&t, &p) && p.natt);
	for (i = 0; i < sizeof(other); i++) {
		t = x; t.props.mode = other[i];
		assert(fdo_xfrm_params(&t, &p) == -EOPNOTSUPP);
	}
	assert(fdo_xfrm_mode_check(&x, false) == -EOPNOTSUPP);
	t = x; t.props.mode = XFRM_MODE_TUNNEL; t.inner_mode.family = AF_INET6;
	assert(!fdo_xfrm_mode_check(&t, false));
	t.inner_mode.family = 0; assert(fdo_xfrm_mode_check(&t, true) == -EOPNOTSUPP);

	/* IPv4: the frame's own header, options included */
	assert(!hdr(ip, 28, AF_INET, true) && h.len == 20 && h.nh_off == 1 && h.nexthdr == IPPROTO_UDP);
	assert(fdo_xfrm_trs_dpovrd(&h, true) == 0x80140132);
	ip[0] = 0x46;
	assert(!hdr(ip, 32, AF_INET, true) && h.len == 24 && fdo_xfrm_trs_dpovrd(&h, true) == 0x80180132);
	ip[0] = 0x4f;
	assert(!hdr(ip, 60, AF_INET, true) && h.len == 60);
	assert(hdr(ip, 59, AF_INET, true) == -EINVAL);
	ip[0] = 0x44; assert(hdr(ip, 64, AF_INET, true) == -EINVAL);
	ip[0] = 0x65; assert(hdr(ip, 64, AF_INET, true) == -EINVAL);
	ip[0] = 0x46; ip[9] = IPPROTO_ESP;
	assert(!hdr(ip, 64, AF_INET, false) && h.len == 24 && fdo_xfrm_trs_dpovrd(&h, false) == 0x80180100);
	ip[9] = IPPROTO_UDP; assert(hdr(ip, 64, AF_INET, false) == -EPROTO);

	/* IPv6: the extension headers Linux keeps ahead of ESP */
	memset(ip, 0, sizeof(ip)); ip[0] = 0x60; ip[6] = IPPROTO_TCP;
	assert(!hdr(ip, 60, AF_INET6, true) && h.len == 40 && h.nh_off == 1 &&
	       fdo_xfrm_trs_dpovrd(&h, true) == 0x80280132);
	ip[6] = NEXTHDR_HOP; ip[40] = NEXTHDR_ROUTING; ip[41] = 0; ip[48] = NEXTHDR_DEST; ip[49] = 1;
	ip[64] = IPPROTO_UDP;
	assert(!hdr(ip, 80, AF_INET6, true) && h.len == 64 && h.nh_off == 6 && h.nexthdr == NEXTHDR_DEST &&
	       fdo_xfrm_trs_dpovrd(&h, true) == 0x80400632);
	ip[40] = NEXTHDR_DEST; ip[48] = IPPROTO_UDP; ip[49] = 0;
	assert(!hdr(ip, 64, AF_INET6, true) && h.len == 56 && h.nh_off == 6 && h.nexthdr == IPPROTO_UDP &&
	       fdo_xfrm_trs_dpovrd(&h, true) == 0x80380632);
	ip[6] = NEXTHDR_ROUTING;
	assert(!hdr(ip, 64, AF_INET6, true) && h.len == 48 && h.nh_off == 5 && h.nexthdr == NEXTHDR_DEST);
	ip[6] = NEXTHDR_HOP; ip[40] = IPPROTO_UDP; ip[41] = 3;
	assert(hdr(ip, 64, AF_INET6, true) == -EINVAL);
	ip[41] = 10; assert(!hdr(ip, 192, AF_INET6, true) && h.len == FDO_XFRM_TRS_HDR_MAX);
	ip[41] = 11; assert(hdr(ip, 192, AF_INET6, true) == -E2BIG);
	assert(hdr(ip, 39, AF_INET6, true) == -EINVAL);
	ip[0] = 0x45; assert(hdr(ip, 192, AF_INET6, true) == -EINVAL); ip[0] = 0x60;
	ip[6] = NEXTHDR_ROUTING; ip[40] = NEXTHDR_DEST; ip[41] = 0; ip[48] = IPPROTO_ESP;
	assert(!hdr(ip, 72, AF_INET6, false) && h.len == 56 && h.nh_off == 6 &&
	       fdo_xfrm_trs_dpovrd(&h, false) == 0x80380600);
	ip[48] = IPPROTO_UDP; assert(hdr(ip, 72, AF_INET6, false) == -EPROTO);
	ip[6] = IPPROTO_ESP; assert(!hdr(ip, 72, AF_INET6, false) && h.len == 40 && h.nh_off == 1);
	assert(hdr(ip, 72, AF_INET6 + 1, false) == -EINVAL);
	return 0;
}
"""


def test_esp_transport_mode_is_gated_and_described(tmp_path):
    """W1-8: transport SAs only behind ipsec_transport, and the DPOVRD each frame needs."""
    source = XFRM.read_text()
    header = (XFRM.parent / "include/fdo_internal.h").read_text()
    trs = re.search(r"^#define FDO_XFRM_TRS_HDR_MAX.*?^struct fdo_xfrm_trs_hdr \{.*?^};\n", header, re.MULTILINE | re.DOTALL)
    assert trs, "fdo_internal.h has no struct fdo_xfrm_trs_hdr"
    (tmp_path / "trs.h").write_text(trs.group() + xfrm_admission(source) + "".join(
        re.search(rf"^{head}\(.*?^}}\n", source, re.MULTILINE | re.DOTALL).group()
        for head in (r"int fdo_xfrm_trs_hdr", r"u32 fdo_xfrm_trs_dpovrd")))
    build_and_run(tmp_path, TRANSPORT_HARNESS)


STEER_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <netinet/in.h>
#include <sys/socket.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64;
typedef uint16_t __be16; typedef uint32_t __be32;
enum { FLOW_OFFLOAD_XMIT_NEIGH, FLOW_OFFLOAD_XMIT_XFRM, FLOW_OFFLOAD_XMIT_DIRECT };
enum { NFPROTO_IPV4 = 2, NFPROTO_IPV6 = 10 };
enum { XFRM_DEV_OFFLOAD_CRYPTO = 1, XFRM_DEV_OFFLOAD_PACKET };
enum { XFRM_DEV_OFFLOAD_IN = 1, XFRM_DEV_OFFLOAD_OUT };
enum { XFRM_FT_FWD_NONE = 0, XFRM_FT_FWD_ALLOW_SA = 1, XFRM_FT_FWD_REJECT = -1 };
enum { XFRM_USERPOLICY_ACCEPT = 0, XFRM_USERPOLICY_BLOCK = 1 };
enum { XFRM_POLICY_IN = 0, XFRM_POLICY_OUT = 1, XFRM_POLICY_FWD = 2 };
enum { XFRM_STATE_VALID = 1 };
#define ETH_ALEN 6
#define ETH_HLEN 14
#define ETH_P_IP 0x0800
#define ETH_P_IPV6 0x86dd
#define VLAN_HLEN 4
#define CAAM_ESP_HEADROOM 128
#define STEER_BUF_SIZE 2048
#define FDO_FE_KEY_SIZE_G4_ESP 49
#define U32_MAX UINT32_MAX
#define READ_ONCE(x) (x)
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
#define rcu_dereference(p) (p)
#define rcu_dereference_protected(p, c) ((void)(c), (p))
#define lockdep_is_held(l) ((void)(l), 1)
static int fdo_xfrm_lock;
#define spin_lock_bh(l) ((void)0)
#define spin_unlock_bh(l) ((void)0)
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
static inline bool ipv6_addr_equal(const struct in6_addr *a, const struct in6_addr *b)
{
	return !memcmp(a, b, sizeof(*a));
}
static inline void put_unaligned_be16(u16 val, void *p)
{
	u8 *b = p;
	b[0] = val >> 8;
	b[1] = val & 0xff;
}
struct net_device { int ifindex; unsigned int mtu; };
struct refcount_struct { int refs; };
static bool refcount_inc_not_zero(struct refcount_struct *r)
{
	if (!r->refs) return false;
	r->refs++;
	return true;
}
#define UDP_ENCAP_ESPINUDP 2
#define UDP_ENCAP_ESPINUDP_NON_IKE 1
struct xfrm_encap_tmpl { u16 encap_type; __be16 encap_sport, encap_dport; };
struct xfrm_state {
	struct { int type, dir; struct net_device *dev; unsigned long offload_handle; u32 flags; } xso;
	u32 if_id;
	struct { u8 state; } km;
	struct refcount_struct refcnt;
	struct { __be32 spi; union { __be32 a4; __be32 a6[4]; } daddr; } id;
	struct { u16 family; union { __be32 a4; __be32 a6[4]; } saddr; } props;
	struct xfrm_encap_tmpl *encap;
	u32 tag_match_dst;
	struct in6_addr tag_match_dst6;
};
static void xfrm_state_put(struct xfrm_state *x) { x->refcnt.refs--; }
#define FDO_IPSEC_MIN_MTU 576U
#define FDO_IPSEC_MAX_WAN_MTU 1902U
struct dst_entry { struct xfrm_state *xfrm; struct dst_entry *child, *path; struct net_device *dev; unsigned int mtu; };
static unsigned int dst_mtu(const struct dst_entry *d) { return d->mtu ? d->mtu : d->dev->mtu; }
struct rtable { struct dst_entry dst; int rt_gw_family; };
struct xfrm_dst { struct dst_entry dst; struct dst_entry *route; };
#define dst_dev_rcu(d) ((d)->dev)
#define XFRM_DEV_OFFLOAD_FLAG_IF_FLOW 16
struct flow_offload_tuple {
	int xmit_type, l3proto, iifidx;
	struct dst_entry *dst_cache;
	int l4proto;
	struct in_addr src_v4, dst_v4;
	__be16 src_port, dst_port;
	struct in6_addr src_v6, dst_v6;
};
struct flowi {
	struct {
		struct {
			__be32 saddr, daddr;
			u8 flowi4_proto;
			__be16 fl4_sport, fl4_dport;
			int flowi4_iif;
		} ip4;
		struct {
			struct in6_addr saddr, daddr;
			u8 flowi6_proto;
			__be16 fl6_sport, fl6_dport;
			int flowi6_iif;
		} ip6;
	} u;
};
struct net { struct { struct { int policy_count[3]; u8 policy_default[3]; } xfrm; } ; };
static struct net init_net;
struct caam_esp_sa { u32 fqid; };
struct fdo_xfrm_sa {
	struct fdo_xfrm_sa *next;
	struct caam_esp_sa *sec;
	u64 id;
	u32 pcpu_num;
	bool outer_v6;
	bool natt;
	__be16 sport, dport;
	bool out_esp_record_live;
	bool in_steered;
	bool esp_record_live;
	u8 family, inner_family;
	u16 vlan_tag;
	struct net_device *dev;
	struct xfrm_state *x;
};
static struct fdo_xfrm_sa *fdo_xfrm_sas;
#define list_for_each_entry(p, head, m) for (p = *(head); p; p = p->next)
static struct { int icid; } steer = { 0x3f };
static bool fdo_ipsec_steer;
static u64 test_fwd_epoch = 10;
static bool test_fwd_policy_active;
static u64 xfrm_fwd_policy_epoch(void) { return test_fwd_epoch; }
static int xfrm_flowtable_fwd_check(struct net *net, const struct flowi *fl,
				    unsigned short family, struct xfrm_state *x)
{
	(void)net;
	if (!x)
		return test_fwd_policy_active ? XFRM_FT_FWD_REJECT : XFRM_FT_FWD_NONE;
	if (!test_fwd_policy_active)
		return XFRM_FT_FWD_REJECT;
	if (family == AF_INET6)
		return ipv6_addr_equal(&x->tag_match_dst6, &fl->u.ip6.daddr)
			? XFRM_FT_FWD_ALLOW_SA : XFRM_FT_FWD_REJECT;
	return x->tag_match_dst == fl->u.ip4.daddr ? XFRM_FT_FWD_ALLOW_SA : XFRM_FT_FWD_REJECT;
}
static u32 caam_esp_sa_fqid(const struct caam_esp_sa *s) { return s->fqid; }
static struct xfrm_state *dst_xfrm(const struct dst_entry *d) { return d->xfrm; }
static struct dst_entry *xfrm_dst_child(const struct dst_entry *d) { return d->child; }
static struct dst_entry *xfrm_dst_path(const struct dst_entry *d) { return d->path; }
static void *fdo_hw_get_fman(void) { return NULL; }
static int fman_pcd_port_icid(void *fm, u8 port) { return port == 0x10 ? 0x3f : 0; }
#include "driver.h"

int main(void)
{
	struct net_device wan = { 7, 1500 }, other_dev = { 8, 1500 };
	struct caam_esp_sa sec = { 0x900 };
	struct fdo_xfrm_sa sa = { .next = NULL, .sec = &sec, .id = 42, .inner_family = AF_INET, .out_esp_record_live = true };
	struct xfrm_state x = { .xso = { XFRM_DEV_OFFLOAD_PACKET, XFRM_DEV_OFFLOAD_OUT, &wan, (unsigned long)&sa },
				.props = { .family = AF_INET } };
	struct rtable path = { { .dev = &wan }, AF_INET };
	struct xfrm_dst xdst = { { &x, &path.dst, &path.dst, &wan }, NULL };
#define bundle xdst.dst
	struct flow_offload_tuple out = { FLOW_OFFLOAD_XMIT_XFRM, NFPROTO_IPV4, 3, &bundle, IPPROTO_TCP,
					  { htonl(0x0a020002) }, { htonl(0x0a010002) }, htons(50000), htons(443) };
	struct flow_offload_tuple back = { FLOW_OFFLOAD_XMIT_DIRECT, NFPROTO_IPV4, 7, NULL, IPPROTO_TCP,
					   { htonl(0x0a010002) }, { htonl(0x0a020002) }, htons(443), htons(50000) };
	struct flow_offload_tuple plain = { FLOW_OFFLOAD_XMIT_DIRECT, NFPROTO_IPV4, 3, NULL, IPPROTO_TCP,
					    { htonl(0x0a020002) }, { htonl(0x0a010002) }, htons(50000), htons(443) };
	struct flow_offload_tuple nat_other = { FLOW_OFFLOAD_XMIT_DIRECT, NFPROTO_IPV4, 7, NULL, IPPROTO_TCP,
						{ htonl(0x0a010002) }, { htonl(0x0a999999) }, htons(443), htons(50000) };
	u64 id = 1, in_id = 1, epoch = 1;
	u16 in_tag = 1;
	u32 fqid = 0x123;

	/* no IPsec: as before, whatever the parameter says (stamps policy epoch) */
	assert(!fdo_xfrm_flow(&plain, &back, &id, &in_id, &in_tag, &epoch) && !id && !in_id && !in_tag && epoch == 10);
	/* NAT with any XFRM_POLICY_FWD active must stay in SW */
	init_net.xfrm.policy_count[XFRM_POLICY_FWD] = 1;
	assert(fdo_xfrm_flow(&plain, &nat_other, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	init_net.xfrm.policy_count[XFRM_POLICY_FWD] = 0;
	/* steering off: neither direction may become a plain record */
	assert(fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0 && !id && !in_id);
	assert(fdo_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !id && !in_id);
	/* one-way FWD policy active with steering off: must stay in SW */
	test_fwd_policy_active = true;
	assert(fdo_xfrm_flow(&back, &plain, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	test_fwd_policy_active = false;

	fdo_ipsec_steer = true;
	assert(!fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42 && !in_id && epoch == 10);
	/* W1-6a: outbound UDP also steers (with FRAG_DISABLE + O/H 0x05 post-SEC frag). */
	out.l4proto = IPPROTO_UDP;
	assert(!fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42 && !in_id && epoch == 10);
	out.l4proto = IPPROTO_TCP;
	/* hub-and-spoke same WAN port or FWD policy on outbound must stay in SW */
	/* bidirectional reverse with no inbound SA: must refuse, never return plain 0 */
	assert(fdo_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !id && !in_id);
#define REFUSE(lvalue, value) do { __typeof__(lvalue) old = lvalue; lvalue = value; \
	assert(fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0 && !id); lvalue = old; } while (0)
	REFUSE(out.l3proto, 99);
	REFUSE(sa.inner_family, AF_INET6);	/* inner_family mismatch -> CPU DPOVRD */
	REFUSE(sa.inner_family, 0);		/* AF_UNSPEC mixed-inner SA must not FMan-steer */
	REFUSE(out.l4proto, IPPROTO_ICMP);	/* only TCP and UDP steer */
	REFUSE(out.iifidx, 7);			/* hub-and-spoke same WAN interface */
	REFUSE(test_fwd_policy_active, true);	/* XFRM_POLICY_FWD active on outbound */
	REFUSE(out.dst_cache, NULL);
	REFUSE(bundle.xfrm, NULL);
	REFUSE(path.dst.xfrm, &x);		/* a second transform */
	REFUSE(path.rt_gw_family, AF_INET6);
	REFUSE(path.dst.dev, &other_dev);
	REFUSE(x.xso.type, XFRM_DEV_OFFLOAD_CRYPTO);
	REFUSE(x.xso.dir, XFRM_DEV_OFFLOAD_IN);
	REFUSE(x.xso.dev, &other_dev);
	REFUSE(x.xso.offload_handle, 0);	/* deleted */
	REFUSE(sa.out_esp_record_live, false);	/* no O/H 0x05 frag record */
	REFUSE(sec.fqid, 0);			/* CPU path only */
	REFUSE(back.iifidx, 8);
	REFUSE(wan.mtu, 500);			/* below RM 16-frag minimum */
	wan.mtu = 1902;
	assert(!fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42);
	wan.mtu = 1500;
	REFUSE(wan.mtu, 1903);			/* W1-6a Fix 4: 1903..1906 aligned to 1902 */
	REFUSE(wan.mtu, 9000);			/* does not fit a buffer */
	REFUSE(path.dst.mtu, 1300);		/* outer route PMTU < WAN dev MTU */
	assert(!fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42);
	/* W1-6c NAT-T outbound steering checks encap type & ports */
	{
		struct xfrm_encap_tmpl natt = { UDP_ENCAP_ESPINUDP, htons(4500), htons(14500) };
		sa.natt = true; sa.sport = htons(4500); sa.dport = htons(14500);
		assert(fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0);
		x.encap = &natt;
		assert(!fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42);
		natt.encap_type = UDP_ENCAP_ESPINUDP_NON_IKE;
		assert(fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0);
		natt.encap_type = UDP_ENCAP_ESPINUDP;
		natt.encap_dport = htons(4501);
		assert(fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0);
		x.encap = NULL; sa.natt = false; sa.sport = 0; sa.dport = 0;
	}

	/* publication: only a live SA with live O/H 0x05 record, and matching ICID */
	assert(fdo_xfrm_flow_fqid(42, 0x10, &fqid) < 0 && fqid == 0x123);
	fdo_xfrm_sas = &sa;
	assert(fdo_xfrm_id_live(42));
	sa.out_esp_record_live = false;
	assert(!fdo_xfrm_id_live(42));
	assert(fdo_xfrm_flow_fqid(42, 0x10, &fqid) < 0 && fqid == 0x123);
	sa.out_esp_record_live = true;
	assert(fdo_xfrm_flow_fqid(41, 0x10, &fqid) < 0 && fqid == 0x123);
	assert(fdo_xfrm_flow_fqid(42, 0x0a, &fqid) < 0 && fqid == 0x123);
	assert(!fdo_xfrm_flow_fqid(42, 0x10, &fqid) && fqid == 0x900);

	/* W1-5 inbound SA matching (A288 multi-SA newest-first + one-way + epoch check) */
	struct xfrm_state x_in_old = {
		.km.state = XFRM_STATE_VALID, .refcnt.refs = 1,
		.tag_match_dst = htonl(0x0a020002),
	};
	struct xfrm_state x_in_new = {
		.km.state = XFRM_STATE_VALID, .refcnt.refs = 1,
		.tag_match_dst = htonl(0x0a030003),
	};
	struct fdo_xfrm_sa sa_in_old = {
		.next = &sa, .sec = &sec, .id = 100,
		.in_steered = true, .esp_record_live = true, .vlan_tag = 17,
		.dev = &wan, .x = &x_in_old,
	};
	struct fdo_xfrm_sa sa_in_new = {
		.next = &sa_in_old, .sec = &sec, .id = 101,
		.in_steered = true, .esp_record_live = true, .vlan_tag = 18,
		.dev = &wan, .x = &x_in_new,
	};
	fdo_xfrm_sas = &sa_in_new;
	test_fwd_policy_active = true;
	/* Newest SA (101) does not match dst 10.2.0.2, older SA (100) does -> pick 100! */
	assert(!fdo_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch));
	assert(!id && in_id == 100 && in_tag == 17 && epoch == 10);
	assert(x_in_old.refcnt.refs == 1 && x_in_new.refcnt.refs == 1);
	/* One-way inbound IPsec (other is plain, FWD policy active) also matches SA 100. */
	assert(!fdo_xfrm_flow(&back, &plain, &id, &in_id, &in_tag, &epoch));
	assert(!id && in_id == 100 && in_tag == 17 && epoch == 10);
	/* Inbound UDP is admitted too. */
	back.l4proto = IPPROTO_UDP;
	assert(!fdo_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch));
	assert(in_id == 100 && in_tag == 17);
	/* With steering off, even a matching live inbound SA must stay in SW. */
	fdo_ipsec_steer = false;
	assert(fdo_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	fdo_ipsec_steer = true;
	/* Wrong ingress interface refuses. */
	back.iifidx = 8;
	assert(fdo_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	back.iifidx = 7;
	/* Re-validation under lifecycle lock: epoch, tag, esp_record_live. */
	assert(!fdo_xfrm_in_flow_check(100, 17, 10));
	assert(fdo_xfrm_in_flow_check(100, 18, 10) < 0);
	assert(fdo_xfrm_in_flow_check(100, 17, 9) < 0);
	test_fwd_epoch = 11;
	assert(fdo_xfrm_in_flow_check(100, 17, 10) < 0);
	test_fwd_epoch = 10;
	sa_in_old.esp_record_live = false;
	assert(fdo_xfrm_in_flow_check(100, 17, 10) < 0);

	/* W1-5 49-byte all-GEC WAN ESP key layout */
	u8 ek[FDO_FE_KEY_SIZE_G4_ESP];
	struct xfrm_state xk = {
		.id = { .spi = htonl(0xdeadbeef), .daddr.a4 = htonl(0xc0000202) },
		.props = { .saddr.a4 = htonl(0xc0000201) },
	};
	fdo_xfrm_build_g4_esp_key(&xk, ek);
	assert(ek[0] == 0xde && ek[1] == 0xad && ek[2] == 0xbe && ek[3] == 0xef);
	assert(ek[4] == 0x45);
	assert(ek[5] == 192 && ek[6] == 0 && ek[7] == 2 && ek[8] == 1);
	assert(ek[9] == 192 && ek[10] == 0 && ek[11] == 2 && ek[12] == 2);
	for (int i = 13; i < 45; i++)
		assert(ek[i] == 0);
	assert(ek[45] == IPPROTO_ESP);
	assert(ek[46] == 0x08 && ek[47] == 0x00);
	assert(ek[48] == 0x00);

	/* W1-6d IPv6 G4 ESP key layout + 4in6/6in4/6in6 steering & AF_UNSPEC mismatch */
	{
		static const __be32 v6_s[4] = { 0x00100120, 0, 0, 0x01000000 };
		static const __be32 v6_d[4] = { 0x00100120, 0, 0, 0x02000000 };
		struct xfrm_state xk6 = {
			.id = { .spi = htonl(0xcafebabe) },
			.props = { .family = AF_INET6 },
		};
		memcpy(xk6.props.saddr.a6, v6_s, 16);
		memcpy(xk6.id.daddr.a6, v6_d, 16);
		fdo_xfrm_build_g4_esp_key(&xk6, ek);
		assert(ek[0] == 0xca && ek[1] == 0xfe && ek[2] == 0xba && ek[3] == 0xbe);
		assert(ek[4] == 0x00);
		for (int i = 5; i < 13; i++)
			assert(ek[i] == 0);
		assert(!memcmp(ek + 13, v6_s, 16));
		assert(!memcmp(ek + 29, v6_d, 16));
		assert(ek[45] == IPPROTO_ESP);
		assert(ek[46] == 0x86 && ek[47] == 0xdd);
		assert(ek[48] == 0x00);

		/* 6in4 & 6in6 outbound steering; outer-v6 allows rt_gw_family == AF_INET6 */
		struct flow_offload_tuple out6 = {
			FLOW_OFFLOAD_XMIT_XFRM, NFPROTO_IPV6, 3, &bundle, IPPROTO_TCP,
			.src_v6 = { .s6_addr = { 0xfd, 0, 0, 2, [15] = 2 } },
			.dst_v6 = { .s6_addr = { 0xfd, 0, 0, 1, [15] = 2 } },
			.src_port = htons(50000), .dst_port = htons(443),
		};
		struct flow_offload_tuple back6 = {
			FLOW_OFFLOAD_XMIT_DIRECT, NFPROTO_IPV6, 7, NULL, IPPROTO_TCP,
			.src_v6 = { .s6_addr = { 0xfd, 0, 0, 1, [15] = 2 } },
			.dst_v6 = { .s6_addr = { 0xfd, 0, 0, 2, [15] = 2 } },
			.src_port = htons(443), .dst_port = htons(50000),
		};
		test_fwd_policy_active = false;
		sa.outer_v6 = true; sa.family = AF_INET6; x.props.family = AF_INET6;
		path.rt_gw_family = AF_INET6;
		sa.inner_family = AF_INET;
		assert(!fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42);
		assert(fdo_xfrm_flow(&out6, &back6, &id, &in_id, &in_tag, &epoch) < 0);
		sa.inner_family = AF_INET6;
		assert(!fdo_xfrm_flow(&out6, &back6, &id, &in_id, &in_tag, &epoch) && id == 42);
		assert(fdo_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0);
		/* Inbound IPv6 inner SA matches NFPROTO_IPV6 and skips AF_INET SAs */
		sa_in_old.inner_family = AF_INET;
		sa_in_new.inner_family = AF_INET6;
		x_in_new.tag_match_dst6 = back6.dst_v6;
		test_fwd_policy_active = true;
		assert(!fdo_xfrm_flow(&back6, &out6, &id, &in_id, &in_tag, &epoch));
		assert(in_id == 101 && in_tag == 18);
		/* AF_UNSPEC (inner_family == 0) inbound also admits IPv6 */
		sa_in_new.inner_family = 0;
		assert(!fdo_xfrm_flow(&back6, &out6, &id, &in_id, &in_tag, &epoch));
		assert(in_id == 101 && in_tag == 18);
	}
	return 0;
}
"""


def steer_source(text):
    return "".join(
        re.search(rf"^(?:static )?(?:void|int|bool|struct fdo_xfrm_sa \*) ?{name}\(.*?^}}\n", text, re.MULTILINE | re.DOTALL).group()
        for name in ("fdo_xfrm_build_g4_esp_key", "fdo_xfrm_in_match_sa",
                     "fdo_xfrm_out_iif_ok", "fdo_xfrm_flow", "fdo_xfrm_find", "fdo_xfrm_id_live",
                     "fdo_xfrm_in_flow_check", "fdo_xfrm_flow_fqid"))


def test_only_flows_of_a_steerable_sa_are_steered(tmp_path):
    (tmp_path / "driver.h").write_text(steer_source(XFRM.read_text()))
    build_and_run(tmp_path, STEER_HARNESS)


@pytest.mark.parametrize("old, new", [
    ("if (!fdo_ipsec_steer)\n\t\t\treturn -EOPNOTSUPP;", "if (0) return -EOPNOTSUPP;"),
    ("!fdo_ipsec_steer || ", ""),
    ("t->l4proto != IPPROTO_TCP && t->l4proto != IPPROTO_UDP", "false"),
    ("xfrm_dst_child(t->dst_cache)->xfrm || ", ""),
    ("READ_ONCE(sa->out_esp_record_live) && ", ""),
    ("caam_esp_sa_fqid(sa->sec) &&", "true &&"),
    ("dst_mtu(outer_dst) >= wan_mtu", "true"),
    ("sa->inner_family == family &&", "true &&"),
    ("!= steer.icid", "< 0"),
    ("if (sa->id == id)", "if (sa->id)"),
    ("policy_epoch != xfrm_fwd_policy_epoch()", "false"),
    ("sa->vlan_tag == tag", "true"),
])
def test_the_steering_test_notices_known_mistakes(tmp_path, old, new):
    source = steer_source(XFRM.read_text())
    assert old in source
    (tmp_path / "driver.h").write_text(source)
    build_and_run(tmp_path, STEER_HARNESS)  # or a harness that does not build would pass
    (tmp_path / "driver.h").write_text(source.replace(old, new))
    with pytest.raises((AssertionError, subprocess.CalledProcessError)):
        build_and_run(tmp_path, STEER_HARNESS)


def test_every_ipsec_record_names_the_sa_queue_or_fails():
    """Both publication paths (a new flow, a changed MAC address) end in fdo_fe_flow_insert()."""
    text = (XFRM.parent / "fdo_flow_offload.c").read_text()
    insert = re.search(r"^static int fdo_fe_flow_insert\([^;{]*\)\n\{.*?^}\n", text, re.MULTILINE | re.DOTALL).group()
    check = insert.index("if (key->xfrm_id)")
    assert insert.rindex("fdo_hw_tx_fqid_live_locked") < check < insert.index("fdo_fe_flow_publish(")
    assert insert.index(
        "action.vlan_flags = key->vlan_edit_flags & FDO_VLANF_HW_MASK;"
    ) < insert.index("action.vlan_flags |= FMAN_PCD_VLANF_FRAG_DISABLE;")
    assert "action.tx_fqid =" not in insert[check:]
    assert re.search(r"fdo_xfrm_flow_fqid\(key->xfrm_id, key->port_id, &action\.tx_fqid\);\s*"
                     r"if \(rc\) \{\s*fdo_hw_flow_publish_end\(guard\);\s*return rc;", insert[check:])
    # The X2 NATPT lab probe publishes its own non-IPsec record (no xfrm_id).
    probe = re.search(r"/\* X2 NATPT probe: begin \*/.*?/\* X2 NATPT probe: end \*/", text, re.DOTALL)
    rest = text.replace(probe.group(), "") if probe else text
    assert len(re.findall(r"= fdo_fe_flow_publish\(", rest)) == 1
    assert len(re.findall(r"= fman_pcd_fe_flow_add\(", text)) == 1
    replace = re.search(r"^static int fdo_flow_offload_replace\([^;{]*\)\n\{.*?^}\n", text, re.MULTILINE | re.DOTALL).group()
    assert replace.index("fdo_flow_cookie_xfrm(") < replace.index("fdo_flow_gen_next(")


def test_ipsec_offer_can_exclude_the_management_port(tmp_path):
    source = XFRM.read_text()
    start = source.index("static bool fdo_xfrm_port_offered(")
    helper = source[start:source.index("\n}", start) + 2]
    attach = source[source.index("void fdo_xfrm_attach(void)"):]
    attach = attach[:attach.index("\n}") + 2]
    assert "!fdo_xfrm_port_offered(fdo_ipsec_ports, port)" in attach
    assert "module_param_named(ipsec_ports, fdo_ipsec_ports, ulong, 0444)" in source
    assert "static bool fdo_ipsec = true;" in source
    assert "static bool fdo_ipsec_steer = true;" in source
    assert "static bool fdo_ipsec_ccm_test;" in source
    harness = tmp_path / "ports.c"
    harness.write_text(r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint8_t u8;
#define BITS_PER_LONG (8 * (int)sizeof(long))
""" + helper + r"""
int main(void)
{
    for (unsigned int p = 0; p < 64; p++)
        assert(fdo_xfrm_port_offered(0, p));
    assert(fdo_xfrm_port_offered(1UL << 0x11, 0x11));
    assert(!fdo_xfrm_port_offered(1UL << 0x11, 0x10));
    assert(!fdo_xfrm_port_offered(1UL << 0x11, 0x0c));
    assert(!fdo_xfrm_port_offered(1UL << 0x11, 200));
    return 0;
}
""")
    binary = tmp_path / "ports"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(harness), "-o", str(binary)],
                   check=True)
    subprocess.run([str(binary)], check=True, timeout=10)


def test_w1_6a_tagged_lan_mtu_unwrap(tmp_path):
    """W1-6a Fix 1 & Fix 6: tagged-LAN physical MTU unwrap + flush_outbound doc."""
    flow_c = (XFRM.parent / "fdo_flow_offload.c").read_text()
    hdr_h = (XFRM.parent / "include/fdo_internal.h").read_text()

    assert "#include <linux/if_vlan.h>" in flow_c
    assert "__fdo_flow_flush_matching()" in flow_c
    assert "nf_flow_table_revoke_match()" in flow_c
    assert "flow_offload_teardown()" in flow_c
    assert "fdo_devchg_flush_work" in flow_c

    m_min = re.search(r"#define\s+FDO_IPSEC_MIN_MTU\s+(\d+U)", hdr_h)
    m_in = re.search(r"#define\s+FDO_IPSEC_MAX_IN_MTU\s+(\d+U)", hdr_h)
    m_wan = re.search(r"#define\s+FDO_IPSEC_MAX_WAN_MTU\s+(\d+U)", hdr_h)
    assert m_min and m_in and m_wan
    assert m_min.group(1) == "576U"
    assert m_in.group(1) == "1778U"
    assert m_wan.group(1) == "1902U"

    m_blk = re.search(
        r"\t\t\t\t\tif \(key\.xfrm_id\) \{\n(.*?)\n\t\t\t\t\t\} else if \(emtu",
        flow_c,
        re.DOTALL,
    )
    assert m_blk, "missing W1-6a tagged-LAN MTU check block in fdo_flow_offload.c"
    blk = m_blk.group(1)
    rx_max = re.search(r"^unsigned int fdo_tnl_rx_max_ip\(.*?^\}\n",
                       (XFRM.parent / "fdo_tunnel.c").read_text(), re.MULTILINE | re.DOTALL).group()

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef uint16_t u16;
typedef uint64_t u64;
#define READ_ONCE(x) (x)
#define ETH_DATA_LEN 1500
#define VLAN_HLEN 4
#define max(a, b) ((a) > (b) ? (a) : (b))
#define max_t(t, a, b) ((t)(a) > (t)(b) ? (t)(a) : (t)(b))
{rx_max}
#define FDO_IPSEC_MIN_MTU {m_min.group(1)}
#define FDO_IPSEC_MAX_IN_MTU {m_in.group(1)}
#define FDO_FALLBACK_UNSUPPORTED_ACTION 3

struct net_device {{
    unsigned int mtu;
    bool is_vlan;
    struct net_device *real_dev;
}};
static bool is_vlan_dev(const struct net_device *d) {{ return d->is_vlan; }}
static const struct net_device *vlan_dev_real_dev(const struct net_device *d) {{ return d->real_dev; }}

static int dev_put_calls, fallback_calls;
static unsigned int mock_max_in_mtu = FDO_IPSEC_MAX_IN_MTU;
static void dev_put(struct net_device *d) {{ (void)d; dev_put_calls++; }}
static void fdo_fallback_inc(int r) {{ (void)r; fallback_calls++; }}
static unsigned int fdo_xfrm_out_max_in_mtu(u64 id) {{ (void)id; return mock_max_in_mtu; }}

struct key_s {{ u64 xfrm_id; u16 egress_mtu; }};

static int run_check(struct net_device *bind_dev, struct net_device *true_iif_dev,
                     u16 emtu, bool nh_v6, bool is_v6, struct key_s *out_key)
{{
    struct key_s key = {{ .xfrm_id = 42, .egress_mtu = 0 }};
    if (key.xfrm_id) {{
{blk}
    }}
    *out_key = key;
    return 0;
}}

int main(void)
{{
    struct net_device phys = {{ .mtu = 1900, .is_vlan = false }};
    struct net_device vlan = {{ .mtu = 1500, .is_vlan = true, .real_dev = &phys }};
    struct key_s k;

    /* 1. Tagged VLAN 1500 over physical 1900 (> 1778) must be rejected. */
    dev_put_calls = fallback_calls = 0;
    assert(run_check(&vlan, &vlan, 1438, false, false, &k) == -EOPNOTSUPP);
    assert(dev_put_calls == 1 && fallback_calls == 1);

    /* 2. Tagged VLAN 1500 over physical 1778 (<= 1778) is accepted. */
    phys.mtu = 1778;
    dev_put_calls = fallback_calls = 0;
    assert(run_check(&vlan, &vlan, 1438, false, false, &k) == 0 && k.egress_mtu == 1438);
    assert(dev_put_calls == 0 && fallback_calls == 0);

    /* 3. Tagged VLAN 1779 (> 1778) over physical 1778 is rejected. */
    vlan.mtu = 1779;
    assert(run_check(&vlan, &vlan, 1438, false, false, &k) == -EOPNOTSUPP);

    /* 4. Untagged physical 1778 accepted; 1779 rejected. */
    assert(run_check(&phys, NULL, 1438, false, false, &k) == 0 && k.egress_mtu == 1438);
    phys.mtu = 1779;
    assert(run_check(&phys, NULL, 1438, false, false, &k) == -EOPNOTSUPP);

    /* 5. emtu < 576 or == 0xffff rejected. */
    phys.mtu = 1500;
    assert(run_check(&phys, NULL, 575, false, false, &k) == -EOPNOTSUPP);
    assert(run_check(&phys, NULL, 0xffff, false, false, &k) == -EOPNOTSUPP);

    /* 6. W1-6c NAT-T lowers max_in_mtu to 1770: 1778 rejected, 1770 accepted. */
    mock_max_in_mtu = FDO_IPSEC_MAX_IN_MTU - 8U;
    phys.mtu = 1778;
    assert(run_check(&phys, NULL, 1430, false, false, &k) == -EOPNOTSUPP);
    phys.mtu = 1770;
    assert(run_check(&phys, NULL, 1430, false, false, &k) == 0 && k.egress_mtu == 1430);
    mock_max_in_mtu = 0;
    assert(run_check(&phys, NULL, 1430, false, false, &k) == -EOPNOTSUPP);

    /* 7. IPv6 inner/nexthop refuses when the MAC admits more than emtu: 1508 B at least. */
    mock_max_in_mtu = FDO_IPSEC_MAX_IN_MTU;
    phys.mtu = 1500; vlan.mtu = 1500;
    assert(run_check(&phys, NULL, 1508, false, true, &k) == 0 && k.egress_mtu == 1508);
    assert(run_check(&phys, NULL, 1507, false, true, &k) == -EOPNOTSUPP);
    assert(run_check(&phys, NULL, 1507, true, false, &k) == -EOPNOTSUPP);
    vlan.mtu = 1400; phys.mtu = 1500;
    assert(run_check(&vlan, &vlan, 1400, false, true, &k) == -EOPNOTSUPP);
    phys.mtu = 1400;
    assert(run_check(&vlan, &vlan, 1400, false, true, &k) == -EOPNOTSUPP);
    /* Contrast: IPv4 inner/nexthop allows log_mtu > emtu (relies on O/H 0x05 frag). */
    assert(run_check(&phys, NULL, 1300, false, false, &k) == 0 && k.egress_mtu == 1300);

    return 0;
}}
"""
    build_and_run(tmp_path, harness)



def test_w1_6a_xfrm_quiesce_and_mtu_races(tmp_path):
    """W1-6a Fix 2, Fix 4, Fix 5: fdo_xfrm_state_add, port_quiesce_scope, netdev_event."""
    src = XFRM.read_text()

    def grab(pattern):
        m = re.search(pattern, src, re.MULTILINE | re.DOTALL)
        assert m, f"missing pattern in fdo_xfrm.c: {pattern}"
        return m.group(0)

    fn_prog = grab(r"^static int fdo_xfrm_oh_esp_program_locked\(.*?^\}\n")
    fn_oh_unprog = "".join(grab(rf"^static {f}\(.*?^\}}\n") for f in (
        "void fdo_xfrm_oh_natt_settled_locked", "int fdo_xfrm_oh_natt_unprogram_locked"))
    fn_qscope = grab(r"^static int fdo_xfrm_port_quiesce_scope\(.*?^\}\n")
    fn_quiesce = grab(r"^int fdo_xfrm_port_quiesce\(.*?^\}\n")
    fn_esp_oh = grab(r"^static u16 fdo_xfrm_esp_overhead\(.*?^\}\n")
    fn_add = grab(r"^static int fdo_xfrm_state_add\(.*?^\}\n")
    fn_event = grab(r"^static int fdo_xfrm_netdev_event\(.*?^\}\n")

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <arpa/inet.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int64_t s64;
typedef uint32_t __be32;
typedef uint16_t __be16;
typedef struct {{ s64 counter; }} atomic64_t;

#define __rcu
#define __packed __attribute__((packed))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define BIT(n) (1U << (n))
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define BUILD_BUG_ON(cond) ((void)sizeof(char[1 - 2 * !!(cond)]))
#define be32_to_cpu(v) ntohl(v)
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define RCU_INIT_POINTER(p, v) ((p) = (v))
#define rcu_access_pointer(p) (p)
#define GFP_KERNEL 0
#define ERR_PTR(e) ((void *)(long)(e))
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-4095)
#define PTR_ERR(p) ((int)(long)(p))
#define NL_SET_ERR_MSG(ea, msg) ((void)(ea), (void)(msg))
#define fdo_pr_info(...) ((void)0)
#define fdo_pr_warn(...) ((void)0)

#define ETH_HLEN 14
#define VLAN_HLEN 4
#define CAAM_ESP_HEADROOM 128
#define STEER_BUF_SIZE 2048
#define STEER_OH_PORT 0x05
#define FDO_FAM_V4 1
#define FDO_FAM_V6 2
#define FDO_IPSEC_MIN_MTU 576U
#define FDO_IPSEC_MAX_IN_MTU 1778U
#define FDO_IPSEC_MAX_WAN_MTU 1902U
#define FDO_FE_KEY_SIZE_G4_ESP 49
#define FDO_FE_KEY_SIZE_DUAL 50
#define FMAN_PCD_VLANF_OH_FRAG (1U << 6)
#define FMAN_PCD_FE_OWNER_FDO 1U
#define XFRM_DEV_OFFLOAD_FLAG_ACQ 1
#define XFRM_DEV_OFFLOAD_FLAG_CPU 2
#define XFRM_DEV_OFFLOAD_FLAG_IF_FLOW 16
#define XFRM_DEV_OFFLOAD_OUT 2
#define NETDEV_CHANGEMTU 0x0007
#define NOTIFY_DONE 0

struct list_head {{ struct list_head *next, *prev; }};
static inline void INIT_LIST_HEAD(struct list_head *l) {{ l->next = l; l->prev = l; }}
#define LIST_HEAD(name) struct list_head name = {{ &(name), &(name) }}
static inline void list_add(struct list_head *n, struct list_head *h) {{
    struct list_head *first = h->next;
    n->next = first; n->prev = h; first->prev = n; h->next = n;
}}
static inline void list_del_init(struct list_head *e) {{
    e->prev->next = e->next; e->next->prev = e->prev; INIT_LIST_HEAD(e);
}}
static inline void list_del(struct list_head *e) {{
    e->prev->next = e->next; e->next->prev = e->prev;
}}
static inline int list_empty(const struct list_head *h) {{ return h->next == h; }}
#define list_for_each_entry(pos, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = container_of(pos->member.next, typeof(*pos), member))
#define list_for_each_entry_safe(pos, n, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member), \\
         n = container_of(pos->member.next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = n, n = container_of(n->member.next, typeof(*n), member))

struct mutex {{ int held; }};
#define DEFINE_MUTEX(name) struct mutex name = {{ 0 }}
static void mutex_lock(struct mutex *m) {{ assert(!m->held++); }}
static void mutex_unlock(struct mutex *m) {{ assert(!--m->held); }}

struct spinlock_s {{ int held; }};
#define DEFINE_SPINLOCK(name) struct spinlock_s name = {{ 0 }}
static void spin_lock_bh(struct spinlock_s *s) {{ assert(!s->held++); }}
static void spin_unlock_bh(struct spinlock_s *s) {{ assert(!--s->held); }}

static s64 atomic64_inc_return(atomic64_t *v) {{ return ++v->counter; }}
static void *kzalloc(size_t sz, int gfp) {{ (void)gfp; return calloc(1, sz); }}
static void kfree(const void *p) {{ free((void *)p); }}

struct work_struct {{ int dummy; }};
#define INIT_WORK(w, fn) ((void)(w), (void)(fn))

struct net_device {{ char name[16]; unsigned int mtu; int refs; }};
struct udphdr {{ __be16 source, dest, len, check; }};
struct ip_esp_hdr {{ __be32 spi, seq_no; }};
static inline const char *netdev_name(const struct net_device *d) {{ return d->name; }}
static inline void dev_hold(struct net_device *d) {{ d->refs++; }}
static inline void dev_put(struct net_device *d) {{ d->refs--; }}
static inline struct net_device *netdev_notifier_info_to_dev(void *ptr) {{ return ptr; }}

struct notifier_block {{ int dummy; }};
struct netlink_ext_ack {{ int dummy; }};
enum {{ XFRM_MODE_TUNNEL }};	/* every SA here is a tunnel SA */
struct xfrm_state {{
    struct {{ __be32 spi; union {{ __be32 a4; __be32 a6[4]; }} daddr; }} id;
    struct {{ u16 family; u8 mode; }} props;
    u32 if_id, pcpu_num;
    struct {{ u8 flags, dir; unsigned long offload_handle; }} xso;
}};
struct caam_esp_params {{ bool encap, outer_v6, natt; const char *cipher; unsigned int icv_len; u8 inner_family; __be16 sport, dport; __be32 saddr, daddr, saddr6[4], daddr6[4], spi; }};
struct caam_esp_sa {{ u32 fqid; }};
struct qman_fq {{ u32 fqid; }};
struct fman {{ int dummy; }};
struct fman_pcd_fe_flow_action {{
    u8 table_idx;
    u8 key[64];
    u8 key_size;
    unsigned long enq_off;
    u32 rx_fqid;
    u16 egress_mtu;
    u8 vlan_flags;
    u32 flags;
    u64 owner_token;
}};

struct fdo_xfrm_oh_natt_root {{
    struct list_head list;
    struct list_head sas;
    u8 wan_port, family;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be16 sport, dport;
    u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
    u64 fe_token;
    bool del_failed;
    u16 mtu;
    unsigned int refcnt;
}};
struct fdo_xfrm_in_natt_root {{
    struct list_head list;
    u8 wan_port, table_idx, family, fe_key_len;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be16 sport, dport;
    u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
    u64 fe_token;
    u16 used_mask;
}};

struct fdo_xfrm_sa {{
    struct list_head list;
    struct list_head esp_list;
    struct list_head oh_esp_list;
    struct list_head oh_natt_node;
    struct work_struct work;
    struct caam_esp_sa *sec;
    struct xfrm_state *x;
    struct net_device *dev;
    u64 id;
    u32 if_id, pcpu_num;
    bool encap, outer_v6, natt;
    bool out_steered;
    bool out_esp_record_live;
    bool in_steered;
    bool esp_record_live;
    bool in_release_deferred, oh_release_deferred;
    bool to_cp_retained;
    u8 family, inner_family, wan_port;
    u8 esp_class_idx;
    u8 oh_esp_class_idx;
    u8 natt_in_table_idx;
    u8 natt_in_slot;
    u16 vlan_tag;
    u16 esp_oh;
    u16 oh_esp_mtu;
    __be16 sport, dport;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be32 spi;
    u64 esp_fe_token;
    u64 oh_esp_fe_token;
    u8 esp_key[FDO_FE_KEY_SIZE_G4_ESP];
    struct fdo_xfrm_oh_natt_root *oh_natt_root;
    struct fdo_xfrm_in_natt_root *in_natt_root;
    struct qman_fq from_sec;
    struct qman_fq to_cp;
}};

static LIST_HEAD(fdo_xfrm_sas);
static LIST_HEAD(fdo_xfrm_esp_sas);
static LIST_HEAD(fdo_xfrm_oh_esp_sas);
static LIST_HEAD(fdo_xfrm_oh_natt_roots);
static LIST_HEAD(fdo_xfrm_in_natt_roots);
static DEFINE_SPINLOCK(fdo_xfrm_lock);
static DEFINE_MUTEX(fdo_xfrm_esp_lock);
static int fdo_xfrm_tag_ida;
static bool fdo_ipsec_steer = true, fdo_ipsec_vti;
static struct {{
    u8 oh_esp_class_idx;
    struct {{ u32 tx_fqid; }} egress[0x12];
}} steer = {{ .oh_esp_class_idx = 2, .egress = {{ [0x10] = {{ .tx_fqid = 0x555 }} }} }};

static struct fman fake_fm;
static struct caam_esp_sa fake_sec = {{ .fqid = 0x901 }};
static u64 next_token = 100;
static int flow_add_calls, flow_del_calls, oh_del_calls, wan_del_calls;
static int flush_all_calls, flush_out_calls, msleep_calls, sync_net_calls;
static int inject_flush_all_rc, inject_flush_out_rc;
static void (*on_caam_create)(void);
static void (*on_flush_all)(int call_num);
static void (*on_flush_outbound)(int call_num);

static struct fman *fdo_hw_get_fman(void) {{ return &fake_fm; }}
static unsigned long fdo_hw_get_enq_fe_off(void) {{ return 0x54000UL; }}
static int fdo_hw_dev_port(struct net_device *d, u8 *port)
{{ *port = (d->name[0] == 'w') ? 0x10 : 0x11; return 0; }}
static u8 fdo_hw_port_family_mask(u8 port) {{ (void)port; return FDO_FAM_V4; }}
static int fdo_hw_g4_esp_ensure(u8 port, u8 *idx) {{ (void)port; *idx = 1; return 0; }}
static int fdo_xfrm_params(const struct xfrm_state *x, struct caam_esp_params *p)
{{ (void)x; memset(p, 0, sizeof(*p)); p->encap = true; p->cipher = "rfc4106(gcm(aes))"; p->icv_len = 16; return 0; }}
static int fdo_steer_params(const struct xfrm_state *x, struct net_device *dev, u8 port,
                            struct fdo_xfrm_sa *sa, struct caam_esp_params *p)
{{
    (void)p;
    if (dev->mtu < FDO_IPSEC_MIN_MTU || dev->mtu > FDO_IPSEC_MAX_WAN_MTU)
        return -EOPNOTSUPP;
    sa->wan_port = port;
    sa->out_steered = true;
    memset(sa->esp_key, 0, sizeof(sa->esp_key));
    memcpy(sa->esp_key, &x->id.spi, 4);
    return 0;
}}
static int fdo_steer_in_prepare(const struct xfrm_state *x, struct net_device *dev, u8 port,
                                struct fdo_xfrm_sa *sa, struct caam_esp_params *p)
{{ (void)x; (void)dev; (void)port; (void)sa; (void)p; return -EOPNOTSUPP; }}
static int fdo_steer_stop_fq(struct qman_fq *fq, bool d) {{ (void)fq; (void)d; return 0; }}
static void ida_free(int *ida, int id) {{ (void)ida; (void)id; }}
static struct caam_esp_sa *caam_esp_sa_create(const struct caam_esp_params *p)
{{ (void)p; if (on_caam_create) on_caam_create(); return &fake_sec; }}
static u32 caam_esp_sa_fqid(const struct caam_esp_sa *s) {{ return s->fqid; }}
static u64 fman_pcd_fe_alloc_token(void) {{ return ++next_token; }}
static int fman_pcd_fe_flow_add(struct fman *fm, u8 port, struct fman_pcd_fe_flow_action *a)
{{ (void)fm; (void)port; (void)a; flow_add_calls++; return 0; }}
static int fman_pcd_fe_class_flow_del_identified(struct fman *fm, u8 port, u8 idx,
                                                 const u8 *key, u8 ks, u32 owner, u64 tok)
{{
    (void)fm; (void)idx; (void)key; (void)ks; (void)owner; (void)tok;
    flow_del_calls++;
    if (port == STEER_OH_PORT) oh_del_calls++; else wan_del_calls++;
    return 0;
}}
static int fman_pcd_fe_flow_del_identified(struct fman *fm, u8 port,
                                           const u8 *key, u8 ks, u32 owner, u64 tok)
{{
    (void)fm; (void)key; (void)ks; (void)owner; (void)tok;
    flow_del_calls++;
    if (port == STEER_OH_PORT) oh_del_calls++; else wan_del_calls++;
    return 0;
}}
static int fdo_xfrm_in_natt_add_locked(struct fdo_xfrm_sa *sa) {{ (void)sa; return 0; }}
static int fdo_xfrm_in_natt_del_locked(struct fdo_xfrm_sa *sa) {{ (void)sa; return 0; }}
static int fdo_xfrm_oh_natt_add_locked(struct fdo_xfrm_sa *sa, unsigned int mtu) {{ (void)sa; (void)mtu; return 0; }}
static int fdo_xfrm_oh_natt_program_root_locked(struct fdo_xfrm_oh_natt_root *r, unsigned int mtu) {{ (void)r; (void)mtu; return 0; }}
{fn_oh_unprog}
static int fdo_flow_xfrm_flush_all(bool policy_change)
{{
    (void)policy_change;
    flush_all_calls++;
    if (on_flush_all) on_flush_all(flush_all_calls);
    return inject_flush_all_rc;
}}
static int fdo_flow_xfrm_flush_outbound(void)
{{
    flush_out_calls++;
    if (on_flush_outbound) on_flush_outbound(flush_out_calls);
    return inject_flush_out_rc;
}}
static void msleep(unsigned int ms) {{ assert(ms == 20); msleep_calls++; }}
static void synchronize_net(void) {{ sync_net_calls++; }}
static void fdo_xfrm_sa_release(struct work_struct *w) {{ (void)w; }}

{fn_prog}
{fn_qscope}
{fn_quiesce}
{fn_esp_oh}
{fn_add}
{fn_event}

static struct net_device *race_dev;
static void race_mtu_to_67036(void) {{ race_dev->mtu = 65536U + 1500U; }}
static void race_mtu_to_1903(void) {{ race_dev->mtu = 1903U; }}

static struct fdo_xfrm_sa g_raced_sa;
static struct xfrm_state g_raced_x;
static void inject_concurrent_sa_on_first_flush(int call_num)
{{
    if (call_num == 1) {{
        memset(&g_raced_sa, 0, sizeof(g_raced_sa));
        INIT_LIST_HEAD(&g_raced_sa.esp_list);
        INIT_LIST_HEAD(&g_raced_sa.oh_esp_list);
        g_raced_sa.wan_port = 0x10;
        g_raced_sa.oh_esp_class_idx = 2;
        g_raced_sa.oh_esp_fe_token = 999;
        g_raced_sa.oh_esp_mtu = 1500;
        g_raced_sa.out_esp_record_live = true;
        g_raced_sa.x = &g_raced_x;
        list_add(&g_raced_sa.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    }}
}}

static void reset_env(void)
{{
    INIT_LIST_HEAD(&fdo_xfrm_sas);
    INIT_LIST_HEAD(&fdo_xfrm_esp_sas);
    INIT_LIST_HEAD(&fdo_xfrm_oh_esp_sas);
    flow_add_calls = flow_del_calls = oh_del_calls = wan_del_calls = 0;
    flush_all_calls = flush_out_calls = msleep_calls = sync_net_calls = 0;
    inject_flush_all_rc = inject_flush_out_rc = 0;
    on_caam_create = NULL;
    on_flush_all = NULL;
    on_flush_outbound = NULL;
}}

int main(void)
{{
    struct net_device wan = {{ .name = "wan", .mtu = 1500 }};
    struct netlink_ext_ack ea = {{ 0 }};
    struct xfrm_state x1 = {{ .id.spi = htonl(0x1111), .props.family = AF_INET }};
    struct xfrm_state x2 = {{ .id.spi = htonl(0x2222), .props.family = AF_INET }};
    struct xfrm_state x3 = {{ .id.spi = htonl(0x3333), .props.family = AF_INET }};
    struct fdo_xfrm_sa *sa;

    /* --- 1. Fix 2A: u16 truncation (65536+1500=67036) & 1903 refused inside fdo_xfrm_esp_lock --- */
    reset_env();
    race_dev = &wan;
    wan.mtu = 1500;
    on_caam_create = race_mtu_to_67036;
    assert(fdo_xfrm_state_add(&wan, &x1, &ea) == 0);
    sa = (struct fdo_xfrm_sa *)(uintptr_t)x1.xso.offload_handle;
    assert(sa && !sa->out_esp_record_live && !sa->oh_esp_fe_token && flow_add_calls == 0);

    reset_env();
    wan.mtu = 1500;
    on_caam_create = race_mtu_to_1903;
    assert(fdo_xfrm_state_add(&wan, &x2, &ea) == 0);
    sa = (struct fdo_xfrm_sa *)(uintptr_t)x2.xso.offload_handle;
    assert(sa && !sa->out_esp_record_live && !sa->oh_esp_fe_token && flow_add_calls == 0);

    reset_env();
    wan.mtu = 1902;
    assert(fdo_xfrm_state_add(&wan, &x3, &ea) == 0);
    sa = (struct fdo_xfrm_sa *)(uintptr_t)x3.xso.offload_handle;
    assert(sa && sa->out_esp_record_live && sa->oh_esp_mtu == 1902 && sa->oh_esp_fe_token && flow_add_calls == 1);

    /* --- 2. Fix 4+5: inbound-only quiesce leaves outbound O/H 0x05 intact --- */
    reset_env();
    struct fdo_xfrm_sa sa_in = {{ .wan_port = 0x10, .esp_class_idx = 1, .esp_fe_token = 501, .esp_record_live = true }};
    struct fdo_xfrm_sa sa_out = {{ .wan_port = 0x10, .oh_esp_class_idx = 2, .oh_esp_fe_token = 502, .oh_esp_mtu = 1500, .out_esp_record_live = true, .x = &x3 }};
    INIT_LIST_HEAD(&sa_in.esp_list); INIT_LIST_HEAD(&sa_in.oh_esp_list);
    INIT_LIST_HEAD(&sa_out.esp_list); INIT_LIST_HEAD(&sa_out.oh_esp_list);
    list_add(&sa_in.esp_list, &fdo_xfrm_esp_sas);
    list_add(&sa_out.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    assert(fdo_xfrm_port_quiesce_scope(0x10, false) == 0);
    assert(!sa_in.esp_record_live && !sa_in.esp_fe_token && wan_del_calls == 1);
    assert(sa_out.out_esp_record_live && sa_out.oh_esp_fe_token == 502 && oh_del_calls == 0);
    assert(flush_all_calls == 1 && msleep_calls == 1 && sync_net_calls == 1);

    /* --- 3. Fix 5: fdo_xfrm_port_quiesce() aborts O/H delete when flush_all fails --- */
    reset_env();
    sa_out.out_esp_record_live = true; sa_out.oh_esp_fe_token = 502;
    list_add(&sa_out.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    inject_flush_all_rc = -EBUSY;
    assert(fdo_xfrm_port_quiesce(0x10) == -EBUSY);
    assert(!sa_out.out_esp_record_live && sa_out.oh_esp_fe_token == 502 && oh_del_calls == 0);
    assert(msleep_calls == 0 && sync_net_calls == 0);

    /* --- 4. Fix 2B: fdo_xfrm_port_quiesce() detects newly-live SA in Pass 2 and re-flushes --- */
    reset_env();
    sa_out.out_esp_record_live = true; sa_out.oh_esp_fe_token = 502;
    list_add(&sa_out.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    on_flush_all = inject_concurrent_sa_on_first_flush;
    assert(fdo_xfrm_port_quiesce(0x10) == 0);
    assert(flush_all_calls == 2 && msleep_calls == 2 && sync_net_calls == 2);
    assert(oh_del_calls == 2 && !sa_out.oh_esp_fe_token && !g_raced_sa.oh_esp_fe_token);
    assert(!g_raced_sa.out_esp_record_live && list_empty(&fdo_xfrm_oh_esp_sas));

    /* --- 5. Fix 5: fdo_xfrm_netdev_event() shrink aborts O/H update on flush_outbound failure --- */
    reset_env();
    sa_out.out_esp_record_live = true; sa_out.oh_esp_fe_token = 502; sa_out.oh_esp_mtu = 1500;
    list_add(&sa_out.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    wan.mtu = 1400;
    inject_flush_out_rc = -EBUSY;
    assert(fdo_xfrm_netdev_event(NULL, NETDEV_CHANGEMTU, &wan) == NOTIFY_DONE);
    assert(!sa_out.out_esp_record_live && sa_out.oh_esp_fe_token == 502 && sa_out.oh_esp_mtu == 1500);
    assert(flow_add_calls == 0 && oh_del_calls == 0 && msleep_calls == 0 && sync_net_calls == 0);

    /* --- 6. Fix 2B: fdo_xfrm_netdev_event() shrink Pass 2 re-flushes on concurrent SA --- */
    reset_env();
    sa_out.out_esp_record_live = true; sa_out.oh_esp_fe_token = 502; sa_out.oh_esp_mtu = 1500;
    list_add(&sa_out.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    wan.mtu = 1400;
    on_flush_outbound = inject_concurrent_sa_on_first_flush;
    assert(fdo_xfrm_netdev_event(NULL, NETDEV_CHANGEMTU, &wan) == NOTIFY_DONE);
    assert(flush_out_calls == 2 && msleep_calls == 2 && sync_net_calls == 2);
    assert(flow_add_calls == 2 && sa_out.oh_esp_mtu == 1400 && g_raced_sa.oh_esp_mtu == 1400);
    assert(sa_out.out_esp_record_live && g_raced_sa.out_esp_record_live);

    /* --- 7. Fix 4: fdo_xfrm_netdev_event() on 1903 quiesces inbound and deletes outbound O/H --- */
    reset_env();
    sa_in.esp_record_live = true; sa_in.esp_fe_token = 501;
    sa_out.out_esp_record_live = true; sa_out.oh_esp_fe_token = 502; sa_out.oh_esp_mtu = 1902;
    list_add(&sa_in.esp_list, &fdo_xfrm_esp_sas);
    list_add(&sa_out.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    wan.mtu = 1903;
    assert(fdo_xfrm_netdev_event(NULL, NETDEV_CHANGEMTU, &wan) == NOTIFY_DONE);
    assert(!sa_in.esp_record_live && !sa_in.esp_fe_token && wan_del_calls == 1);
    assert(!sa_out.out_esp_record_live && !sa_out.oh_esp_fe_token && oh_del_calls == 1);
    assert(flush_all_calls == 1 && flush_out_calls == 1 && msleep_calls == 2 && sync_net_calls == 2);

    /* --- 8. Grow within bounds (1400 -> 1902): widens O/H first then flushes outbound --- */
    reset_env();
    sa_out.out_esp_record_live = true; sa_out.oh_esp_fe_token = 502; sa_out.oh_esp_mtu = 1400;
    list_add(&sa_out.oh_esp_list, &fdo_xfrm_oh_esp_sas);
    wan.mtu = 1902;
    assert(fdo_xfrm_netdev_event(NULL, NETDEV_CHANGEMTU, &wan) == NOTIFY_DONE);
    assert(flow_add_calls == 1 && sa_out.oh_esp_mtu == 1902 && sa_out.out_esp_record_live);
    assert(flush_out_calls == 1);

    assert(!fdo_xfrm_esp_lock.held && !fdo_xfrm_lock.held);
    return 0;
}}
"""
    build_and_run(tmp_path, harness)



def test_caam_esp_sa_seq_reads_64bit_esn(tmp_path):
    """W1-6b ESN: caam_esp_sa_seq() reads 64-bit seq without rollover tear or underflow."""
    need(PDB)
    (tmp_path / "pdb.h").write_text(PDB.read_text())
    (tmp_path / "compat.h").write_text("")
    src = ESP.read_text()
    hwdesc = re.search(r"^struct esp_hwdesc \{.*?^\}[^;]*;\n", src, re.MULTILINE | re.DOTALL).group()
    sa_struct = re.search(r"^struct caam_esp_sa \{.*?^\};\n", src, re.MULTILINE | re.DOTALL).group()
    seq_fn = re.search(r"^u64 caam_esp_sa_seq\(.*?^\}\n", src, re.MULTILINE | re.DOTALL).group()

    harness = f"""
#include <assert.h>
#include <endian.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef u32 __be32;
typedef u64 dma_addr_t;

#define __packed __attribute__((packed))
#define __aligned(x) __attribute__((aligned(x)))
#define EXPORT_SYMBOL_GPL(x)
#define MAX_SDLEN 64
#define ESP_SPLIT_KEY_MAX 128
#define READ_ONCE(x) (*(const volatile typeof(x) *)&(x))
#define dma_rmb() __asm__ volatile("" ::: "memory")
#define caam32_to_cpu(x) ((u32)be32toh(x))

struct qman_fq {{ int dummy; }};
struct caam_drv_ctx {{ int dummy; }};

#include "pdb.h"
{hwdesc}
{sa_struct}
{seq_fn}

int main(void)
{{
    struct esp_hwdesc hw;
    struct caam_esp_sa sa = {{ .hw = &hw }};
    struct ipsec_encap_pdb *epdb = (void *)(hw.desc + 1);
    struct ipsec_decap_pdb *dpdb = (void *)(hw.desc + 1);

    /* 1. ESN encap rollover: raw = 0x1_00000000 -> returns 0xffffffffULL (no underflow). */
    memset(&hw, 0, sizeof(hw));
    sa.esn = true; sa.encap = true;
    epdb->seq_num_ext_hi = htobe32(1);
    epdb->seq_num = htobe32(0);
    assert(caam_esp_sa_seq(&sa) == 0xffffffffULL);

    /* 2. ESN encap raw = 0 -> clamped to 0ULL. */
    epdb->seq_num_ext_hi = htobe32(0);
    epdb->seq_num = htobe32(0);
    assert(caam_esp_sa_seq(&sa) == 0ULL);

    /* 3. ESN encap arbitrary 64-bit seq. */
    epdb->seq_num_ext_hi = htobe32(0x12);
    epdb->seq_num = htobe32(0x34);
    assert(caam_esp_sa_seq(&sa) == 0x1200000033ULL);

    /* 4. Non-ESN encap ignores seq_num_ext_hi and returns 32-bit raw - 1. */
    sa.esn = false;
    epdb->seq_num_ext_hi = htobe32(0x99);
    epdb->seq_num = htobe32(42);
    assert(caam_esp_sa_seq(&sa) == 41ULL);

    /* 5. ESN decap returns exact 64-bit seq without subtracting 1. */
    memset(&hw, 0, sizeof(hw));
    sa.esn = true; sa.encap = false;
    dpdb->seq_num_ext_hi = htobe32(2);
    dpdb->seq_num = htobe32(7);
    assert(caam_esp_sa_seq(&sa) == 0x200000007ULL);

    /* 6. Non-ESN decap returns 32-bit seq widened to u64. */
    sa.esn = false;
    dpdb->seq_num_ext_hi = htobe32(5);
    dpdb->seq_num = htobe32(99);
    assert(caam_esp_sa_seq(&sa) == 99ULL);

    return 0;
}}
"""
    build_and_run(tmp_path, harness)



@pytest.mark.parametrize("kver", [(6, 18, 68), (7, 4, 0)])
def test_ask_xfrm_state_update_stats_and_ops(tmp_path, kver):
    """W1-6b ESN: xdo_dev_state_update_stats wiring, lock safety, and 64-bit replay sync."""
    src = XFRM.read_text()
    ops = re.search(r"^static const struct xfrmdev_ops fdo_xfrmdev_ops = \{.*?^\};\n",
                    src, re.MULTILINE | re.DOTALL)
    assert ops, "missing fdo_xfrmdev_ops in fdo_xfrm.c"
    assert ".xdo_dev_state_update_stats = fdo_xfrm_state_update_stats," in ops.group(0)
    assert ".xdo_dev_state_advance_esn = fdo_xfrm_advance_esn," in ops.group(0)

    fn = re.search(r"^static void fdo_xfrm_state_update_stats\(.*?^\}\n", src, re.MULTILINE | re.DOTALL)
    assert fn, "missing fdo_xfrm_state_update_stats() in fdo_xfrm.c"

    maj, minv, patch = kver
    harness = f"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <linux/xfrm.h>

typedef uint32_t u32;
typedef uint64_t u64;

#define KERNEL_VERSION(a, b, c) (((a) << 16) + ((b) << 8) + (c))
#define LINUX_VERSION_CODE KERNEL_VERSION({maj}, {minv}, {patch})
#define READ_ONCE(x) (x)
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)

struct spinlock_s {{ int held; }};
struct caam_esp_sa {{ int dummy; }};
struct fdo_xfrm_sa {{
    struct caam_esp_sa *sec;
    bool encap, in_steered;
}};
struct xfrm_state {{
    struct {{ unsigned long offload_handle; }} xso;
    struct spinlock_s lock;
    struct xfrm_replay_state replay;
    struct xfrm_replay_state_esn *replay_esn;
}};

static bool contend_lock;
static int trylock_calls, unlock_calls;
static u64 mock_seq;
static struct xfrm_state *mutate_handle_during_seq_x;
static unsigned long mutate_handle_to;

static int __attribute__((unused)) spin_trylock_bh(struct spinlock_s *l)
{{
    trylock_calls++;
    if (contend_lock || l->held)
        return 0;
    l->held = 1;
    return 1;
}}
static void __attribute__((unused)) spin_unlock_bh(struct spinlock_s *l)
{{
    unlock_calls++;
    assert(l->held == 1);
    l->held = 0;
}}
static u64 caam_esp_sa_seq(const struct caam_esp_sa *sa)
{{
    (void)sa;
    if (mutate_handle_during_seq_x) {{
        mutate_handle_during_seq_x->xso.offload_handle = mutate_handle_to;
        mutate_handle_during_seq_x = NULL;
    }}
    return mock_seq;
}}

{fn.group(0)}

int main(void)
{{
    struct caam_esp_sa sec = {{ 1 }};
    struct fdo_xfrm_sa sa = {{ .sec = &sec, .encap = true }};
    struct xfrm_replay_state_esn esn = {{ .oseq_hi = 0, .oseq = 0xffffffffU, .seq_hi = 1, .seq = 0xffffffffU }};
    struct xfrm_state x = {{
        .xso.offload_handle = (unsigned long)&sa,
        .replay_esn = &esn,
        .replay = {{ .oseq = 10, .seq = 20 }},
    }};

    /* 1. Null handle or null sec is a safe no-op. */
    x.xso.offload_handle = 0;
    mock_seq = 0x500000001ULL;
    fdo_xfrm_state_update_stats(&x);
    assert(esn.oseq_hi == 0 && esn.oseq == 0xffffffffU);

    x.xso.offload_handle = (unsigned long)&sa;
    sa.sec = NULL;
    fdo_xfrm_state_update_stats(&x);
    assert(esn.oseq_hi == 0 && esn.oseq == 0xffffffffU);
    sa.sec = &sec;

#if LINUX_VERSION_CODE < KERNEL_VERSION(7, 4, 0)
    /* 2. Contended x->lock (e.g. xfrm_timer_handler) returns without blocking or mutating. */
    contend_lock = true;
    trylock_calls = unlock_calls = 0;
    mock_seq = 0x100000005ULL;
    fdo_xfrm_state_update_stats(&x);
    assert(trylock_calls == 1 && unlock_calls == 0);
    assert(esn.oseq_hi == 0 && esn.oseq == 0xffffffffU);
    contend_lock = false;

    /* 3. Handle swap between rcu_read_unlock and trylock is ignored safely. */
    mutate_handle_during_seq_x = &x;
    mutate_handle_to = 0;
    trylock_calls = unlock_calls = 0;
    fdo_xfrm_state_update_stats(&x);
    assert(trylock_calls == 1 && unlock_calls == 1 && !x.lock.held);
    assert(esn.oseq_hi == 0 && esn.oseq == 0xffffffffU);
    x.xso.offload_handle = (unsigned long)&sa;
#endif

    /* 4. Outbound ESN updates oseq_hi/oseq monotonically across 32-bit wrap. */
    mock_seq = 0x100000005ULL;
    fdo_xfrm_state_update_stats(&x);
    assert(!x.lock.held && esn.oseq_hi == 1 && esn.oseq == 5);

    mock_seq = 0x100000003ULL; /* stale / lower than cur: must not regress */
    fdo_xfrm_state_update_stats(&x);
    assert(esn.oseq_hi == 1 && esn.oseq == 5);

    /* 5. Steered inbound ESN updates seq_hi/seq monotonically; unsteered / transport skips it. */
    sa.encap = false;
    sa.in_steered = false;
    mock_seq = 0x200000009ULL;
    fdo_xfrm_state_update_stats(&x);
    assert(esn.seq_hi == 1 && esn.seq == 0xffffffffU);
    sa.in_steered = true;
    fdo_xfrm_state_update_stats(&x);
    assert(esn.seq_hi == 2 && esn.seq == 9);
    mock_seq = 0x200000001ULL;
    fdo_xfrm_state_update_stats(&x);
    assert(esn.seq_hi == 2 && esn.seq == 9);

    /* 6. Non-ESN (replay_esn == NULL) updates 32-bit replay.{{oseq,seq}} monotonically. */
    x.replay_esn = NULL;
    sa.encap = true;
    mock_seq = 50;
    fdo_xfrm_state_update_stats(&x);
    assert(x.replay.oseq == 50);
    mock_seq = 40;
    fdo_xfrm_state_update_stats(&x);
    assert(x.replay.oseq == 50);

    sa.encap = false;
    mock_seq = 77;
    fdo_xfrm_state_update_stats(&x);
    assert(x.replay.seq == 77);
    mock_seq = 60;
    fdo_xfrm_state_update_stats(&x);
    assert(x.replay.seq == 77);

    return 0;
}}
"""
    build_and_run(tmp_path, harness)


def test_w1_6c_natt_outbound_refcount_and_quiesce(tmp_path):
    """W1-6c NAT-T: out_max_in_mtu, shared O/H 0x05 refcounting across rekey, quiesce & MTU shrink."""
    xfrm_src = XFRM.read_text()
    flow_src = (XFRM.parent / "fdo_flow_offload.c").read_text()
    internal_h = (XFRM.parent / "include/fdo_internal.h").read_text()

    def grab(src, pattern):
        m = re.search(pattern, src, re.MULTILINE | re.DOTALL)
        assert m, f"missing pattern: {pattern}"
        return m.group(0)

    l3_defs = grab(internal_h, r"^#define FDO_FLOW_L3_IPV4\b.*?^#define FDO_FLOW_NH_IPV6\b[^\n]*\n")

    fn_key_g4 = grab(flow_src, r"^void fdo_fe_build_key_g4_udp\(.*?^\}\n")
    fn_key_dual = grab(flow_src, r"^void fdo_fe_build_key_dual\(.*?^\}\n")
    fn_addr_eq = grab(xfrm_src, r"^static bool fdo_xfrm_addr_eq\(.*?^\}\n")
    fn_addr_cp = grab(xfrm_src, r"^static void fdo_xfrm_addr_copy\(.*?^\}\n")
    fn_find = grab(xfrm_src, r"^static struct fdo_xfrm_sa \*fdo_xfrm_find\(.*?^\}\n")
    fn_max_in = grab(xfrm_src, r"^unsigned int fdo_xfrm_out_max_in_mtu\(.*?^\}\n")
    fn_build_natt = grab(xfrm_src, r"^static void fdo_xfrm_build_natt_key\(.*?^\}\n")
    fn_oh_find = grab(xfrm_src, r"^static struct fdo_xfrm_oh_natt_root \*\nfdo_xfrm_oh_natt_find_locked\(.*?^\}\n")
    fn_oh_prog = "".join(grab(xfrm_src, rf"^static {f}\(.*?^\}}\n") for f in (
        "void fdo_xfrm_oh_natt_settled_locked", "int fdo_xfrm_oh_natt_unprogram_locked",
        "int fdo_xfrm_oh_natt_program_root_locked"))
    fn_oh_add = grab(xfrm_src, r"^static int fdo_xfrm_oh_natt_add_locked\(.*?^\}\n")
    fn_oh_del = grab(xfrm_src, r"^static int fdo_xfrm_del_oh_esp_record\(.*?^\}\n")
    fn_qscope = grab(xfrm_src, r"^static int fdo_xfrm_port_quiesce_scope\(.*?^\}\n")
    fn_event = grab(xfrm_src, r"^static int fdo_xfrm_netdev_event\(.*?^\}\n")

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <arpa/inet.h>
#include <netinet/in.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint16_t __be16;
typedef uint32_t __be32;

#define __rcu
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define rcu_access_pointer(p) (p)
#define GFP_KERNEL 0
#define NETDEV_CHANGEMTU 0x0007
#define NOTIFY_DONE 0
#define VLAN_VID_MASK 0x0fff
{l3_defs}
#define FDO_FE_FAMILY_V4 0x40
#define FDO_FE_FAMILY_V6 0x60
#define FDO_FE_KEY_SIZE_DUAL 50
#define FDO_FE_KEY_SIZE_G4_UDP 49
#define FDO_FE_KEY_SIZE_G4_ESP 49
#define FDO_IPSEC_MIN_MTU 576U
#define FDO_IPSEC_MAX_IN_MTU 1778U
#define FDO_IPSEC_MAX_WAN_MTU 1902U
#define STEER_OH_PORT 0x05
#define FMAN_PCD_VLANF_OH_FRAG (1U << 6)
#define FMAN_PCD_FE_OWNER_FDO 1U
#define fdo_pr_warn(...) ((void)0)

struct udphdr {{ __be16 source, dest, len, check; }};
static inline void put_unaligned_be16(u16 val, void *p) {{
    u8 *b = p; b[0] = val >> 8; b[1] = val & 0xff;
}}

struct list_head {{ struct list_head *next, *prev; }};
static inline void INIT_LIST_HEAD(struct list_head *l) {{ l->next = l; l->prev = l; }}
#define LIST_HEAD(name) struct list_head name = {{ &(name), &(name) }}
static inline void list_add(struct list_head *n, struct list_head *h) {{
    struct list_head *first = h->next;
    n->next = first; n->prev = h; first->prev = n; h->next = n;
}}
static inline void list_del(struct list_head *e) {{
    e->prev->next = e->next; e->next->prev = e->prev;
}}
static inline void list_del_init(struct list_head *e) {{
    list_del(e); INIT_LIST_HEAD(e);
}}
static inline int list_empty(const struct list_head *h) {{ return h->next == h; }}
#define list_for_each_entry(pos, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = container_of(pos->member.next, typeof(*pos), member))
#define list_for_each_entry_safe(pos, n, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member), \\
         n = container_of(pos->member.next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = n, n = container_of(n->member.next, typeof(*n), member))

struct mutex {{ int held; }};
#define DEFINE_MUTEX(name) struct mutex name = {{ 0 }}
static void mutex_lock(struct mutex *m) {{ assert(!m->held++); }}
static void mutex_unlock(struct mutex *m) {{ assert(!--m->held); }}
struct spinlock_s {{ int held; }};
#define DEFINE_SPINLOCK(name) struct spinlock_s name = {{ 0 }}
static void spin_lock_bh(struct spinlock_s *s) {{ assert(!s->held++); }}
static void spin_unlock_bh(struct spinlock_s *s) {{ assert(!--s->held); }}
static void *kzalloc(size_t sz, int gfp) {{ (void)gfp; return calloc(1, sz); }}
static void kfree(const void *p) {{ free((void *)p); }}

struct net_device {{ char name[16]; unsigned int mtu; }};
static inline const char *netdev_name(const struct net_device *d) {{ return d->name; }}
static inline struct net_device *netdev_notifier_info_to_dev(void *ptr) {{ return ptr; }}
struct notifier_block {{ int dummy; }};
struct xfrm_state {{ int dummy; }};
struct fman {{ int dummy; }};
struct fman_pcd_fe_flow_action {{
    u8 table_idx;
    u8 key[64];
    u8 key_size;
    unsigned long enq_off;
    u32 rx_fqid;
    u16 egress_mtu;
    u8 vlan_flags;
    u32 flags;
    u64 owner_token;
}};
struct fdo_flow_key {{
    u8 l3_proto, l4_proto;
    u8 src_ip[16], dst_ip[16];
    __be16 sport, dport;
    u16 vlan_ingress_vid, pppoe_sid;
}};
struct fdo_xfrm_oh_natt_root {{
    struct list_head list, sas;
    u8 wan_port, family;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be16 sport, dport;
    u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
    u64 fe_token;
    bool del_failed;
    u16 mtu;
    unsigned int refcnt;
}};
struct fdo_xfrm_sa {{
    struct list_head list, esp_list, oh_esp_list, oh_natt_node;
    u64 id;
    bool outer_v6, natt, out_esp_record_live, esp_record_live, oh_release_deferred;
    u8 family, inner_family, wan_port, esp_class_idx, oh_esp_class_idx;
    u16 esp_oh, oh_esp_mtu;
    __be16 sport, dport;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    u64 esp_fe_token, oh_esp_fe_token;
    u8 esp_key[FDO_FE_KEY_SIZE_G4_ESP];
    struct fdo_xfrm_oh_natt_root *oh_natt_root;
    struct xfrm_state *x;
    void *sec;
    struct net_device *dev;
}};
static int oh_dev_puts;
static void dev_put(struct net_device *d) {{ (void)d; oh_dev_puts++; }}

static LIST_HEAD(fdo_xfrm_sas);
static LIST_HEAD(fdo_xfrm_esp_sas);
static LIST_HEAD(fdo_xfrm_oh_esp_sas);
static LIST_HEAD(fdo_xfrm_oh_natt_roots);
static DEFINE_SPINLOCK(fdo_xfrm_lock);
static DEFINE_MUTEX(fdo_xfrm_esp_lock);
static struct {{ struct {{ u32 tx_fqid; }} egress[0x12]; }} steer = {{ .egress = {{ [0x10] = {{ .tx_fqid = 0x555 }} }} }};

static struct fman fake_fm;
static u64 next_token = 100;
static int flow_add_calls, flow_del_calls, flush_all_calls, flush_out_calls, msleep_calls, sync_net_calls;
static int sim_flush_out_rc, sim_flow_add_rc, sim_flow_del_rc;
static struct fman_pcd_fe_flow_action last_add;
static struct fdo_xfrm_sa *race_sa;
static void (*on_flush_outbound)(int call_num);

static struct fman *fdo_hw_get_fman(void) {{ return &fake_fm; }}
static unsigned long fdo_hw_get_enq_fe_off(void) {{ return 0x54000UL; }}
static int fdo_hw_dev_port(struct net_device *d, u8 *port) {{ *port = (d->name[0] == 'w') ? 0x10 : 0x11; return 0; }}
static u64 fman_pcd_fe_alloc_token(void) {{ return ++next_token; }}
static int fman_pcd_fe_flow_add(struct fman *fm, u8 port, struct fman_pcd_fe_flow_action *a) {{
    (void)fm; (void)port;
    if (sim_flow_add_rc) return sim_flow_add_rc;
    last_add = *a; flow_add_calls++; return 0;
}}
static int fman_pcd_fe_flow_del_identified(struct fman *fm, u8 port, const u8 *k, u8 ks, u32 o, u64 t) {{
    (void)fm; (void)port; (void)k; (void)ks; (void)o; (void)t; flow_del_calls++; return sim_flow_del_rc;
}}
static int fman_pcd_fe_class_flow_del_identified(struct fman *fm, u8 port, u8 idx, const u8 *k, u8 ks, u32 o, u64 t) {{
    (void)fm; (void)port; (void)idx; (void)k; (void)ks; (void)o; (void)t; flow_del_calls++; return 0;
}}
static int fdo_xfrm_in_natt_del_locked(struct fdo_xfrm_sa *sa) {{ (void)sa; return 0; }}
static int fdo_xfrm_oh_esp_program_locked(struct fdo_xfrm_sa *sa, unsigned int mtu, bool u) {{ (void)sa; (void)mtu; (void)u; return 0; }}
static int fdo_flow_xfrm_flush_all(bool p) {{ (void)p; flush_all_calls++; return 0; }}
static int fdo_flow_xfrm_flush_outbound(void) {{
    flush_out_calls++;
    if (on_flush_outbound) on_flush_outbound(flush_out_calls);
    return sim_flush_out_rc;
}}
static void msleep(unsigned int ms) {{ assert(ms == 20); msleep_calls++; }}
static void synchronize_net(void) {{ sync_net_calls++; }}

{fn_key_g4}
{fn_key_dual}
{fn_addr_eq}
{fn_addr_cp}
{fn_find}
{fn_max_in}
{fn_build_natt}
{fn_oh_find}
{fn_oh_prog}
{fn_oh_add}
{fn_oh_del}
{fn_qscope}
{fn_event}

static void flip_race_live_on_first_flush(int call_num) {{
    if (call_num == 1 && race_sa)
        race_sa->out_esp_record_live = true;
}}

static struct fdo_xfrm_sa *concurrent_del_sa;
static void delete_sa_during_flush(int call_num) {{
    (void)call_num;
    if (concurrent_del_sa) {{
        struct fdo_xfrm_sa *victim = concurrent_del_sa;
        concurrent_del_sa = NULL;
        assert(fdo_xfrm_del_oh_esp_record(victim) == 0);
    }}
}}

int main(void) {{
    struct net_device wan = {{ .name = "wan", .mtu = 1500 }};
    struct xfrm_state x1 = {{ 1 }}, x2 = {{ 2 }}, x_plain = {{ 3 }};
    struct fdo_xfrm_sa sa1 = {{
        .id = 1, .natt = true, .family = AF_INET, .wan_port = 0x10,
        .saddr = htonl(0xc0000201), .daddr = htonl(0xc0000202),
        .sport = htons(4500), .dport = htons(14500), .x = &x1,
    }};
    struct fdo_xfrm_sa sa2 = {{
        .id = 2, .natt = true, .family = AF_INET, .wan_port = 0x10,
        .saddr = htonl(0xc0000201), .daddr = htonl(0xc0000202),
        .sport = htons(4500), .dport = htons(14500), .x = &x2,
    }};
    struct fdo_xfrm_sa sa_plain = {{
        .id = 3, .natt = false, .family = AF_INET, .out_esp_record_live = true, .x = &x_plain,
    }};

    INIT_LIST_HEAD(&sa1.esp_list); INIT_LIST_HEAD(&sa1.oh_esp_list); INIT_LIST_HEAD(&sa1.oh_natt_node);
    INIT_LIST_HEAD(&sa2.esp_list); INIT_LIST_HEAD(&sa2.oh_esp_list); INIT_LIST_HEAD(&sa2.oh_natt_node);
    INIT_LIST_HEAD(&sa_plain.esp_list); INIT_LIST_HEAD(&sa_plain.oh_esp_list); INIT_LIST_HEAD(&sa_plain.oh_natt_node);
    list_add(&sa1.list, &fdo_xfrm_sas);
    list_add(&sa2.list, &fdo_xfrm_sas);
    list_add(&sa_plain.list, &fdo_xfrm_sas);

    /* 1. fdo_xfrm_out_max_in_mtu(): 1778 plain, 1770 NAT-T, 0 when not live */
    assert(fdo_xfrm_out_max_in_mtu(3) == 1778U);
    assert(fdo_xfrm_out_max_in_mtu(1) == 0U);
    assert(fdo_xfrm_out_max_in_mtu(999) == 0U);

    /* 2. First outbound NAT-T SA installs O/H 0x05 Row 0 UDP 50B record (refcnt == 1). */
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa1, 1500) == 0);
    mutex_unlock(&fdo_xfrm_esp_lock);
    assert(flow_add_calls == 1 && last_add.table_idx == 0 && last_add.key_size == 50);
    assert(last_add.vlan_flags == FMAN_PCD_VLANF_OH_FRAG && last_add.egress_mtu == 1500);
    assert(last_add.key[0] == 0x40 && last_add.key[41] == IPPROTO_UDP);
    assert(sa1.out_esp_record_live && sa1.oh_natt_root && sa1.oh_natt_root->refcnt == 1);
    assert(fdo_xfrm_out_max_in_mtu(1) == 1770U);

    /* 3. Rekey overlap: 2nd NAT-T SA with identical 5-tuple shares root (refcnt == 2, 0 adds). */
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa2, 1500) == 0);
    mutex_unlock(&fdo_xfrm_esp_lock);
    assert(flow_add_calls == 1 && sa2.oh_natt_root == sa1.oh_natt_root && sa1.oh_natt_root->refcnt == 2);
    assert(sa2.out_esp_record_live && fdo_xfrm_out_max_in_mtu(2) == 1770U);

    /* 4. Deleting 1st SA decrements refcnt -> 1 and keeps O/H Row 0 record alive for 2nd SA. */
    assert(fdo_xfrm_del_oh_esp_record(&sa1) == 0);
    assert(flow_del_calls == 0 && !sa1.out_esp_record_live && !sa1.oh_natt_root);
    assert(sa2.oh_natt_root->refcnt == 1 && sa2.out_esp_record_live && fdo_xfrm_out_max_in_mtu(2) == 1770U);

    /* 5. Re-add sa1 on smaller WAN MTU (1400 < 1500): flushes/drains + Pass 2 re-flush race check. */
    race_sa = &sa2;
    on_flush_outbound = flip_race_live_on_first_flush;
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa1, 1400) == 0);
    mutex_unlock(&fdo_xfrm_esp_lock);
    on_flush_outbound = NULL;
    assert(flush_out_calls == 2 && msleep_calls == 2 && sync_net_calls == 2);
    assert(flow_add_calls == 2 && last_add.egress_mtu == 1400 && sa1.oh_natt_root->mtu == 1400);
    assert(sa1.oh_natt_root->refcnt == 2 && sa1.out_esp_record_live && sa2.out_esp_record_live);

    /* 6. NETDEV_CHANGEMTU grow (1400 -> 1500), shrink (1500 -> 1300), and oob (1903). */
    wan.mtu = 1500;
    assert(fdo_xfrm_netdev_event(NULL, NETDEV_CHANGEMTU, &wan) == NOTIFY_DONE);
    assert(flow_add_calls == 3 && sa1.oh_natt_root->mtu == 1500 && flush_out_calls == 3);
    wan.mtu = 1300;
    assert(fdo_xfrm_netdev_event(NULL, NETDEV_CHANGEMTU, &wan) == NOTIFY_DONE);
    assert(flow_add_calls == 4 && sa1.oh_natt_root->mtu == 1300 && sa1.out_esp_record_live && sa2.out_esp_record_live);

    /* 7. Deleting both remaining SAs decrements 2 -> 1 -> 0 and deletes the Row 0 FE record once. */
    assert(fdo_xfrm_del_oh_esp_record(&sa1) == 0 && flow_del_calls == 0);
    assert(fdo_xfrm_del_oh_esp_record(&sa2) == 0 && flow_del_calls == 1);
    assert(list_empty(&fdo_xfrm_oh_natt_roots));

    /* 8. Inbound-only quiesce preserves NAT-T root; outbound quiesce tears it down. */
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa1, 1500) == 0);
    mutex_unlock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_port_quiesce_scope(0x10, false) == 0);
    assert(sa1.out_esp_record_live && sa1.oh_natt_root->fe_token && flow_del_calls == 1);
    assert(fdo_xfrm_port_quiesce_scope(0x10, true) == 0);
    assert(!sa1.out_esp_record_live && !sa1.oh_natt_root->fe_token && flow_del_calls == 2);
    assert(fdo_xfrm_del_oh_esp_record(&sa1) == 0 && list_empty(&fdo_xfrm_oh_natt_roots));

    /* 9. Regression (MEDIUM): concurrent SA delete during flush + flush failure cleans up root. */
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa1, 1500) == 0);
    mutex_unlock(&fdo_xfrm_esp_lock);
    assert(sa1.oh_natt_root && sa1.oh_natt_root->refcnt == 1);
    concurrent_del_sa = &sa1;
    on_flush_outbound = delete_sa_during_flush;
    sim_flush_out_rc = -EBUSY;
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa2, 1400) == -EBUSY);
    mutex_unlock(&fdo_xfrm_esp_lock);
    on_flush_outbound = NULL;
    sim_flush_out_rc = 0;
    assert(flow_del_calls == 3 && list_empty(&fdo_xfrm_oh_natt_roots));
    assert(!sa1.oh_natt_root && !sa2.oh_natt_root);

    /* 10. Concurrent SA delete during flush + program failure also withdraws and frees root. */
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa1, 1500) == 0);
    mutex_unlock(&fdo_xfrm_esp_lock);
    concurrent_del_sa = &sa1;
    on_flush_outbound = delete_sa_during_flush;
    sim_flow_add_rc = -ENOSPC;
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa2, 1400) == -ENOSPC);
    mutex_unlock(&fdo_xfrm_esp_lock);
    on_flush_outbound = NULL;
    sim_flow_add_rc = 0;
    assert(flow_del_calls == 3 && list_empty(&fdo_xfrm_oh_natt_roots));
    assert(!sa1.oh_natt_root && !sa2.oh_natt_root);

    /* 11. The last SA's delete fails and may have unlinked the record: the next SA
     * stays out until the delete completes, then gets a record of its own. */
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa1, 1500) == 0);
    sa1.x = NULL;		/* released */
    mutex_unlock(&fdo_xfrm_esp_lock);
    sim_flow_del_rc = -ETIMEDOUT;
    assert(fdo_xfrm_del_oh_esp_record(&sa1) == -ETIMEDOUT);
    flow_add_calls = 0;
    mutex_lock(&fdo_xfrm_esp_lock);
    assert(fdo_xfrm_oh_natt_add_locked(&sa2, 1500) == -ETIMEDOUT);
    assert(!sa2.oh_natt_root && !sa2.out_esp_record_live && !flow_add_calls);
    sim_flow_del_rc = 0;
    assert(fdo_xfrm_oh_natt_add_locked(&sa2, 1500) == 0);
    mutex_unlock(&fdo_xfrm_esp_lock);
    assert(flow_add_calls == 1 && sa2.out_esp_record_live && !sa1.oh_natt_root);
    assert(sa2.oh_natt_root->refcnt == 1);
    assert(fdo_xfrm_del_oh_esp_record(&sa1) == 0 && sa2.oh_natt_root->fe_token);
    assert(fdo_xfrm_del_oh_esp_record(&sa2) == 0 && list_empty(&fdo_xfrm_oh_natt_roots));

    /* 12. After a failed delete an MTU change (shrink, grow) completes it: a root
     * without SAs goes away, one with a live SA gets a new record. */
    for (int k = 0; k < 6; k++) {{
        bool grow = k & 1, shared = k / 2 == 1, still_failing = k / 2 == 2;

        sa1.x = &x1; sa2.x = &x2; wan.mtu = 1500;
        assert(fdo_xfrm_oh_natt_add_locked(&sa1, 1500) == 0);
        if (shared)
            assert(fdo_xfrm_oh_natt_add_locked(&sa2, 1500) == 0);
        sim_flow_del_rc = -ETIMEDOUT;
        if (shared) {{
            assert(fdo_xfrm_port_quiesce_scope(0x10, true) == -ETIMEDOUT);
            sa1.x = NULL;
        }} else {{
            sa1.x = NULL;
            assert(fdo_xfrm_del_oh_esp_record(&sa1) == -ETIMEDOUT);
        }}
        if (!still_failing)
            sim_flow_del_rc = 0;
        flow_add_calls = 0;
        wan.mtu = grow ? 1600 : 1300;
        assert(fdo_xfrm_netdev_event(NULL, NETDEV_CHANGEMTU, &wan) == NOTIFY_DONE);
        sim_flow_del_rc = 0;
        assert(flow_add_calls == shared);
        if (shared)
            assert(!sa1.oh_natt_root && sa2.oh_natt_root->refcnt == 1 &&
                   sa2.oh_natt_root->mtu == wan.mtu && sa2.oh_natt_root->fe_token &&
                   sa2.out_esp_record_live);
        assert(fdo_xfrm_del_oh_esp_record(shared ? &sa2 : &sa1) == 0);
        assert(list_empty(&fdo_xfrm_oh_natt_roots));
    }}

    /* 13. Deferred outbound release frees dev+sa on settle, while in-drain SA (sec != NULL) stays attached. */
    {{
        struct fdo_xfrm_sa *deferred = kzalloc(sizeof(*deferred), GFP_KERNEL);
        int fake_sec = 1;

        assert(deferred);
        *deferred = sa1;
        INIT_LIST_HEAD(&deferred->oh_natt_node);
        deferred->dev = &wan;
        deferred->x = NULL;
        sa2.x = NULL;
        sa2.sec = &fake_sec; /* still draining in caam_esp_sa_destroy */
        mutex_lock(&fdo_xfrm_esp_lock);
        assert(fdo_xfrm_oh_natt_add_locked(deferred, 1500) == 0);
        assert(fdo_xfrm_oh_natt_add_locked(&sa2, 1500) == 0);
        deferred->oh_natt_root->del_failed = true;
        deferred->oh_release_deferred = true;
        oh_dev_puts = 0;
        assert(fdo_xfrm_oh_natt_unprogram_locked(sa2.oh_natt_root) == 0);
        assert(oh_dev_puts == 1 && sa2.oh_natt_root && sa2.oh_natt_root->refcnt == 1);
        sa2.sec = NULL;
        mutex_unlock(&fdo_xfrm_esp_lock);
        assert(fdo_xfrm_del_oh_esp_record(&sa2) == 0 && list_empty(&fdo_xfrm_oh_natt_roots));
    }}
    assert(!fdo_xfrm_esp_lock.held && !fdo_xfrm_lock.held);
    return 0;
}}
"""
    build_and_run(tmp_path, harness)


def test_w1_6c_natt_inbound_16_spi_limit_and_fallback(tmp_path):
    """W1-6c NAT-T: 16 inbound SPIs steer via 0x06, 17th returns -ENOSPC & falls back cleanly to CPU."""
    xfrm_src = XFRM.read_text()
    flow_src = (XFRM.parent / "fdo_flow_offload.c").read_text()
    internal_h = (XFRM.parent / "include/fdo_internal.h").read_text()

    def grab(src, pattern):
        m = re.search(pattern, src, re.MULTILINE | re.DOTALL)
        assert m, f"missing pattern: {pattern}"
        return m.group(0)

    l3_defs = grab(internal_h, r"^#define FDO_FLOW_L3_IPV4\b.*?^#define FDO_FLOW_NH_IPV6\b[^\n]*\n")

    fn_key_g4 = grab(flow_src, r"^void fdo_fe_build_key_g4_udp\(.*?^\}\n")
    fn_key_dual = grab(flow_src, r"^void fdo_fe_build_key_dual\(.*?^\}\n")
    fn_addr_eq = grab(xfrm_src, r"^static bool fdo_xfrm_addr_eq\(.*?^\}\n")
    fn_addr_cp = grab(xfrm_src, r"^static void fdo_xfrm_addr_copy\(.*?^\}\n")
    fn_build_natt = grab(xfrm_src, r"^static void fdo_xfrm_build_natt_key\(.*?^\}\n")
    fn_in_find = grab(xfrm_src, r"^static struct fdo_xfrm_in_natt_root \*\nfdo_xfrm_in_natt_find_locked\(.*?^\}\n")
    fn_in_prep = grab(xfrm_src, r"^static int fdo_steer_in_prepare\(.*?^\}\n")
    fn_in_add = grab(xfrm_src, r"^static int fdo_xfrm_in_natt_add_locked\(.*?^\}\n")
    fn_in_add = ("static int fdo_xfrm_in_natt_del_locked(struct fdo_xfrm_sa *sa);\n"
                 + grab(xfrm_src, r"^static int fdo_xfrm_in_natt_settle_locked\(.*?^\}\n")
                 + fn_in_add)
    fn_in_del = grab(xfrm_src, r"^static int fdo_xfrm_in_natt_del_locked\(struct fdo_xfrm_sa \*sa\)\n\{.*?^\}\n")
    fn_esp_oh = grab(xfrm_src, r"^static u16 fdo_xfrm_esp_overhead\(.*?^\}\n")
    fn_add = grab(xfrm_src, r"^static int fdo_xfrm_state_add\(.*?^\}\n")

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <arpa/inet.h>
#include <netinet/in.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int64_t s64;
typedef uint16_t __be16;
typedef uint32_t __be32;
typedef struct {{ s64 counter; }} atomic64_t;
typedef struct {{ int counter; }} atomic_t;

#define __rcu
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define BIT(n) (1U << (n))
#define U16_MAX 0xffffU
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define BUILD_BUG_ON(cond) ((void)sizeof(char[1 - 2 * !!(cond)]))
#define be32_to_cpu(v) ntohl(v)
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define RCU_INIT_POINTER(p, v) ((p) = (v))
#define GFP_KERNEL 0
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-4095)
#define PTR_ERR(p) ((int)(long)(p))
#define NL_SET_ERR_MSG(ea, msg) ((void)(ea), (void)(msg))
#define fdo_pr_info(...) ((void)0)
#define fdo_pr_warn(...) ((void)0)
#define ETH_HLEN 14
#define VLAN_HLEN 4
#define VLAN_VID_MASK 0x0fff
#define CAAM_ESP_HEADROOM 128
#define STEER_BUF_SIZE 2048
#define STEER_OH_PORT 0x05
#define STEER_CTX_A 0xa000000200000000ULL
#define FDO_FAM_V4 1
#define FDO_FAM_V6 2
{l3_defs}
#define FDO_FE_FAMILY_V4 0x40
#define FDO_FE_FAMILY_V6 0x60
#define FDO_FE_KEY_SIZE_DUAL 50
#define FDO_FE_KEY_SIZE_G4_UDP 49
#define FDO_FE_KEY_SIZE_G4_ESP 49
#define FDO_IPSEC_MIN_MTU 576U
#define FDO_IPSEC_MAX_IN_MTU 1778U
#define FDO_IPSEC_MAX_WAN_MTU 1902U
#define XFRM_INF (~0ULL)
#define XFRM_STATE_AF_UNSPEC 32
#define XFRM_DEV_OFFLOAD_FLAG_ACQ 1
#define XFRM_DEV_OFFLOAD_FLAG_CPU 2
#define XFRM_DEV_OFFLOAD_FLAG_IF_FLOW 16
#define XFRM_DEV_OFFLOAD_OUT 2
#define FMAN_PCD_FE_OWNER_FDO 1U
#define QMAN_FQ_FLAG_TO_DCPORTAL 4

static inline void put_unaligned_be16(u16 val, void *p) {{
    u8 *b = p; b[0] = val >> 8; b[1] = val & 0xff;
}}

struct list_head {{ struct list_head *next, *prev; }};
static inline void INIT_LIST_HEAD(struct list_head *l) {{ l->next = l; l->prev = l; }}
#define LIST_HEAD(name) struct list_head name = {{ &(name), &(name) }}
static inline void list_add(struct list_head *n, struct list_head *h) {{
    struct list_head *first = h->next;
    n->next = first; n->prev = h; first->prev = n; h->next = n;
}}
static inline void list_del(struct list_head *e) {{
    e->prev->next = e->next; e->next->prev = e->prev;
}}
static inline void list_del_init(struct list_head *e) {{
    list_del(e); INIT_LIST_HEAD(e);
}}
static inline int list_empty(const struct list_head *h) {{ return h->next == h; }}
#define list_for_each_entry(pos, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = container_of(pos->member.next, typeof(*pos), member))
#define list_for_each_entry_safe(pos, n, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member), \\
         n = container_of(pos->member.next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = n, n = container_of(n->member.next, typeof(*n), member))

struct mutex {{ int held; }};
#define DEFINE_MUTEX(name) struct mutex name = {{ 0 }}
static void mutex_lock(struct mutex *m) {{ assert(!m->held++); }}
static void mutex_unlock(struct mutex *m) {{ assert(!--m->held); }}
struct spinlock_s {{ int held; }};
#define DEFINE_SPINLOCK(name) struct spinlock_s name = {{ 0 }}
static void spin_lock_bh(struct spinlock_s *s) {{ assert(!s->held++); }}
static void spin_unlock_bh(struct spinlock_s *s) {{ assert(!--s->held); }}
static s64 atomic64_inc_return(atomic64_t *v) {{ return ++v->counter; }}
static int atomic_inc_return(atomic_t *v) {{ return ++v->counter; }}
static void *kzalloc(size_t sz, int gfp) {{ (void)gfp; return calloc(1, sz); }}
static void kfree(const void *p) {{ free((void *)p); }}

typedef int cpumask_t;
static cpumask_t cpu_mask_val = 1;
static const cpumask_t *qman_affine_cpus(void) {{ return &cpu_mask_val; }}
static unsigned int cpumask_weight(const cpumask_t *m) {{ (void)m; return 1; }}
static int cpumask_nth(unsigned int n, const cpumask_t *m) {{ (void)n; (void)m; return 0; }}
static u16 qman_affine_channel(int cpu) {{ (void)cpu; return 0x40; }}

struct work_struct {{ int dummy; }};
#define INIT_WORK(w, fn) ((void)(w), (void)(fn))
struct net_device {{ char name[16]; unsigned int mtu; int refs; }};
struct udphdr {{ __be16 source, dest, len, check; }};
struct ip_esp_hdr {{ __be32 spi, seq_no; }};
static inline void dev_hold(struct net_device *d) {{ d->refs++; }}
static inline void dev_put(struct net_device *d) {{ d->refs--; }}
struct netlink_ext_ack {{ int dummy; }};
enum {{ XFRM_MODE_TUNNEL }};	/* every SA here is a tunnel SA */
struct xfrm_state {{
    struct {{ __be32 spi; union {{ __be32 a4; __be32 a6[4]; }} daddr; }} id;
    struct {{ u16 family; u8 flags, mode; union {{ __be32 a4; __be32 a6[4]; }} saddr; }} props;
    struct {{ u64 soft_byte_limit, hard_byte_limit, soft_packet_limit, hard_packet_limit; }} lft;
    u32 if_id, pcpu_num;
    struct {{ u8 flags, dir; unsigned long offload_handle; }} xso;
    __be16 test_sport, test_dport;
}};
struct caam_esp_params {{
    bool encap, outer_v6, natt;
    const char *cipher;
    unsigned int icv_len;
    u8 inner_family;
    __be16 sport, dport;
    __be32 saddr, daddr, saddr6[4], daddr6[4], spi;
    u32 out_fqid;
    u8 bpid;
    u16 buf_size, vlan_tag;
    bool inner_any;
}};
struct caam_esp_sa {{ u32 fqid; }};
struct bman_pool {{ u8 bpid; }};
struct qman_fq {{ u32 fqid; struct {{ void *dqrr; }} cb; }};
struct fman {{ int dummy; }};
struct fman_pcd_fe_flow_action {{
    u8 table_idx, key[64], key_size;
    unsigned long enq_off;
    u32 rx_fqid, flags;
    u64 owner_token;
}};
struct fdo_flow_key {{
    u8 l3_proto, l4_proto;
    u8 src_ip[16], dst_ip[16];
    __be16 sport, dport;
    u16 vlan_ingress_vid, pppoe_sid;
}};
struct fdo_xfrm_oh_natt_root {{
    struct list_head list, sas;
    u8 wan_port, family;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be16 sport, dport;
    u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
    u64 fe_token;
    bool del_failed;
    u16 mtu;
    unsigned int refcnt;
}};
struct fdo_xfrm_in_natt_root {{
    struct list_head list;
    u8 wan_port, table_idx, family, fe_key_len;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be16 sport, dport;
    u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
    u64 fe_token;
    u16 used_mask;
}};
struct fdo_xfrm_sa {{
    struct list_head list, esp_list, oh_esp_list, oh_natt_node;
    struct work_struct work;
    struct caam_esp_sa *sec;
    struct xfrm_state *x;
    struct net_device *dev;
    u64 id;
    u32 if_id, pcpu_num;
    bool encap, outer_v6, natt, out_steered, out_esp_record_live, in_steered, esp_record_live, to_cp_retained, natt_del_failed, in_release_deferred, oh_release_deferred;
    u8 family, inner_family, wan_port, esp_class_idx, oh_esp_class_idx, natt_in_table_idx, natt_in_slot;
    u16 vlan_tag, esp_oh, oh_esp_mtu;
    __be16 sport, dport;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be32 spi;
    u64 esp_fe_token, oh_esp_fe_token;
    u8 esp_key[FDO_FE_KEY_SIZE_G4_ESP];
    struct fdo_xfrm_oh_natt_root *oh_natt_root;
    struct fdo_xfrm_in_natt_root *in_natt_root;
    struct qman_fq from_sec, to_cp;
}};

static LIST_HEAD(fdo_xfrm_sas);
static LIST_HEAD(fdo_xfrm_esp_sas);
static LIST_HEAD(fdo_xfrm_oh_esp_sas);
static LIST_HEAD(fdo_xfrm_oh_natt_roots);
static LIST_HEAD(fdo_xfrm_in_natt_roots);
static DEFINE_SPINLOCK(fdo_xfrm_lock);
static DEFINE_MUTEX(fdo_xfrm_esp_lock);
static DEFINE_MUTEX(steer_lock);
static void *fdo_xfrm_in_to_cp = NULL;
static int fdo_xfrm_tag_ida, fdo_walk_wq;
static void queue_work(int wq, struct work_struct *w) {{ (void)wq; (void)w; }}
static bool fdo_ipsec_steer = true, fdo_ipsec_vti;
static bool fdo_ipsec_in_mixed;
static struct caam_esp_params last_params;
static struct bman_pool fake_pool = {{ .bpid = 5 }};
static struct {{
    struct bman_pool *pool;
    struct {{ u8 cgrid; }} to_cp_cgr;
    u32 channel;
    u8 oh_esp_class_idx;
    int icid;
    atomic_t to_cp_cpu_rr;
    struct {{ u32 tx_fqid; }} egress[0x12];
}} steer = {{ .pool = &fake_pool, .to_cp_cgr = {{ 7 }}, .channel = 0x80b, .oh_esp_class_idx = 2, .icid = 0x3f }};

static struct fman fake_fm;
static u64 next_token = 200;
static u32 next_fqid = 0x400;
static int active_tags, active_fqs;
static u16 sim_natt_mask;
static u32 sim_natt_fqids[16];
static __be32 sim_natt_spis[16];
static int sim_natt_adds, sim_natt_dels;

static struct fman *fdo_hw_get_fman(void) {{ return &fake_fm; }}
static unsigned long fdo_hw_get_enq_fe_off(void) {{ return 0x54000UL; }}
static int fdo_hw_dev_port(struct net_device *d, u8 *port) {{ (void)d; *port = 0x10; return 0; }}
static u8 fdo_hw_port_family_mask(u8 port) {{ (void)port; return FDO_FAM_V4; }}
static int fdo_hw_g4_esp_ensure(u8 port, u8 *idx) {{ (void)port; *idx = 1; return 0; }}
static int fdo_hw_natt_table_get(u8 port, u8 *idx) {{ (void)port; *idx = 2; return 0; }}
static int fman_pcd_port_icid(struct fman *fm, u8 port) {{ (void)fm; (void)port; return 0x3f; }}
static u8 bman_get_bpid(struct bman_pool *p) {{ return p->bpid; }}
static int fdo_steer_start(void) {{ return 0; }}
static int fdo_steer_fq(struct qman_fq *fq, u32 fl, u16 ch, u64 ca, u32 cb, bool cgr, u8 cg) {{
    (void)fl; (void)ch; (void)ca; (void)cb; (void)cgr; (void)cg;
    fq->fqid = ++next_fqid; active_fqs++; return 0;
}}
static int fdo_steer_stop_fq(struct qman_fq *fq, bool d) {{
    (void)d; if (fq->fqid) {{ active_fqs--; fq->fqid = 0; }} return 0;
}}
static int ida_alloc_range(int *ida, int lo, int hi, int gfp) {{
    (void)lo; (void)hi; (void)gfp; active_tags++; return ++(*ida);
}}
static void ida_free(int *ida, int id) {{ (void)ida; (void)id; active_tags--; }}
static u64 fman_pcd_fe_alloc_token(void) {{ return ++next_token; }}
static struct caam_esp_sa *caam_esp_sa_create(const struct caam_esp_params *p) {{
    struct caam_esp_sa *s = malloc(sizeof(*s));
    s->fqid = p->out_fqid ? ++next_fqid : 0;
    last_params = *p;
    return s;
}}
static u32 caam_esp_sa_fqid(const struct caam_esp_sa *s) {{ return s->fqid; }}
static int fdo_xfrm_params(const struct xfrm_state *x, struct caam_esp_params *p) {{
    memset(p, 0, sizeof(*p));
    p->encap = false; p->natt = true;
    p->cipher = "rfc4106(gcm(aes))"; p->icv_len = 16;
    p->spi = x->id.spi;
    p->saddr = x->props.saddr.a4; p->daddr = x->id.daddr.a4;
    p->sport = x->test_sport; p->dport = x->test_dport;
    p->inner_family = AF_INET;	/* the outer family, as x->inner_mode of an af-unspec SA */
    return 0;
}}
static void fdo_xfrm_build_g4_esp_key(const struct xfrm_state *x, u8 k[FDO_FE_KEY_SIZE_G4_ESP]) {{ (void)x; (void)k; }}
static int fdo_steer_params(const struct xfrm_state *x, struct net_device *d, u8 p, struct fdo_xfrm_sa *sa, struct caam_esp_params *cp) {{
    (void)x; (void)d; (void)p; (void)sa; (void)cp; return -EOPNOTSUPP;
}}
static int fdo_xfrm_oh_natt_add_locked(struct fdo_xfrm_sa *sa, unsigned int m) {{ (void)sa; (void)m; return 0; }}
static int fdo_xfrm_oh_esp_program_locked(struct fdo_xfrm_sa *sa, unsigned int m, bool u) {{ (void)sa; (void)m; (void)u; return 0; }}
static int fman_pcd_fe_flow_add(struct fman *fm, u8 p, void *a) {{ (void)fm; (void)p; (void)a; return 0; }}
static void fdo_xfrm_sa_release(struct work_struct *w) {{ (void)w; }}

static int fman_pcd_fe_natt_add(struct fman *fm, u8 port, u8 tbl, const u8 *k, u8 ks, u32 o, u64 tok, __be32 spi, u32 fqid, u8 *slot_out) {{
    (void)fm; (void)port; (void)tbl; (void)k; (void)ks; (void)o; (void)tok;
    sim_natt_adds++;
    for (u8 slot = 0; slot < 16; slot++) {{
        if (!(sim_natt_mask & (1U << slot))) {{
            sim_natt_mask |= (u16)(1U << slot);
            sim_natt_spis[slot] = spi;
            sim_natt_fqids[slot] = fqid;
            *slot_out = slot;
            return 0;
        }}
    }}
    return -ENOSPC;
}}
static int fman_pcd_fe_natt_del(struct fman *fm, u8 port, u8 tbl, const u8 *k, u8 ks, u32 o, u64 tok, u8 slot) {{
    (void)fm; (void)port; (void)tbl; (void)k; (void)ks; (void)o; (void)tok;
    assert(slot < 16 && (sim_natt_mask & (1U << slot)));
    sim_natt_dels++;
    sim_natt_mask &= ~(u16)(1U << slot);
    sim_natt_spis[slot] = 0;
    sim_natt_fqids[slot] = 0;
    return 0;
}}

{fn_key_g4}
{fn_key_dual}
{fn_addr_eq}
{fn_addr_cp}
{fn_build_natt}
{fn_in_find}
{fn_in_prep}
{fn_in_add}
{fn_in_del}
{fn_esp_oh}
{fn_add}

int main(void) {{
    struct net_device wan = {{ .name = "eth3", .mtu = 1500 }};
    struct netlink_ext_ack ea = {{ 0 }};
    struct xfrm_state xs[18];
    struct fdo_xfrm_sa *sas[18];

    memset(xs, 0, sizeof(xs));
    for (int i = 0; i < 18; i++) {{
        xs[i].id.spi = htonl(0x2000 + i);
        xs[i].props.family = AF_INET;
        xs[i].id.daddr.a4 = htonl(0xc0000202);
        xs[i].props.saddr.a4 = htonl(0xc0000201);
        xs[i].lft.soft_byte_limit = XFRM_INF;
        xs[i].lft.hard_byte_limit = XFRM_INF;
        xs[i].lft.soft_packet_limit = XFRM_INF;
        xs[i].lft.hard_packet_limit = XFRM_INF;
        xs[i].test_sport = htons(4500);
        xs[i].test_dport = htons(4500);
    }}

    /* 1. First 16 inbound NAT-T SAs steer via 0x06 slots 0..15. */
    for (int i = 0; i < 16; i++) {{
        assert(fdo_xfrm_state_add(&wan, &xs[i], &ea) == 0);
        sas[i] = (struct fdo_xfrm_sa *)(uintptr_t)xs[i].xso.offload_handle;
        assert(sas[i] && sas[i]->in_steered && sas[i]->esp_record_live);
        assert(sas[i]->natt_in_slot == (u8)i && sas[i]->natt_in_table_idx == 2);
        assert(sim_natt_spis[i] == xs[i].id.spi);
    }}
    assert(sim_natt_mask == 0xffffU && sim_natt_adds == 16);
    assert(active_tags == 16 && active_fqs == 32);

    /* 2. 17th inbound NAT-T SA on the same 5-tuple falls back cleanly to CPU (-ENOSPC in steer_in_prepare). */
    assert(fdo_xfrm_state_add(&wan, &xs[16], &ea) == 0);
    sas[16] = (struct fdo_xfrm_sa *)(uintptr_t)xs[16].xso.offload_handle;
    assert(sas[16] && !sas[16]->in_steered && !sas[16]->esp_record_live && !sas[16]->vlan_tag);
    assert(sim_natt_mask == 0xffffU && sim_natt_adds == 16);
    assert(active_tags == 16 && active_fqs == 32); /* no tag or FQ leak on -ENOSPC */

    /* 3. Direct add with full mask returns -ENOSPC; duplicate SPI returns -EEXIST. */
    mutex_lock(&fdo_xfrm_esp_lock);
    sas[16]->dev = &wan;
    sas[16]->wan_port = 0x10;
    sas[16]->natt_in_table_idx = 2;
    sas[16]->sec->fqid = 0x999;
    assert(fdo_xfrm_in_natt_add_locked(sas[16]) == -ENOSPC);
    sas[16]->dev = NULL;
    sas[16]->sec->fqid = 0;
    assert(fdo_xfrm_in_natt_add_locked(sas[0]) == -EEXIST);

    /* 4. Deleting slot 5 frees bit 5; 18th SA steers cleanly into slot 5. */
    assert(fdo_xfrm_in_natt_del_locked(sas[5]) == 0);
    assert(!sas[5]->esp_record_live && sim_natt_mask == (0xffffU ^ (1U << 5)));
    mutex_unlock(&fdo_xfrm_esp_lock);

    assert(fdo_xfrm_state_add(&wan, &xs[17], &ea) == 0);
    sas[17] = (struct fdo_xfrm_sa *)(uintptr_t)xs[17].xso.offload_handle;
    assert(sas[17] && sas[17]->in_steered && sas[17]->esp_record_live && sas[17]->natt_in_slot == 5);
    assert(sim_natt_mask == 0xffffU && sim_natt_spis[5] == xs[17].id.spi);

    /* 5. Deleting all remaining steered slots empties in_natt_roots cleanly. */
    mutex_lock(&fdo_xfrm_esp_lock);
    for (int i = 0; i < 16; i++) {{
        struct fdo_xfrm_sa *target = (i == 5) ? sas[17] : sas[i];
        assert(fdo_xfrm_in_natt_del_locked(target) == 0);
    }}
    mutex_unlock(&fdo_xfrm_esp_lock);
    assert(sim_natt_mask == 0 && list_empty(&fdo_xfrm_in_natt_roots));

    /* 6. strongSwan's af-unspec SA: steered only with ipsec_in_mixed, then for both inner versions. */
    for (int on = 0; on < 2; on++) {{
        struct xfrm_state m = xs[0];
        struct fdo_xfrm_sa *sa;

        m.id.spi = htonl(0x3000 + on);
        m.props.flags = XFRM_STATE_AF_UNSPEC;
        fdo_ipsec_in_mixed = on;
        assert(fdo_xfrm_state_add(&wan, &m, &ea) == 0);
        sa = (struct fdo_xfrm_sa *)(uintptr_t)m.xso.offload_handle;
        assert(sa->in_steered == on && last_params.inner_any == on);
        assert(sa->inner_family == (on ? 0 : AF_INET));
        m.if_id = 5;		/* a VTI stays on the CPUs in either case */
        m.id.spi = htonl(0x4000 + on);
        assert(fdo_xfrm_state_add(&wan, &m, &ea) == 0);
        sa = (struct fdo_xfrm_sa *)(uintptr_t)m.xso.offload_handle;
        assert(!sa->in_steered && !last_params.inner_any && sa->inner_family == AF_INET);
        m = xs[0];		/* an SA for one version is as before */
        m.id.spi = htonl(0x5000 + on);
        assert(fdo_xfrm_state_add(&wan, &m, &ea) == 0);
        sa = (struct fdo_xfrm_sa *)(uintptr_t)m.xso.offload_handle;
        assert(sa->in_steered && !last_params.inner_any && sa->inner_family == AF_INET);
    }}
    assert(!fdo_xfrm_esp_lock.held && !fdo_xfrm_lock.held);
    return 0;
}}
"""
    build_and_run(tmp_path, harness)


def test_w1_6d_outer_v6_no_oh_frag_and_mtu_caps(tmp_path):
    """W1-6d: GEC 0x80FF0B00U, FDO_FAM_V6 gate, outer-v6 no O/H 0x05 frag, and -20B MTU cap."""
    xfrm_src = XFRM.read_text()
    hw_src = (XFRM.parent / "fdo_hw.c").read_text()
    flow_src = (XFRM.parent / "fdo_flow_offload.c").read_text()

    assert "0x80FF0B00U" in hw_src
    assert "0x80FF0B00U" in xfrm_src
    m_hw_ensure = re.search(r"^int fdo_hw_g4_esp_ensure\(.*?^\}\n", hw_src, re.MULTILINE | re.DOTALL)
    assert m_hw_ensure and "(FDO_FAM_V4 | FDO_FAM_V6)" in m_hw_ensure.group(0)

    internal_h = (XFRM.parent / "include/fdo_internal.h").read_text()

    def grab(src, pattern):
        m = re.search(pattern, src, re.MULTILINE | re.DOTALL)
        assert m, f"missing pattern: {pattern}"
        return m.group(0)

    l3_defs = grab(internal_h, r"^#define FDO_FLOW_L3_IPV4\b.*?^#define FDO_FLOW_NH_IPV6\b[^\n]*\n")

    fn_key_g4 = grab(flow_src, r"^void fdo_fe_build_key_g4_udp\(.*?^\}\n")
    fn_key_dual = grab(flow_src, r"^void fdo_fe_build_key_dual\(.*?^\}\n")
    fn_addr_eq = grab(xfrm_src, r"^static bool fdo_xfrm_addr_eq\(.*?^\}\n")
    fn_addr_cp = grab(xfrm_src, r"^static void fdo_xfrm_addr_copy\(.*?^\}\n")
    fn_find = grab(xfrm_src, r"^static struct fdo_xfrm_sa \*fdo_xfrm_find\(.*?^\}\n")
    fn_is_v6 = grab(xfrm_src, r"^bool fdo_xfrm_out_is_v6\(.*?^\}\n")
    fn_max_in = grab(xfrm_src, r"^unsigned int fdo_xfrm_out_max_in_mtu\(.*?^\}\n")
    fn_build_natt = grab(xfrm_src, r"^static void fdo_xfrm_build_natt_key\(.*?^\}\n")
    fn_oh_find = grab(xfrm_src, r"^static struct fdo_xfrm_oh_natt_root \*\nfdo_xfrm_oh_natt_find_locked\(.*?^\}\n")
    fn_oh_prog = "".join(grab(xfrm_src, rf"^static {f}\(.*?^\}}\n") for f in (
        "void fdo_xfrm_oh_natt_settled_locked", "int fdo_xfrm_oh_natt_unprogram_locked",
        "int fdo_xfrm_oh_natt_program_root_locked"))
    fn_oh_add = grab(xfrm_src, r"^static int fdo_xfrm_oh_natt_add_locked\(.*?^\}\n")
    fn_oh_esp = grab(xfrm_src, r"^static int fdo_xfrm_oh_esp_program_locked\(.*?^\}\n")

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <arpa/inet.h>
#include <netinet/in.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint16_t __be16;
typedef uint32_t __be32;

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define rcu_access_pointer(p) (p)
#define GFP_KERNEL 0
#define VLAN_VID_MASK 0x0fff
{l3_defs}
#define FDO_FE_FAMILY_V4 0x40
#define FDO_FE_FAMILY_V6 0x60
#define FDO_FE_KEY_SIZE_DUAL 50
#define FDO_FE_KEY_SIZE_G4_UDP 49
#define FDO_FE_KEY_SIZE_G4_ESP 49
#define FDO_IPSEC_MIN_MTU 576U
#define FDO_IPSEC_MAX_IN_MTU 1778U
#define FDO_IPSEC_MAX_WAN_MTU 1902U
#define STEER_OH_PORT 0x05
#define FMAN_PCD_VLANF_OH_FRAG (1U << 6)
#define FMAN_PCD_FE_OWNER_FDO 1U
#define fdo_pr_warn(...) ((void)0)

struct udphdr {{ __be16 source, dest, len, check; }};
static inline void put_unaligned_be16(u16 val, void *p) {{
    u8 *b = p; b[0] = val >> 8; b[1] = val & 0xff;
}}

struct list_head {{ struct list_head *next, *prev; }};
static inline void INIT_LIST_HEAD(struct list_head *l) {{ l->next = l; l->prev = l; }}
#define LIST_HEAD(name) struct list_head name = {{ &(name), &(name) }}
static inline void list_add(struct list_head *n, struct list_head *h) {{
    struct list_head *first = h->next;
    n->next = first; n->prev = h; first->prev = n; h->next = n;
}}
static inline void list_del(struct list_head *e) {{
    e->prev->next = e->next; e->next->prev = e->prev;
}}
static inline void list_del_init(struct list_head *e) {{
    list_del(e); INIT_LIST_HEAD(e);
}}
#define list_for_each_entry_safe(pos, n, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member), \\
         n = container_of(pos->member.next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = n, n = container_of(n->member.next, typeof(*n), member))
#define list_for_each_entry(pos, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = container_of(pos->member.next, typeof(*pos), member))

struct mutex {{ int held; }};
#define DEFINE_MUTEX(name) struct mutex name = {{ 0 }}
static void mutex_lock(struct mutex *m) {{ assert(!m->held++); }}
static void mutex_unlock(struct mutex *m) {{ assert(!--m->held); }}
struct spinlock_s {{ int held; }};
#define DEFINE_SPINLOCK(name) struct spinlock_s name = {{ 0 }}
static void spin_lock_bh(struct spinlock_s *s) {{ assert(!s->held++); }}
static void spin_unlock_bh(struct spinlock_s *s) {{ assert(!--s->held); }}
static void *kzalloc(size_t sz, int gfp) {{ (void)gfp; return calloc(1, sz); }}
static void kfree(const void *p) {{ free((void *)p); }}
static int fdo_flow_xfrm_flush_outbound(void) {{ return 0; }}
static void msleep(unsigned int ms) {{ assert(ms == 20); }}
static void synchronize_net(void) {{ }}

struct fman {{ int dummy; }};
struct fman_pcd_fe_flow_action {{
    u8 table_idx, key[64], key_size;
    unsigned long enq_off;
    u32 rx_fqid;
    u16 egress_mtu;
    u8 vlan_flags;
    u32 flags;
    u64 owner_token;
}};
struct fdo_flow_key {{
    u8 l3_proto, l4_proto;
    u8 src_ip[16], dst_ip[16];
    __be16 sport, dport;
    u16 vlan_ingress_vid, pppoe_sid;
}};
struct fdo_xfrm_oh_natt_root {{
    struct list_head list, sas;
    u8 wan_port, family;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    __be16 sport, dport;
    u8 fe_key[FDO_FE_KEY_SIZE_DUAL];
    u64 fe_token;
    bool del_failed;
    u16 mtu;
    unsigned int refcnt;
}};
struct fdo_xfrm_sa {{
    struct list_head list, esp_list, oh_esp_list, oh_natt_node;
    u64 id;
    bool outer_v6, natt, out_esp_record_live, oh_release_deferred;
    u8 family, inner_family, wan_port, esp_class_idx, oh_esp_class_idx;
    u16 esp_oh, oh_esp_mtu;
    __be16 sport, dport;
    union {{ __be32 saddr; __be32 saddr6[4]; }};
    union {{ __be32 daddr; __be32 daddr6[4]; }};
    u64 esp_fe_token, oh_esp_fe_token;
    u8 esp_key[FDO_FE_KEY_SIZE_G4_ESP];
    struct fdo_xfrm_oh_natt_root *oh_natt_root;
    void *x, *sec, *dev;
}};
static void dev_put(void *d) {{ (void)d; }}

static LIST_HEAD(fdo_xfrm_sas);
static LIST_HEAD(fdo_xfrm_oh_esp_sas);
static LIST_HEAD(fdo_xfrm_oh_natt_roots);
static DEFINE_SPINLOCK(fdo_xfrm_lock);
static DEFINE_MUTEX(fdo_xfrm_esp_lock);
static struct {{
    u8 oh_esp_class_idx;
    struct {{ u32 tx_fqid; }} egress[0x12];
}} steer = {{ .oh_esp_class_idx = 2, .egress = {{ [0x10] = {{ .tx_fqid = 0x555 }} }} }};

static struct fman fake_fm;
static u64 next_token = 300;
static struct fman_pcd_fe_flow_action last_act;
static struct fman *fdo_hw_get_fman(void) {{ return &fake_fm; }}
static unsigned long fdo_hw_get_enq_fe_off(void) {{ return 0x54000UL; }}
static u64 fman_pcd_fe_alloc_token(void) {{ return ++next_token; }}
static int fman_pcd_fe_flow_add(struct fman *fm, u8 port, struct fman_pcd_fe_flow_action *a) {{
    (void)fm; (void)port; last_act = *a; return 0;
}}
static int fman_pcd_fe_flow_del_identified(struct fman *fm, u8 port, const u8 *k, u8 ks, u32 o, u64 t) {{
    (void)fm; (void)port; (void)k; (void)ks; (void)o; (void)t; return 0;
}}

{fn_key_g4}
{fn_key_dual}
{fn_addr_eq}
{fn_addr_cp}
{fn_find}
{fn_is_v6}
{fn_max_in}
{fn_build_natt}
{fn_oh_find}
{fn_oh_prog}
{fn_oh_add}
{fn_oh_esp}

int main(void) {{
    static const __be32 v6s[4] = {{ 0x00100120, 0, 0, 0x01000000 }};
    static const __be32 v6d[4] = {{ 0x00100120, 0, 0, 0x02000000 }};
    int dummy_x = 1;
    struct fdo_xfrm_sa sa4 = {{ .id = 1, .outer_v6 = false, .natt = false, .wan_port = 0x10, .out_esp_record_live = true }};
    struct fdo_xfrm_sa sa4_natt = {{ .id = 2, .outer_v6 = false, .natt = true, .wan_port = 0x10, .out_esp_record_live = true }};
    struct fdo_xfrm_sa sa6 = {{ .id = 3, .outer_v6 = true, .family = AF_INET6, .wan_port = 0x10, .out_esp_record_live = true }};
    struct fdo_xfrm_sa sa6_natt = {{
        .id = 4, .outer_v6 = true, .natt = true, .family = AF_INET6, .wan_port = 0x10,
        .sport = htons(4500), .dport = htons(14500), .x = &dummy_x,
    }};

    INIT_LIST_HEAD(&sa4.oh_esp_list); INIT_LIST_HEAD(&sa4.oh_natt_node);
    INIT_LIST_HEAD(&sa6.oh_esp_list); INIT_LIST_HEAD(&sa6.oh_natt_node);
    INIT_LIST_HEAD(&sa6_natt.oh_esp_list); INIT_LIST_HEAD(&sa6_natt.oh_natt_node);
    memcpy(sa6_natt.saddr6, v6s, 16);
    memcpy(sa6_natt.daddr6, v6d, 16);
    list_add(&sa4.list, &fdo_xfrm_sas);
    list_add(&sa4_natt.list, &fdo_xfrm_sas);
    list_add(&sa6.list, &fdo_xfrm_sas);
    list_add(&sa6_natt.list, &fdo_xfrm_sas);

    /* 1. fdo_xfrm_out_is_v6 & fdo_xfrm_out_max_in_mtu caps across all 4 variants */
    assert(!fdo_xfrm_out_is_v6(1) && !fdo_xfrm_out_is_v6(2));
    assert(fdo_xfrm_out_is_v6(3) && !fdo_xfrm_out_is_v6(4) && !fdo_xfrm_out_is_v6(999));
    assert(fdo_xfrm_out_max_in_mtu(1) == 1778U);
    assert(fdo_xfrm_out_max_in_mtu(2) == 1770U);
    assert(fdo_xfrm_out_max_in_mtu(3) == 1758U);
    assert(fdo_xfrm_out_max_in_mtu(4) == 0U);

    /* 2. Plain outer-v4 enables O/H 0x05 frag; outer-v6 clears egress_mtu & OH_FRAG (RFC 8200) */
    assert(fdo_xfrm_oh_esp_program_locked(&sa4, 1500, false) == 0);
    assert(last_act.egress_mtu == 1500 && last_act.vlan_flags == FMAN_PCD_VLANF_OH_FRAG);
    sa6.esp_key[0] = 0x99;
    assert(fdo_xfrm_oh_esp_program_locked(&sa6, 1500, false) == 0);
    assert(last_act.egress_mtu == 0 && last_act.vlan_flags == 0);

    /* 3. NAT-T outer-v6 clears egress_mtu & OH_FRAG and encodes FDO_FE_FAMILY_V6 key (50B) */
    assert(fdo_xfrm_oh_natt_add_locked(&sa6_natt, 1500) == 0);
    assert(last_act.table_idx == 0 && last_act.key_size == 50);
    assert(last_act.key[0] == FDO_FE_FAMILY_V6 && last_act.key[41] == IPPROTO_UDP);
    assert(last_act.egress_mtu == 0 && last_act.vlan_flags == 0);
    assert(fdo_xfrm_out_is_v6(4) && fdo_xfrm_out_max_in_mtu(4) == 1750U);

    return 0;
}}
"""
    build_and_run(tmp_path, harness)


def test_w1_6d_6in4_nh_family_neigh_encoding(tmp_path):
    """W1-6d (HIGH): 6in4 encodes nh_family=FDO_FLOW_NH_IPV4 (not 0 -> v6) & 4in6 encodes NH_IPV6."""
    internal_h = (XFRM.parent / "include/fdo_internal.h").read_text()
    flow_src = (XFRM.parent / "fdo_flow_offload.c").read_text()

    def grab(src, pattern):
        m = re.search(pattern, src, re.MULTILINE | re.DOTALL)
        assert m, f"missing pattern: {pattern}"
        return m.group(0)

    l3_defs = grab(internal_h, r"^#define FDO_FLOW_L3_IPV4\b.*?^#define FDO_FLOW_NH_IPV6\b[^\n]*\n")
    fn_nh_fam = grab(internal_h, r"^static inline u8 fdo_flow_key_nh_family\(.*?^\}\n")
    fn_follows = grab(internal_h, r"^static inline bool fdo_flow_key_follows_neigh\(.*?^\}\n")

    m_assign = re.search(
        r"is_v6\s*=\s*\(key\.l3_proto\s*==\s*FDO_FLOW_L3_IPV6\);\n"
        r"\s*nh_v6\s*=\s*is_v6;\n"
        r"\s*nh_family\s*=\s*key\.l3_proto;\n"
        r".*?"
        r"if\s*\(key\.xfrm_id\)\s*\{\n"
        r"([^\}]*)\}",
        flow_src,
        re.DOTALL,
    )
    assert m_assign, "missing key.xfrm_id nh_family block in fdo_flow_offload.c"
    xfrm_nh_block = m_assign.group(1)
    assert "FDO_FLOW_NH_IPV4" in xfrm_nh_block and "FDO_FLOW_NH_IPV6" in xfrm_nh_block

    harness = f"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;

{l3_defs}
#define FDO_VLANF_PPPOE_INSERT (1U << 2)

struct fdo_flow_key {{
    u8 l3_proto;
    u8 nh_family;
    u8 nh_ip[16];
    u8 dst_ip[16];
    u32 nh_ifindex;
    u32 vlan_edit_flags;
    u64 xfrm_id;
}};

{fn_nh_fam}
{fn_follows}

static bool fdo_xfrm_out_is_v6(u64 id) {{ return id == 11; }}

static struct fdo_flow_key build_offload_key(u8 inner_l3, u64 xfrm_id, int nh_if, const u8 *nh_ip, unsigned int len)
{{
    struct fdo_flow_key key;
    bool is_v6, nh_v6;
    u8 nh_family;

    memset(&key, 0, sizeof(key));
    key.l3_proto = inner_l3;
    key.xfrm_id = xfrm_id;
    key.nh_ifindex = (u32)nh_if;
    memcpy(key.nh_ip, nh_ip, len);
    is_v6 = (key.l3_proto == FDO_FLOW_L3_IPV6);
    nh_v6 = is_v6;
    nh_family = key.l3_proto;
    if (key.xfrm_id) {{
{xfrm_nh_block}
    }}
    assert(nh_family == fdo_flow_key_nh_family(&key));
    return key;
}}

int main(void)
{{
    static const u8 ip4[4] = {{ 192, 0, 2, 1 }};
    static const u8 ip6[16] = {{ 0x20, 0x01, 0x0d, 0xb8, [15] = 2 }};
    struct fdo_flow_key k_6in4 = build_offload_key(FDO_FLOW_L3_IPV6, 10, 7, ip4, 4);
    struct fdo_flow_key k_4in6 = build_offload_key(FDO_FLOW_L3_IPV4, 11, 7, ip6, 16);
    struct fdo_flow_key k_plain6 = build_offload_key(FDO_FLOW_L3_IPV6, 0, 7, ip6, 16);

    assert(FDO_FLOW_L3_IPV4 == 0 && FDO_FLOW_L3_IPV6 == 1);
    assert(FDO_FLOW_NH_IPV4 == 1 && FDO_FLOW_NH_IPV6 == 2);

    /* 6in4: inner v6, outer v4 -> nh_family MUST be FDO_FLOW_NH_IPV4 (1), NOT 0 */
    assert(k_6in4.nh_family == FDO_FLOW_NH_IPV4);
    assert(fdo_flow_key_nh_family(&k_6in4) == FDO_FLOW_L3_IPV4);
    assert(fdo_flow_key_follows_neigh(&k_6in4, 7, FDO_FLOW_L3_IPV4, 7, ip4, 4));
    assert(!fdo_flow_key_follows_neigh(&k_6in4, 7, FDO_FLOW_L3_IPV6, 7, ip4, 4));

    /* 4in6: inner v4, outer v6 -> nh_family MUST be FDO_FLOW_NH_IPV6 (2) */
    assert(k_4in6.nh_family == FDO_FLOW_NH_IPV6);
    assert(fdo_flow_key_nh_family(&k_4in6) == FDO_FLOW_L3_IPV6);
    assert(fdo_flow_key_follows_neigh(&k_4in6, 7, FDO_FLOW_L3_IPV6, 7, ip6, 16));
    assert(!fdo_flow_key_follows_neigh(&k_4in6, 7, FDO_FLOW_L3_IPV4, 7, ip6, 16));

    /* Plain IPv6 non-IPsec flow preserves nh_family == 0 -> fallback to l3_proto */
    assert(k_plain6.nh_family == 0 && fdo_flow_key_nh_family(&k_plain6) == FDO_FLOW_L3_IPV6);
    assert(fdo_flow_key_follows_neigh(&k_plain6, 7, FDO_FLOW_L3_IPV6, 7, ip6, 16));
    return 0;
}}
"""
    build_and_run(tmp_path, harness)


def test_w1_6d_patch_170_nf_flow_offload_ipsec_routes(tmp_path):
    """W1-6d: patch 170 FLOW_OFFLOAD_XMIT_XFRM resolves outer family & xfrm_dst_path()."""
    patch = (ROOT / "kernel/common/patches/fixes/170-nf-flow-offload-ipsec-routes.patch").read_text()
    assert "dst_xfrm(this_tuple->dst_cache)" in patch
    assert "dst_cache = x ? xfrm_dst_path(this_tuple->dst_cache) : NULL;" in patch
    assert "x->props.family == AF_INET6" in patch
    assert "(const void *)&x->id.daddr.in6" in patch
    assert "(const void *)&x->id.daddr.a4" in patch

    kernel_tree = os.environ.get("KERNEL_TREE")
    if kernel_tree:
        nf_src = (Path(kernel_tree) / "net/netfilter/nf_flow_table_offload.c").read_text()
        m_fn = re.search(r"^static int flow_offload_eth_dst\(.*?^\}\n", nf_src, re.MULTILINE | re.DOTALL)
        assert m_fn, "missing flow_offload_eth_dst in patched nf_flow_table_offload.c"
        m_case = re.search(
            r"(\tcase FLOW_OFFLOAD_XMIT_XFRM:\n.*?#endif\n)"
            r"\tcase FLOW_OFFLOAD_XMIT_NEIGH:.*?"
            r"(xfrm_neigh:\n\t\tn = dst_neigh_lookup\(dst_cache, daddr\);)",
            m_fn.group(0),
            re.DOTALL,
        )
        assert m_case, "missing FLOW_OFFLOAD_XMIT_XFRM block in patched nf_flow_table_offload.c"
        real_xfrm_block = m_case.group(1) + "\t" + m_case.group(2)
        switch_body = f"""
    switch (this_tuple->xmit_type) {{
{real_xfrm_block}
        break;
    default:
        return -EOPNOTSUPP;
    }}
    return n ? 0 : -1;
"""
    else:
        switch_body = """
    if (this_tuple->xmit_type == FLOW_OFFLOAD_XMIT_XFRM) {
        const struct xfrm_state *x = this_tuple->dst_cache ? dst_xfrm(this_tuple->dst_cache) : NULL;

        dst_cache = x ? xfrm_dst_path(this_tuple->dst_cache) : NULL;
        if (!x || !dst_cache)
            return -EOPNOTSUPP;
        daddr = x->props.family == AF_INET6 ? (const void *)&x->id.daddr.in6
                                            : (const void *)&x->id.daddr.a4;
        n = dst_neigh_lookup(dst_cache, daddr);
        return n ? 0 : -1;
    }
    return -EOPNOTSUPP;
"""

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <arpa/inet.h>
#include <netinet/in.h>

#define CONFIG_XFRM_OFFLOAD 1

enum {{ FLOW_OFFLOAD_XMIT_NEIGH = 0, FLOW_OFFLOAD_XMIT_XFRM = 1 }};
struct net_device {{ int ifindex; }};
struct neighbour {{ int dummy; }};
struct dst_entry {{ struct xfrm_state *xfrm; struct dst_entry *path; struct net_device *dev; }};
struct xfrm_state {{
    struct {{ uint16_t family; }} props;
    struct {{ union {{ uint32_t a4; struct in6_addr in6; }} daddr; }} id;
}};
struct flow_offload_tuple {{ int xmit_type; struct dst_entry *dst_cache; }};

static const struct xfrm_state *dst_xfrm(const struct dst_entry *d) {{ return d ? d->xfrm : NULL; }}
static struct dst_entry *xfrm_dst_path(struct dst_entry *d) {{ return d ? d->path : NULL; }}

static struct neighbour fake_neigh;
static struct dst_entry *last_neigh_dst;
static const void *last_neigh_daddr;
static struct neighbour *dst_neigh_lookup(struct dst_entry *dst, const void *daddr)
{{
    last_neigh_dst = dst;
    last_neigh_daddr = daddr;
    return &fake_neigh;
}}

static int resolve_xfrm_neigh(struct flow_offload_tuple *this_tuple)
{{
    struct dst_entry *dst_cache = NULL;
    const void *daddr = NULL;
    struct neighbour *n = NULL;
{switch_body}
}}

int main(void)
{{
    struct net_device wan = {{ 7 }};
    struct dst_entry outer = {{ .xfrm = NULL, .path = &outer, .dev = &wan }};
    struct xfrm_state x4 = {{ .props.family = AF_INET, .id.daddr.a4 = htonl(0xc0000202) }};
    struct xfrm_state x6 = {{ .props.family = AF_INET6 }};
    struct dst_entry bundle = {{ .xfrm = &x4, .path = &outer, .dev = &wan }};
    struct flow_offload_tuple t = {{ FLOW_OFFLOAD_XMIT_XFRM, &bundle }};

    inet_pton(AF_INET6, "2001:db8::2", &x6.id.daddr.in6);
    assert(resolve_xfrm_neigh(&t) == 0);
    assert(last_neigh_dst == &outer && last_neigh_daddr == &x4.id.daddr.a4);

    bundle.xfrm = &x6;
    assert(resolve_xfrm_neigh(&t) == 0);
    assert(last_neigh_dst == &outer && last_neigh_daddr == &x6.id.daddr.in6);

    bundle.xfrm = NULL;
    assert(resolve_xfrm_neigh(&t) == -EOPNOTSUPP);
    return 0;
}}
"""
    build_and_run(tmp_path, harness)


def test_w1_6e_esp_overhead_and_mtu_caps(tmp_path):
    """W1-6e: dynamic fdo_xfrm_esp_overhead() & fdo_xfrm_out_max_in_mtu() per-suite caps."""
    xfrm_src = XFRM.read_text()

    def grab(pattern):
        m = re.search(pattern, xfrm_src, re.MULTILINE | re.DOTALL)
        assert m, f"missing pattern: {pattern}"
        return m.group(0)

    fn_find = grab(r"^static struct fdo_xfrm_sa \*fdo_xfrm_find\(.*?^\}\n")
    fn_esp_oh = grab(r"^static u16 fdo_xfrm_esp_overhead\(.*?^\}\n")
    fn_max_in = grab(r"^unsigned int fdo_xfrm_out_max_in_mtu\(.*?^\}\n")

    harness = f"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint16_t __be16;
typedef uint32_t __be32;

#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define FDO_IPSEC_MAX_IN_MTU 1778U
#define FDO_IPSEC_MAX_WAN_MTU 1902U

struct udphdr {{ __be16 source, dest, len, check; }};
struct ip_esp_hdr {{ __be32 spi, seq_no; }};
struct caam_esp_params {{ const char *cipher; unsigned int icv_len; bool outer_v6, natt; }};

struct list_head {{ struct list_head *next, *prev; }};
#define LIST_HEAD(name) struct list_head name = {{ &(name), &(name) }}
static inline void list_add(struct list_head *n, struct list_head *h) {{
    struct list_head *first = h->next;
    n->next = first; n->prev = h; first->prev = n; h->next = n;
}}
#define list_for_each_entry(pos, head, member) \\
    for (pos = container_of((head)->next, typeof(*pos), member); \\
         &pos->member != (head); \\
         pos = container_of(pos->member.next, typeof(*pos), member))

struct spinlock_s {{ int held; }};
#define DEFINE_SPINLOCK(name) struct spinlock_s name = {{ 0 }}
static void spin_lock_bh(struct spinlock_s *s) {{ assert(!s->held++); }}
static void spin_unlock_bh(struct spinlock_s *s) {{ assert(!--s->held); }}

struct fdo_xfrm_sa {{
    struct list_head list;
    u64 id;
    bool outer_v6, natt, out_esp_record_live;
    u16 esp_oh;
}};

static LIST_HEAD(fdo_xfrm_sas);
static DEFINE_SPINLOCK(fdo_xfrm_lock);

{fn_find}
{fn_esp_oh}
{fn_max_in}

int main(void) {{
    static const struct {{
        const char *cipher;
        unsigned int icv;
        bool v6, natt;
        u16 want_oh;
    }} cases[] = {{
        {{ "rfc4106(gcm(aes))", 8,  false, false, 49 }},
        {{ "rfc4106(gcm(aes))", 12, false, false, 53 }},
        {{ "rfc4106(gcm(aes))", 16, false, false, 57 }},
        {{ "rfc4106(gcm(aes))", 16, false, true,  65 }},
        {{ "rfc4106(gcm(aes))", 16, true,  false, 77 }},
        {{ "rfc4106(gcm(aes))", 16, true,  true,  85 }},
        {{ "rfc4309(ccm(aes))", 16, false, false, 57 }},
        {{ "rfc3686(ctr(aes))", 16, false, false, 57 }},
        {{ "cbc(des3_ede)",     20, false, false, 65 }},
        {{ "cbc(aes)",          16, false, false, 77 }},
        {{ "cbc(aes)",          32, false, false, 93 }},
        {{ "cbc(aes)",          32, true,  true,  121 }},
    }};

    for (unsigned int i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {{
        struct caam_esp_params p = {{
            .cipher = cases[i].cipher, .icv_len = cases[i].icv,
            .outer_v6 = cases[i].v6, .natt = cases[i].natt,
        }};
        struct fdo_xfrm_sa sa = {{
            .id = 100U + i, .outer_v6 = cases[i].v6, .natt = cases[i].natt,
            .out_esp_record_live = true, .esp_oh = fdo_xfrm_esp_overhead(&p),
        }};

        assert(sa.esp_oh == cases[i].want_oh);
        list_add(&sa.list, &fdo_xfrm_sas);
        assert(fdo_xfrm_out_max_in_mtu(sa.id) == FDO_IPSEC_MAX_WAN_MTU - cases[i].want_oh);
    }}

    /* Fallback when sa->esp_oh == 0 preserves legacy FDO_IPSEC_MAX_IN_MTU subtraction. */
    struct fdo_xfrm_sa sa_fb = {{ .id = 1, .outer_v6 = true, .natt = true, .out_esp_record_live = true }};
    list_add(&sa_fb.list, &fdo_xfrm_sas);
    assert(fdo_xfrm_out_max_in_mtu(1) == 1750U);
    return 0;
}}
"""
    build_and_run(tmp_path, harness)


def test_w1_6f_sec_rate_policer_control_and_fe_wiring(tmp_path):
    """W1-6f: SEC packet-mode policer defaults, bounds, drop accumulator, devlink, & FE wiring."""
    hdr_src = (XFRM.parent / "include/fdo_internal.h").read_text()
    hw_src = (XFRM.parent / "fdo_hw.c").read_text()
    flow_src = (XFRM.parent / "fdo_flow_offload.c").read_text()

    for needle in (
        "#define FDO_SEC_PLCR_ID\t\t\t2U",
        "#define FDO_SEC_PLCR_DEFAULT_CIR\t740000U",
        "#define FDO_SEC_PLCR_DEFAULT_PIR\t1060000U",
        "#define FDO_SEC_PLCR_DEFAULT_CBS\t32U",
        "#define FDO_SEC_PLCR_DEFAULT_PBS\t64U",
        "#define FDO_SEC_PLCR_RATE_MIN\t\t1U",
        "#define FDO_SEC_PLCR_RATE_MAX\t\t14880952U",
        "#define FDO_SEC_PLCR_BURST_MIN\t\t1U",
        "#define FDO_SEC_PLCR_BURST_MAX\t\t2048U",
    ):
        assert needle in hdr_src, f"missing {needle!r} in fdo_internal.h"

    insert = re.search(r"^static int fdo_fe_flow_insert\([^;{]*\)\n\{.*?^}\n", flow_src, re.MULTILINE | re.DOTALL).group()
    assert "if (fdo_hw_sec_plcr_get(&sec_pp_no))" in insert
    assert "action.sec_police = true;" in insert
    assert "action.sec_plcr_pp_no = sec_pp_no;" in insert
    assert insert.index("if (key->xfrm_id)") < insert.index("action.sec_police = true;") < insert.index("if (key->in_xfrm_id)")

    m_sec = re.search(
        r"static bool fdo_sec_rate_enable = true;.*?^static void fdo_hw_sec_plcr_exit\(void\)\n\{.*?^\}\n",
        hw_src,
        re.MULTILINE | re.DOTALL,
    )
    assert m_sec, "missing W1-6f SEC policer section in fdo_hw.c"
    sec_code = m_sec.group(0)
    sec_code = re.sub(r"^(?:module_param_|MODULE_PARM_DESC).*?\n", "", sec_code, flags=re.MULTILINE)
    sec_code = re.sub(r"^#(?:if|else|endif).*\n", "", sec_code, flags=re.MULTILINE)

    m_defs = re.search(r"#define FDO_SEC_PLCR_ID.*?#define FDO_SEC_PLCR_BURST_MAX\s+\d+U", hdr_src, re.DOTALL)
    assert m_defs

    harness = f"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define NL_SET_ERR_MSG_MOD(ea, msg) ((void)(ea), (void)(msg))
#define fdo_pr_info(...) ((void)0)
#define fdo_pr_warn(...) ((void)0)
#define FMAN_PCD_PLCR_SEC_PROFILE_ID 254
#define FMAN_PCD_PLCR_POST_FE_NIA 0x26U

{m_defs.group(0)}

struct mutex {{ int held; }};
#define DEFINE_MUTEX(name) struct mutex name = {{ 0 }}
static void mutex_lock(struct mutex *m) {{ assert(!m->held++); }}
static void mutex_unlock(struct mutex *m) {{ assert(!--m->held); }}
static void lockdep_assert_held(struct mutex *m) {{ assert(m->held > 0); }}

struct device {{ int dummy; }};
struct fman_pcd {{ int dummy; }};
struct fman {{ struct device dev; struct fman_pcd pcd; }};
struct fdo_hw_pcd {{ struct fman *fman; }};
struct netlink_ext_ack {{ int dummy; }};
struct kernel_param {{ void *arg; }};
struct kernel_param_ops {{
    int (*set)(const char *val, const struct kernel_param *kp);
    int (*get)(char *buf, const struct kernel_param *kp);
}};
struct fman_pcd_plcr_hw_profile {{
    bool trtcm, color_aware, drop_yellow, pkt_mode, no_pmr;
    u32 next_nia, cbs_bytes, pbs_bytes;
    u64 cir_bps, pir_bps;
}};
struct devlink_trap_policer {{
    u32 id;
    u64 init_rate, init_burst, max_rate, min_rate, max_burst, min_burst;
}};
#define DEVLINK_TRAP_POLICER(_id, _ir, _ib, _xr, _nr, _xb, _nb) \\
    {{ .id = (_id), .init_rate = (_ir), .init_burst = (_ib), \\
       .max_rate = (_xr), .min_rate = (_nr), .max_burst = (_xb), .min_burst = (_nb) }}
struct devlink;
struct devlink_ops {{
    int (*trap_policer_set)(struct devlink *, const struct devlink_trap_policer *, u64, u64, struct netlink_ext_ack *);
    int (*trap_policer_counter_get)(struct devlink *, const struct devlink_trap_policer *, u64 *);
}};
struct devlink {{ const struct devlink_ops *ops; int registered; }};
#pragma GCC diagnostic ignored "-Wunused-const-variable"

static struct fman fake_fm;
static struct fdo_hw_pcd fake_pcd = {{ .fman = &fake_fm }};
static bool sim_ready = true;
static struct fman_pcd_plcr_hw_profile last_hw;
static u8 last_port_id, last_profile_id;
static int install_calls, destroy_calls, flush_out_calls, dl_reg, dl_unreg;
static u32 sim_g, sim_y, sim_r;

static struct fdo_hw_pcd *fdo_hw_pcd_get(void) {{ return &fake_pcd; }}
static struct fman_pcd *fman_get_pcd(struct fman *f) {{ return &f->pcd; }}
static struct device *fman_get_dev(struct fman *f) {{ return &f->dev; }}
static bool fdo_hw_is_ready(void) {{ return sim_ready; }}
static int fdo_flow_xfrm_flush_outbound(void) {{ flush_out_calls++; return 0; }}
static int param_set_bool(const char *val, const struct kernel_param *kp) {{
    bool *b = kp->arg;
    if (val[0] == '1' || val[0] == 'y' || val[0] == 'Y') {{ *b = true; return 0; }}
    if (val[0] == '0' || val[0] == 'n' || val[0] == 'N') {{ *b = false; return 0; }}
    return -EINVAL;
}}
static int param_get_bool(char *buf, const struct kernel_param *kp) {{ (void)buf; (void)kp; return 0; }}
static int fman_pcd_plcr_install(struct fman_pcd *pcd, u8 port_id, u8 profile_id,
                                 const struct fman_pcd_plcr_hw_profile *hw) {{
    (void)pcd;
    last_port_id = port_id;
    last_profile_id = profile_id;
    last_hw = *hw;
    sim_r = 0; /* new profile starts with 0 HW counter */
    install_calls++;
    return 0;
}}
static void fman_pcd_plcr_destroy(struct fman_pcd *pcd, u8 port_id, u8 profile_id) {{
    (void)pcd; (void)port_id; (void)profile_id;
    destroy_calls++;
}}
static int fman_pcd_plcr_read_counters(struct fman_pcd *pcd, u8 port_id, u8 profile_id,
                                       u32 *g, u32 *y, u32 *r) {{
    (void)pcd; (void)port_id; (void)profile_id;
    if (g) *g = sim_g;
    if (y) *y = sim_y;
    if (r) *r = sim_r;
    return 0;
}}
static struct devlink *devlink_alloc(const struct devlink_ops *ops, size_t sz, struct device *dev) {{
    (void)sz; (void)dev;
    struct devlink *dl = calloc(1, sizeof(*dl));
    dl->ops = ops;
    return dl;
}}
static void devlink_free(struct devlink *dl) {{ free(dl); }}
static void devl_lock(struct devlink *dl) {{ (void)dl; }}
static void devl_unlock(struct devlink *dl) {{ (void)dl; }}
static int devl_trap_policers_register(struct devlink *dl, const struct devlink_trap_policer *p, unsigned int n) {{
    (void)dl; (void)p; (void)n; dl_reg++; return 0;
}}
static void devl_trap_policers_unregister(struct devlink *dl, const struct devlink_trap_policer *p, unsigned int n) {{
    (void)dl; (void)p; (void)n; dl_unreg++;
}}
static void devlink_register(struct devlink *dl) {{ dl->registered = 1; }}
static void devlink_unregister(struct devlink *dl) {{ dl->registered = 0; }}

{sec_code}

int main(void) {{
    u8 pp = 0;
    struct netlink_ext_ack ea = {{ 0 }};

    /* 1. Init installs defaults (740000/1060000/32/64), pkt_mode + no_pmr on slot 254, devlink id 2. */
    assert(!fdo_hw_sec_plcr_get(&pp));
    fdo_hw_sec_plcr_init();
    assert(install_calls == 1 && dl_reg == 1);
    assert(last_port_id == 0 && last_profile_id == 254);
    assert(last_hw.trtcm && !last_hw.color_aware && !last_hw.drop_yellow);
    assert(last_hw.pkt_mode && last_hw.no_pmr && last_hw.next_nia == 0x26U);
    assert(last_hw.cir_bps == 740000 && last_hw.pir_bps == 1060000);
    assert(last_hw.cbs_bytes == 32 && last_hw.pbs_bytes == 64);
    assert(fdo_sec_plcr.dl_policer.id == 2);
    assert(fdo_sec_plcr.dl_policer.init_rate == 1060000 && fdo_sec_plcr.dl_policer.init_burst == 64);
    assert(fdo_hw_sec_plcr_get(&pp) && pp == 254);

    /* 2. Boundary checks reject invalid rates/bursts without touching HW. */
    assert(fdo_hw_sec_plcr_set(0, 1000, 32, 64) == -EINVAL);
    assert(fdo_hw_sec_plcr_set(1000, 999, 32, 64) == -EINVAL);
    assert(fdo_hw_sec_plcr_set(14880953U, 14880953U, 32, 64) == -EINVAL);
    assert(fdo_hw_sec_plcr_set(1000, 1000, 0, 64) == -EINVAL);
    assert(fdo_hw_sec_plcr_set(1000, 1000, 2049U, 64) == -EINVAL);
    assert(fdo_hw_sec_plcr_set(1000, 1000, 32, 2049U) == -EINVAL);
    assert(install_calls == 1);

    /* 3. Drop counter preserves cumulative drops across devlink/set reinstall. */
    sim_g = 500; sim_y = 20; sim_r = 15;
    u32 g = 0, y = 0, r = 0; u64 drops = 0;
    assert(fdo_hw_sec_plcr_get_stats(&g, &y, &r, &drops) == 0);
    assert(g == 500 && y == 20 && r == 15 && drops == 15);
    sim_r = 25; /* +10 before rate change resets HW counter to 0 */
    assert(fdo_devlink_policer_set(fdo_sec_plcr.devlink, &fdo_sec_plcr.dl_policer, 50000, 16, &ea) == 0);
    assert(install_calls == 2 && last_hw.cir_bps == 50000 && last_hw.pir_bps == 50000);
    assert(last_hw.cbs_bytes == 16 && last_hw.pbs_bytes == 16);
    sim_r = 4;
    drops = 0;
    assert(fdo_devlink_policer_counter_get(fdo_sec_plcr.devlink, &fdo_sec_plcr.dl_policer, &drops) == 0);
    assert(drops == 29);

    /* Wrong policer id or out-of-range devlink params refused. */
    struct devlink_trap_policer bad_p = {{ .id = 1 }};
    assert(fdo_devlink_policer_set(fdo_sec_plcr.devlink, &bad_p, 1000, 16, &ea) == -EINVAL);
    assert(fdo_devlink_policer_set(fdo_sec_plcr.devlink, &fdo_sec_plcr.dl_policer, 0, 16, &ea) == -EINVAL);
    assert(fdo_devlink_policer_set(fdo_sec_plcr.devlink, &fdo_sec_plcr.dl_policer, 1000, 2049, &ea) == -EINVAL);

    /* 4. Runtime sec_rate toggle flushes outbound flows only on state change. */
    struct kernel_param kp = {{ .arg = &fdo_sec_rate_enable }};
    assert(fdo_sec_rate_enable_set("0", &kp) == 0 && !fdo_hw_sec_plcr_get(&pp) && flush_out_calls == 1);
    assert(fdo_sec_rate_enable_set("0", &kp) == 0 && flush_out_calls == 1);
    assert(fdo_sec_rate_enable_set("1", &kp) == 0 && fdo_hw_sec_plcr_get(&pp) && pp == 254 && flush_out_calls == 2);

    /* 5. Clean teardown. */
    fdo_hw_sec_plcr_exit();
    assert(destroy_calls == 1 && dl_unreg == 1 && !fdo_hw_sec_plcr_get(&pp));
    assert(!fdo_sec_plcr_lock.held);
    return 0;
}}
"""
    build_and_run(tmp_path, harness)
