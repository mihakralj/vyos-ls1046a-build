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
#define ETH_ALEN 6
#define ETH_HLEN 14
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
static u16 ip_fast_csum(const void *d, unsigned int ihl)
{ const u16 *w = d; u32 s = 0; for (unsigned int i = 0; i < ihl * 2; i++) s += w[i];
  s = (s & 0xffff) + (s >> 16); return ~(s + (s >> 16)); }
struct caam_esp_params { bool encap; const char *cipher; const u8 *key; unsigned int key_len; const char *auth;
  const u8 *auth_key; unsigned int auth_key_len, icv_len; __be32 spi, saddr, daddr; bool copy_df;
  u32 last_seq; unsigned int replay_window; u32 out_fqid; u8 bpid; u16 buf_size, vlan_tag; };
#define CAAM_ESP_HEADROOM 128
"""

ESP_HARNESS = r"""
#define W(i) be32toh(d[i])
#define AUTH_DMA 0x812345670ull
static void common(const u32 *d, int pdb_words, int key_words, bool hmac, int split_len, u32 op, bool eth, u16 vlan_tag)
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
		assert(W(at + 1) == (0x18000000u | 3u << 25 | 0x3a << 16 | 2));
		assert(W(at + 2) == (CMD_LOAD | LDST_IMM | LDST_CLASS_DECO | (0x39 << 16) | (4 << 8) | 4));
		assert(W(at + 3) == (0x81000000u | vlan_tag));
		assert(W(at + 4) == 0xa1001001);	/* wait for seq loads, RM 7.10 */
		assert(W(at + 5) == (0x78000000 | 1 << 24 | 4 << 20 | 2 << 16 | 18));
		assert(W(at + 6) == (0x68000000 | 0x30 << 16 | 18));
		at += 7;
	} else if (eth) {	/* RM tables 7-18, 7-30 and 7-47: 14 bytes to Math 0, on to the output FIFO, to the output */
		assert(W(at) == (0x18000000u | 3u << 25 | 0x38 << 16 | 14));
		assert(W(at + 1) == 0xa1001001);	/* wait for that load, RM 7.10 */
		assert(W(at + 2) == (0x78000000 | 1 << 24 | 4 << 20 | 2 << 16 | 14));
		assert(W(at + 3) == (0x68000000 | 0x30 << 16 | 14));
		at += 4;
	}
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


JOB_SHIM = r"""
#include <stdlib.h>
typedef unsigned int gfp_t;
#define EXPORT_SYMBOL_GPL(x)
#define GFP_ATOMIC 0
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define DMA_BIDIRECTIONAL 0
#define CHECKSUM_NONE 0
#define SKB_DATA_ALIGN(x) ALIGN(x, 64)
#define JRSTA_SSRC_MASK 0xf0000000
#define JRSTA_SSRC_CCB_ERROR 0x20000000
#define JRSTA_CCBERR_ERRID_MASK 0xff
#define JRSTA_CCBERR_ERRID_ICVCHK 0x0a
struct ip_esp_hdr { u32 spi, seq_no; };
struct ipv6hdr { u32 flow; u16 payload_len; u8 nexthdr, hop_limit, addr[32]; };
struct sk_buff { u8 *head, *data, *end, *net, *mac, *trans; unsigned int len; int ip_summed; };
static int skb_network_offset(const struct sk_buff *s) { return s->net - s->data; }
static u8 *skb_network_header(const struct sk_buff *s) { return s->net; }
static u8 *skb_mac_header(const struct sk_buff *s) { return s->mac; }
static struct iphdr *ip_hdr(const struct sk_buff *s) { return (void *)s->net; }
static int skb_headroom(const struct sk_buff *s) { return s->data - s->head; }
static int skb_tailroom(const struct sk_buff *s) { return s->end - s->data - s->len; }
static void __skb_put(struct sk_buff *s, unsigned int n) { s->len += n; assert(s->data + s->len <= s->end); }
static void __skb_push(struct sk_buff *s, unsigned int n) { s->data -= n; s->len += n; assert(s->data >= s->head); }
static void __skb_pull(struct sk_buff *s, unsigned int n) { assert(n <= s->len); s->data += n; s->len -= n; }
static void __skb_trim(struct sk_buff *s, unsigned int n) { assert(n <= s->len); s->len = n; }
static void skb_reset_transport_header(struct sk_buff *s) { s->trans = s->data; }
static int skb_linearize_cow(struct sk_buff *s) { (void)s; return 0; }
static int expanded;
static int pskb_expand_head(struct sk_buff *s, int h, int t, gfp_t g) { (void)t; (void)g; expanded++; assert(h >= 14); s->head -= h; return 0; }
static void *skb_to_full_sk(struct sk_buff *s) { (void)s; return NULL; }
static void local_bh_disable(void) {} static void local_bh_enable(void) {}
struct qm_sg_entry { u64 a; u32 len; bool last; };
static void dma_to_qm_sg_one(struct qm_sg_entry *e, u64 a, u32 l, u16 o) { *e = (struct qm_sg_entry){ a + o, l, false }; }
static void dma_to_qm_sg_one_last(struct qm_sg_entry *e, u64 a, u32 l, u16 o) { *e = (struct qm_sg_entry){ a + o, l, true }; }
struct device; struct caam_drv_req; struct caam_drv_ctx { struct device *qidev; };
struct caam_drv_req { struct qm_sg_entry fd_sgt[2]; struct caam_drv_ctx *drv_ctx; void (*cbk)(struct caam_drv_req *, u32); };
struct caam_esp_sa { bool eth; u16 vlan_tag; u8 iv_len, block_len, icv_len; struct caam_drv_ctx qi; };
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
	if (sa.eth && sa.vlan_tag) {	/* decap with 18B L2+VLAN shim written BEFORE outer IP+ESP read */
		u8 l2[14];
		assert(!encrypting && out + 4 == in);
		memcpy(l2, in, 14);
		memcpy(out, l2, 12);
		out[12] = 0x81; out[13] = 0x00; out[14] = sa.vlan_tag >> 8; out[15] = sa.vlan_tag & 0xff;
		out[16] = l2[12]; out[17] = l2[13];
		out += 18; in += 14; out_len -= 18; in_len -= 14;
	} else if (sa.eth) {	/* copied before the rest of the output is written */
		assert(encrypting && out + 28 + sa.iv_len == in);
		memmove(out, in, 14);
		out += 14; in += 14; out_len -= 14; in_len -= 14;
	}
	if (encrypting) {
		pad = -(in_len + 2) & (sa.block_len - 1);
		assert(out_len == 28u + sa.iv_len + in_len + pad + 2 + sa.icv_len);
		memset(out, 0xee, 28 + sa.iv_len);		/* its own idea of the outer header */
		*(u16 *)(out + 2) = htobe16(out_len);
		for (n = 28 + sa.iv_len, i = 0; i < in_len; i++)
			out[n++] = in[i] ^ 0x5a;
		for (i = 1; i <= pad; i++)
			out[n++] = i ^ 0x5a;
		out[n++] = pad ^ 0x5a;
		/* RM table 9-26: override, 20 bytes of outer header, next header */
		assert(cmd == (in_v6 ? 0x80140029 : 0));
		out[n++] = (cmd ? cmd & 0xff : 4) ^ 0x5a;
		memset(out + n, 0xcc, sa.icv_len);
	} else {
		assert(in[0] == 0x45 && in_len == ntohs(((struct iphdr *)in)->tot_len));
		if (sa.eth && sa.vlan_tag)
			assert(out == in && out + out_len <= in + in_len);
		else
			assert(out == in + 28 + sa.iv_len && out + out_len <= in + in_len);
		in += 28 + sa.iv_len;
		in_len -= 28 + sa.iv_len + sa.icv_len;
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

	for (unsigned int eth = 0; eth < 2; eth++)
	for (unsigned int v6 = 0; v6 < 2; v6++)
	for (unsigned int k = 0; k < ARRAY_SIZE(kinds); k++)
	for (unsigned int len = v6 ? 40 : 20; len <= 1400; len++) {
		unsigned int hlen = 28 + kinds[k][0], tail;
		struct sk_buff s = { .head = room + 64 };
		struct iphdr *ip = (void *)orig, outer = { .version = 4, .ihl = 5, .tos = 0x2e, .ttl = 33, .id = 77 };

		sa.iv_len = kinds[k][0]; sa.block_len = kinds[k][1]; sa.icv_len = kinds[k][2];
		for (unsigned int i = 0; i < len; i++) orig[i] = i * 7 + len;
		ip->version = 4; ip->ihl = 5; ip->tot_len = htons(len);
		in_v6 = v6;
		if (v6) { ip->version = 6; ((struct ipv6hdr *)orig)->payload_len = htons(len - 40); }
		tail = (-(len + 2) & (sa.block_len - 1)) + 2 + sa.icv_len;
		memset(room, 0xa5, sizeof(room));
		/* exactly the room XFRM reserves: a byte more overwrites a guard byte */
		s.net = s.head; s.data = s.net + hlen; s.mac = s.net + 9; s.len = len; s.end = s.data + len + tail;
		memcpy(s.net, &outer, 20);
		memcpy(s.data, orig, len);
		encrypting = true; sec_status = 0; sa.eth = eth; sa.vlan_tag = 0; expanded = 0;
		assert(caam_esp_output(&sa, &s) == -EINPROGRESS && out_skb == &s && !result);
		outer.protocol = 50;
		assert(s.data == s.net && s.len == hlen + len + tail && !memcmp(s.net, &outer, 20));	/* XFRM's header is back */
		assert(expanded == eth);				/* XFRM's room does not include those 14 bytes */
		for (int i = 0; i < 64; i++) assert((room[i] == 0xa5 || (eth && i >= 50)) && s.end[i] == 0xa5);
		memset(room, 0xa5, 64);

		ip_hdr(&s)->tot_len = htons(s.len);			/* ip_local_out(), ip_rcv() */
		outer = *ip_hdr(&s);
		if (eth) {
			static const u8 mac[14] = { 0xde, 0xad, 0xbe, 0xef, 0x00, 0x01,
						    0x02, 0x53, 0x00, 0x12, 0x34, 0x56, 0x08, 0x00 };
			s.head = room + 64; expanded = 0;
			memcpy(s.net - 14, mac, 14);
			__skb_pull(&s, 20);
			encrypting = false; sa.eth = true; sa.vlan_tag = 42;
			assert(caam_esp_input(&sa, &s) == -EINPROGRESS && in_skb == &s && result == (v6 ? 41 : 4));
			assert(expanded == 1 && s.data == s.net && s.len == len && s.trans == s.data);
			assert(!memcmp(s.data, orig, len) && !memcmp(s.net - 14, mac, 14));
			for (int i = 0; i < 46; i++) assert(room[i] == 0xa5);
			assert(s.end[0] == 0xa5);
			sa.eth = false; sa.vlan_tag = 0;
		} else {
			sa.eth = false; sa.vlan_tag = 0;
			__skb_pull(&s, 20);
			encrypting = false;
			assert(caam_esp_input(&sa, &s) == -EINPROGRESS && in_skb == &s && result == (v6 ? 41 : 4));
			assert(s.len == len && s.trans == s.data && !memcmp(s.data, orig, len) && !memcmp(s.net, &outer, 20));
			for (int i = 0; i < 64; i++) assert(room[i] == 0xa5 && s.end[i] == 0xa5);
		}
		assert(!jobs && !mapped);
	}
	{
		struct sk_buff s = { .head = room, .end = room + 2048, .net = room + 100, .data = room + 136, .mac = room + 109, .len = 100 }, t;
		struct iphdr *ip = (void *)s.data;

		sa.iv_len = 8; sa.block_len = 4; sa.icv_len = 16; encrypting = true; in_v6 = false;
		memset(room, 0, sizeof(room));
		ip->version = 4; ip->ihl = 5; ip->tot_len = htons(100);
		t = s; sec_status = 0x50000008; assert(caam_esp_output(&sa, &t) == -EINPROGRESS && result == -EIO);
		memset(room, 0, sizeof(room)); sec_status = 0;
		ip->version = 5; ip->ihl = 5; ip->tot_len = htons(100); t = s; assert(caam_esp_output(&sa, &t) == -EINVAL);
		ip->version = 6; ((struct ipv6hdr *)ip)->payload_len = htons(61); t = s; assert(caam_esp_output(&sa, &t) == -EINVAL);
		memset(ip, 0, 40); ip->version = 4; ip->ihl = 5; ip->tot_len = htons(99); t = s; assert(caam_esp_output(&sa, &t) == -EINVAL);
		ip->tot_len = htons(100); t = s; t.net++; assert(caam_esp_output(&sa, &t) == -EINVAL);
		fail_enqueue = 1; t = s; assert(caam_esp_output(&sa, &t) == -EAGAIN); fail_enqueue = 0;
		t = s; t.net = t.data - 24; assert(caam_esp_input(&sa, &t) == -EINVAL);		/* IP options */
		t = s; t.net = t.data - 20; t.len = 53; assert(caam_esp_input(&sa, &t) == -EINVAL);	/* too short */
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
			job->has_mac = true; memcpy(job->mac, mac18, 18); job->iph = saved_outer;
			esp_input_job_done(&job->req, 0x2000000a);
			assert(result == -EBADMSG && !memcmp(s.net - 18, mac18, 18) && !memcmp(s.net, &saved_outer, 20));
		}
	}
	return 0;
}
"""


def job_harness(source):
    struct = re.search(r"^struct esp_job \{.*?^};\n", source, re.M | re.S).group()
    code = source[source.index("static struct sk_buff *esp_job_done("):]
    word = "".join(re.findall(r"^#define ESP_DPOVRD.*\n", source, re.M))
    quiet = "".join(f'#pragma GCC diagnostic ignored "-Wunused-{x}"\n' for x in ("function", "variable"))
    return quiet + ESP_SHIM + JOB_SHIM + word + struct + code + JOB_HARNESS


def test_packets_from_a_cpu_stay_inside_their_buffer(tmp_path):
    build_and_run(tmp_path, job_harness(ESP.read_text()))


@pytest.mark.parametrize("old,new", [
    ("*ip_hdr(skb) = job.iph;", ";"),
    ("ALIGN(skb->len + 2, sa->block_len)", "ALIGN(skb->len + 1, sa->block_len)"),
    ("len < ip->ihl * 4 || len > room ? 0 : len", "len"),
    ("return len > room ? 0 : len;", "return len;"),
    ("ESP_DPOVRD | sizeof(struct iphdr) <<", "ESP_DPOVRD | 0 <<"),
    ("job->out_len = skb->len - hlen - sa->icv_len;", "job->out_len = skb->len;"),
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
#include <linux/xfrm.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
enum { XFRM_DEV_OFFLOAD_IN = 1, XFRM_DEV_OFFLOAD_OUT, XFRM_DEV_OFFLOAD_FWD };
enum { XFRM_DEV_OFFLOAD_UNSPECIFIED, XFRM_DEV_OFFLOAD_CRYPTO, XFRM_DEV_OFFLOAD_PACKET };
#define XFRM_DEV_OFFLOAD_FLAG_ACQ 1
struct caam_esp_params { bool encap; const char *cipher; const u8 *key; unsigned int key_len; const char *auth;
  const u8 *auth_key; unsigned int auth_key_len, icv_len; __be32 spi, saddr, daddr; bool copy_df;
  u32 last_seq; unsigned int replay_window; u32 out_fqid; u8 bpid; u16 buf_size, vlan_tag; };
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
	struct xfrm_algo ctr = { "rfc3686(ctr(aes))", 288 };
	struct xfrm_algo_auth other_auth = { "hmac(sha384)", 384, 128 };
	struct xfrm_algo_auth short_icv = { "hmac(sha256)", 256, 96 };
	struct xfrm_replay_state_esn esn = { .oseq = 7, .seq = 9, .replay_window = 128 };
	struct caam_esp_params p;
	struct xfrm_state in, out = {
		.id = { .proto = IPPROTO_ESP, .spi = htonl(0x1000), .daddr.a4 = inet_addr("192.0.2.2") },
		.props = { .mode = XFRM_MODE_TUNNEL, .family = AF_INET, .flags = XFRM_STATE_AF_UNSPEC,
			   .replay_window = 32, .saddr.a4 = inet_addr("192.0.2.1") },
		.ealg = &enc.a, .aalg = &auth.a, .replay = { .oseq = 3, .seq = 5 }, .if_id = 4, .inner_mode.family = AF_INET,
		.xso = { XFRM_DEV_OFFLOAD_OUT, XFRM_DEV_OFFLOAD_PACKET } };

	assert(!ask_xfrm_params(&out, &p));
	assert(!strcmp(p.cipher, "cbc(aes)") && !strcmp(p.auth, "hmac(sha256)") && p.icv_len == 16);
	assert(p.encap && p.key == (u8 *)enc.a.alg_key && p.key_len == 32 && p.spi == htonl(0x1000) && p.copy_df);
	assert(p.saddr == inet_addr("192.0.2.1") && p.daddr == inet_addr("192.0.2.2"));
	assert(p.auth_key == (u8 *)auth.a.alg_key && p.auth_key_len == 32);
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
	REFUSE(out, inner_mode.family = AF_INET6); REFUSE(out, ealg = NULL);
	for (int bit = 1; bit < 256; bit <<= 1)
		if (bit != XFRM_STATE_NOPMTUDISC && bit != XFRM_STATE_AF_UNSPEC)
			REFUSE(out, props.flags |= bit);
	REFUSE(out, props.extra_flags = XFRM_SA_XFLAG_OSEQ_MAY_WRAP); REFUSE(out, encap = &p); REFUSE(out, calg = &p);
	REFUSE(out, coaddr = &p); REFUSE(out, tfcpad = 1); REFUSE(out, security = &p); REFUSE(out, mark.m = 1);
	REFUSE(out, props.smark.m = 1);
	in.if_id = 4; assert(!ask_xfrm_params(&in, &p)); in.if_id = 0;	/* VTI */
	REFUSE(out, aalg = NULL);	/* encryption without authentication */
	REFUSE(out, aalg = &short_icv);
	REFUSE(out, aalg = &other_auth);
	REFUSE(out, ealg = &ctr);
	/* AES-128-GCM-16 passed W1-1g and is admitted; other AEADs stay refused. */
	out.aead = &gcm128.a; out.ealg = NULL; out.aalg = NULL;
	assert(!ask_xfrm_params(&out, &p));
	assert(!strcmp(p.cipher, "rfc4106(gcm(aes))") && p.key == (u8 *)gcm128.a.alg_key);
	assert(p.key_len == 20 && p.icv_len == 16 && !p.auth && !p.auth_key && !p.auth_key_len);
	in.aead = &gcm128.a; in.ealg = NULL; in.aalg = NULL;
	assert(!ask_xfrm_params(&in, &p) && !p.encap && p.key_len == 20 && p.icv_len == 16 && !p.auth);
	REFUSE(out, aead = &alg.a);		/* AES-256-GCM still refused */
	REFUSE(out, aead = &gcm192.a);		/* AES-192-GCM still refused */
	REFUSE(out, aead = &gcm128_icv12.a);	/* 12-byte ICV still refused */
	REFUSE(out, aead = &ccm128.a);		/* CCM waits for its own gate */
	REFUSE(out, aead = &gmac128.a);		/* GMAC refused */
	REFUSE(out, ealg = &enc.a);		/* aead + ealg refused */
	REFUSE(out, aalg = &auth.a);		/* aead + aalg refused */
	return 0;
}
"""


def test_xfrm_states_the_sec_cannot_run_are_refused(tmp_path):
    function = re.search(r"^int ask_xfrm_params\(.*?^}\n", XFRM.read_text(), re.M | re.S).group()
    (tmp_path / "params.h").write_text(function)
    build_and_run(tmp_path, XFRM_HARNESS)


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
#define VLAN_HLEN 4
#define CAAM_ESP_HEADROOM 128
#define STEER_BUF_SIZE 2048
#define ASK_FE_KEY_SIZE_G4_ESP 49
#define READ_ONCE(x) (x)
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
#define rcu_dereference(p) (p)
#define rcu_dereference_protected(p, c) ((void)(c), (p))
#define lockdep_is_held(l) ((void)(l), 1)
static int ask_xfrm_lock;
#define spin_lock_bh(l) ((void)0)
#define spin_unlock_bh(l) ((void)0)
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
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
struct xfrm_state {
	struct { int type, dir; struct net_device *dev; unsigned long offload_handle; } xso;
	struct { u8 state; } km;
	struct refcount_struct refcnt;
	struct { __be32 spi; union { __be32 a4; } daddr; } id;
	struct { union { __be32 a4; } saddr; } props;
	u32 tag_match_dst;
};
static void xfrm_state_put(struct xfrm_state *x) { x->refcnt.refs--; }
struct dst_entry { struct xfrm_state *xfrm; struct dst_entry *child, *path; struct net_device *dev; };
struct rtable { struct dst_entry dst; int rt_gw_family; };
struct flow_offload_tuple {
	int xmit_type, l3proto, iifidx;
	struct dst_entry *dst_cache;
	int l4proto;
	struct in_addr src_v4, dst_v4;
	__be16 src_port, dst_port;
};
struct flowi {
	struct {
		struct {
			__be32 saddr, daddr;
			u8 flowi4_proto;
			__be16 fl4_sport, fl4_dport;
			int flowi4_iif;
		} ip4;
	} u;
};
struct net { struct { struct { int policy_count[3]; u8 policy_default[3]; } xfrm; } ; };
static struct net init_net;
struct caam_esp_sa { u32 fqid; };
struct ask_xfrm_sa {
	struct ask_xfrm_sa *next;
	struct caam_esp_sa *sec;
	u64 id;
	bool in_steered;
	bool esp_record_live;
	u16 vlan_tag;
	struct net_device *dev;
	struct xfrm_state *x;
};
static struct ask_xfrm_sa *ask_xfrm_sas;
#define list_for_each_entry(p, head, m) for (p = *(head); p; p = p->next)
static struct { int icid; } steer = { 0x3f };
static bool ask_ipsec_steer;
static u64 test_fwd_epoch = 10;
static bool test_fwd_policy_active;
static u64 xfrm_fwd_policy_epoch(void) { return test_fwd_epoch; }
static int xfrm_flowtable_fwd_check(struct net *net, const struct flowi *fl,
				    unsigned short family, struct xfrm_state *x)
{
	(void)net; (void)family;
	if (!x)
		return test_fwd_policy_active ? XFRM_FT_FWD_REJECT : XFRM_FT_FWD_NONE;
	if (!test_fwd_policy_active)
		return XFRM_FT_FWD_REJECT;
	return x->tag_match_dst == fl->u.ip4.daddr ? XFRM_FT_FWD_ALLOW_SA : XFRM_FT_FWD_REJECT;
}
static u32 caam_esp_sa_fqid(const struct caam_esp_sa *s) { return s->fqid; }
static struct xfrm_state *dst_xfrm(const struct dst_entry *d) { return d->xfrm; }
static struct dst_entry *xfrm_dst_child(const struct dst_entry *d) { return d->child; }
static struct dst_entry *xfrm_dst_path(const struct dst_entry *d) { return d->path; }
static void *ask_hw_get_fman(void) { return NULL; }
static int fman_pcd_port_icid(void *fm, u8 port) { return port == 0x10 ? 0x3f : 0; }
#include "driver.h"

int main(void)
{
	struct net_device wan = { 7, 1500 }, other_dev = { 8, 1500 };
	struct caam_esp_sa sec = { 0x900 };
	struct ask_xfrm_sa sa = { NULL, &sec, 42 };
	struct xfrm_state x = { .xso = { XFRM_DEV_OFFLOAD_PACKET, XFRM_DEV_OFFLOAD_OUT, &wan, (unsigned long)&sa } };
	struct rtable path = { { .dev = &wan }, AF_INET };
	struct dst_entry bundle = { &x, &path.dst, &path.dst, &wan };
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
	assert(!ask_xfrm_flow(&plain, &back, &id, &in_id, &in_tag, &epoch) && !id && !in_id && !in_tag && epoch == 10);
	/* NAT with any XFRM_POLICY_FWD active must stay in SW */
	init_net.xfrm.policy_count[XFRM_POLICY_FWD] = 1;
	assert(ask_xfrm_flow(&plain, &nat_other, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	init_net.xfrm.policy_count[XFRM_POLICY_FWD] = 0;
	/* steering off: neither direction may become a plain record */
	assert(ask_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0 && !id && !in_id);
	assert(ask_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !id && !in_id);
	/* one-way FWD policy active with steering off: must stay in SW */
	test_fwd_policy_active = true;
	assert(ask_xfrm_flow(&back, &plain, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	test_fwd_policy_active = false;

	ask_ipsec_steer = true;
	assert(!ask_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42 && !in_id && epoch == 10);
	/* hub-and-spoke same WAN port or FWD policy on outbound must stay in SW */
	/* bidirectional reverse with no inbound SA: must refuse, never return plain 0 */
	assert(ask_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !id && !in_id);
#define REFUSE(lvalue, value) do { __typeof__(lvalue) old = lvalue; lvalue = value; \
	assert(ask_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) < 0 && !id); lvalue = old; } while (0)
	REFUSE(out.l3proto, NFPROTO_IPV6);
	REFUSE(out.l4proto, IPPROTO_UDP);	/* FMan would split a large packet before the SEC */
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
	REFUSE(sec.fqid, 0);			/* CPU path only */
	REFUSE(back.iifidx, 8);
	REFUSE(wan.mtu, 9000);			/* does not fit a buffer */
	assert(!ask_xfrm_flow(&out, &back, &id, &in_id, &in_tag, &epoch) && id == 42);

	/* publication: only a live SA, and only from a port with the CPUs' ICID */
	assert(ask_xfrm_flow_fqid(42, 0x10, &fqid) < 0 && fqid == 0x123);
	ask_xfrm_sas = &sa;
	assert(ask_xfrm_flow_fqid(41, 0x10, &fqid) < 0 && fqid == 0x123);
	assert(ask_xfrm_flow_fqid(42, 0x0a, &fqid) < 0 && fqid == 0x123);
	assert(!ask_xfrm_flow_fqid(42, 0x10, &fqid) && fqid == 0x900);

	/* W1-5 inbound SA matching (A288 multi-SA newest-first + one-way + epoch check) */
	struct xfrm_state x_in_old = {
		.km.state = XFRM_STATE_VALID, .refcnt.refs = 1,
		.tag_match_dst = htonl(0x0a020002),
	};
	struct xfrm_state x_in_new = {
		.km.state = XFRM_STATE_VALID, .refcnt.refs = 1,
		.tag_match_dst = htonl(0x0a030003),
	};
	struct ask_xfrm_sa sa_in_old = {
		.next = &sa, .sec = &sec, .id = 100,
		.in_steered = true, .esp_record_live = true, .vlan_tag = 17,
		.dev = &wan, .x = &x_in_old,
	};
	struct ask_xfrm_sa sa_in_new = {
		.next = &sa_in_old, .sec = &sec, .id = 101,
		.in_steered = true, .esp_record_live = true, .vlan_tag = 18,
		.dev = &wan, .x = &x_in_new,
	};
	ask_xfrm_sas = &sa_in_new;
	test_fwd_policy_active = true;
	/* Newest SA (101) does not match dst 10.2.0.2, older SA (100) does -> pick 100! */
	assert(!ask_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch));
	assert(!id && in_id == 100 && in_tag == 17 && epoch == 10);
	assert(x_in_old.refcnt.refs == 1 && x_in_new.refcnt.refs == 1);
	/* One-way inbound IPsec (other is plain, FWD policy active) also matches SA 100. */
	assert(!ask_xfrm_flow(&back, &plain, &id, &in_id, &in_tag, &epoch));
	assert(!id && in_id == 100 && in_tag == 17 && epoch == 10);
	/* Inbound UDP is admitted too. */
	back.l4proto = IPPROTO_UDP;
	assert(!ask_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch));
	assert(in_id == 100 && in_tag == 17);
	/* With steering off, even a matching live inbound SA must stay in SW. */
	ask_ipsec_steer = false;
	assert(ask_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	ask_ipsec_steer = true;
	/* Wrong ingress interface refuses. */
	back.iifidx = 8;
	assert(ask_xfrm_flow(&back, &out, &id, &in_id, &in_tag, &epoch) < 0 && !in_id);
	back.iifidx = 7;
	/* Re-validation under lifecycle lock: epoch, tag, esp_record_live. */
	assert(!ask_xfrm_in_flow_check(100, 17, 10));
	assert(ask_xfrm_in_flow_check(100, 18, 10) < 0);
	assert(ask_xfrm_in_flow_check(100, 17, 9) < 0);
	test_fwd_epoch = 11;
	assert(ask_xfrm_in_flow_check(100, 17, 10) < 0);
	test_fwd_epoch = 10;
	sa_in_old.esp_record_live = false;
	assert(ask_xfrm_in_flow_check(100, 17, 10) < 0);

	/* W1-5 49-byte all-GEC WAN ESP key layout */
	u8 ek[ASK_FE_KEY_SIZE_G4_ESP];
	struct xfrm_state xk = {
		.id = { .spi = htonl(0xdeadbeef), .daddr.a4 = htonl(0xc0000202) },
		.props = { .saddr.a4 = htonl(0xc0000201) },
	};
	ask_xfrm_build_g4_esp_key(&xk, ek);
	assert(ek[0] == 0xde && ek[1] == 0xad && ek[2] == 0xbe && ek[3] == 0xef);
	assert(ek[4] == 0x45);
	assert(ek[5] == 192 && ek[6] == 0 && ek[7] == 2 && ek[8] == 1);
	assert(ek[9] == 192 && ek[10] == 0 && ek[11] == 2 && ek[12] == 2);
	for (int i = 13; i < 45; i++)
		assert(ek[i] == 0);
	assert(ek[45] == IPPROTO_ESP);
	assert(ek[46] == 0x08 && ek[47] == 0x00);
	assert(ek[48] == 0x00);
	return 0;
}
"""


def steer_source(text):
    return "".join(
        re.search(rf"^(?:static )?(?:void|int|bool|struct ask_xfrm_sa \*) ?{name}\(.*?^}}\n", text, re.M | re.S).group()
        for name in ("ask_xfrm_build_g4_esp_key", "ask_xfrm_in_match_sa",
                     "ask_xfrm_flow", "ask_xfrm_find", "ask_xfrm_in_flow_check",
                     "ask_xfrm_flow_fqid"))


def test_only_flows_of_a_steerable_sa_are_steered(tmp_path):
    (tmp_path / "driver.h").write_text(steer_source(XFRM.read_text()))
    build_and_run(tmp_path, STEER_HARNESS)


@pytest.mark.parametrize("old, new", [
    ("if (!ask_ipsec_steer)\n\t\t\t\treturn -EOPNOTSUPP;", "if (0) return -EOPNOTSUPP;"),
    ("!ask_ipsec_steer || ", ""),
    ("t->l4proto != IPPROTO_TCP", "false"),
    ("xfrm_dst_child(t->dst_cache)->xfrm || ", ""),
    ("caam_esp_sa_fqid(sa->sec) && x->xso.dev &&", "x->xso.dev &&"),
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
    """Both publication paths (a new flow, a changed MAC address) end in ask_fe_flow_insert()."""
    text = (XFRM.parent / "ask_flow_offload.c").read_text()
    insert = re.search(r"^static int ask_fe_flow_insert\([^;{]*\)\n\{.*?^}\n", text, re.M | re.S).group()
    check = insert.index("if (key->xfrm_id)")
    assert insert.rindex("ask_hw_tx_fqid_live_locked") < check < insert.index("ask_fe_flow_publish(")
    assert "action.tx_fqid =" not in insert[check:]
    assert re.search(r"ask_xfrm_flow_fqid\(key->xfrm_id, key->port_id, &action\.tx_fqid\);\s*"
                     r"if \(rc\) \{\s*ask_hw_flow_publish_end\(guard\);\s*return rc;", insert[check:])
    assert len(re.findall(r"= ask_fe_flow_publish\(", text)) == 1
    assert len(re.findall(r"= fman_pcd_fe_flow_add\(", text)) == 1
    replace = re.search(r"^static int ask_flow_offload_replace\([^;{]*\)\n\{.*?^}\n", text, re.M | re.S).group()
    assert replace.index("ask_flow_cookie_xfrm(") < replace.index("ask_flow_gen_next(")


def test_ipsec_offer_can_exclude_the_management_port(tmp_path):
    source = XFRM.read_text()
    start = source.index("static bool ask_xfrm_port_offered(")
    helper = source[start:source.index("\n}", start) + 2]
    attach = source[source.index("void ask_xfrm_attach(void)"):]
    attach = attach[:attach.index("\n}") + 2]
    assert "!ask_xfrm_port_offered(ask_ipsec_ports, port)" in attach
    assert "module_param_named(ipsec_ports, ask_ipsec_ports, ulong, 0444)" in source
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
        assert(ask_xfrm_port_offered(0, p));
    assert(ask_xfrm_port_offered(1UL << 0x11, 0x11));
    assert(!ask_xfrm_port_offered(1UL << 0x11, 0x10));
    assert(!ask_xfrm_port_offered(1UL << 0x11, 0x0c));
    assert(!ask_xfrm_port_offered(1UL << 0x11, 200));
    return 0;
}
""")
    binary = tmp_path / "ports"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", str(harness), "-o", str(binary)],
                   check=True)
    subprocess.run([str(binary)], check=True, timeout=10)
