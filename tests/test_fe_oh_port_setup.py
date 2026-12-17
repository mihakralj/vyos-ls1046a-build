"""Host test for F-339: the settings an O/H port needs before it takes the SEC's output."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from test_fe_oh_port import FMAN, ROOT, section

HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint32_t u32;
#define __iomem
#define EXPORT_SYMBOL_GPL(x)
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define PORT_PRS_RESULT_WORDS_NUM 8
#define PORT_CG_MAP_NUM 8
#define BMI_PORT_CFG_EN 0x80000000
#define FMAN_PP_MISC_ALWAYS_ON 0x00000100
#define FMAN_PP_OFFLOAD_SUPPORT_EN 0x40000000
#define FMAN_PP_MISC_OFF 0x40
#define FMAN_PP_ERRDISC_OFF 0x44
#define dev_err(...) ((void)0)
#define IS_ERR(p) ((unsigned long)(p) >= (unsigned long)-4095)
#define PTR_ERR(p) ((int)(long)(p))
enum fman_port_type { FMAN_PORT_TYPE_OH, FMAN_PORT_TYPE_RX };
#include "regs.h"
struct fman_port_qmi_regs { u32 w[16]; u32 fmqm_pndn_; };
union fman_port_bmi_regs { struct fman_port_oh_bmi_regs oh; };
struct fman_port { enum fman_port_type port_type; void *dev; union fman_port_bmi_regs *bmi_regs; struct qmi { u32 fmqm_pndn; } *qmi_regs; void *hwp_regs; };
static void init_hwp(struct fman_port *p) { (void)p; }
static u32 *stuck;	/* a register that ignores writes */
static void iowrite32be(u32 v, void *p) { if (p != stuck) *(u32 *)p = v; }
static u32 ioread32be(const void *p) { return *(const u32 *)p; }
#include "port.h"

struct fman { int x; }; struct muram_info { int x; }; struct fman_pcd_fe_class_cfg { int dummy; };
static union fman_port_bmi_regs bmi; static struct qmi qmi; static u32 page[64];
static struct fman_port oh = { FMAN_PORT_TYPE_OH, NULL, &bmi, &qmi, NULL };
static struct muram_info mur; static struct fman fm;
static int attached, enabled, attach_err, enable_err;
static int fman_pcd_fe_class_attach(struct fman *f, u8 id, const struct fman_pcd_fe_class_cfg *c, u8 *out)
{ (void)f; (void)id; (void)c; *out = 1; return 0; }
static struct muram_info *fman_get_muram(struct fman *f) { (void)f; return &mur; }
static unsigned long fman_muram_offset_to_vbase(struct muram_info *m, unsigned long off) { (void)m; assert(off == 0x5b500); return (unsigned long)page; }
static u32 fman_port_get_params_page(struct fman_port *p) { (void)p; return 0x5b500; }
static struct fman_port *fman_port_lookup_oh(struct fman *f, u8 id) { (void)f; return id == 5 ? &oh : NULL; }
static struct fman_port *fman_port_oh_prepare(struct fman *f, u8 id, u32 q) { (void)f; (void)id; (void)q; return &oh; }
static u32 fman_port_get_qman_channel_id(struct fman_port *p) { (void)p; return 0x80b; }
static int fman_pcd_fe_oh_attach(struct fman *f, u8 id, u32 q) { (void)f; (void)id; (void)q; if (!attach_err) attached++; return attach_err; }
static int fman_pcd_fe_oh_detach(struct fman *f, u8 id) { (void)f; (void)id; assert(!enabled); attached--; return 0; }
static int fman_port_oh_enable(struct fman_port *p, bool on)
{
	(void)p;
	if (on) { assert(attached && bmi.oh.fmbm_ofsdm == 0x010ee3e8); if (enable_err) return enable_err; }
	enabled = on; return 0;
}
#include "start.h"

int main(void)
{
	u32 *r = (u32 *)&bmi, ch = 0, i;

	assert(!fman_pcd_fe_oh_start(&fm, 5, 0x777, &ch) && ch == 0x80b && enabled && attached == 1);
	/* NXP's values, as tested on the board with the bench module */
	assert(r[0x014 / 4] == 0x00000012 && r[0x018 / 4] == 0x820c0000 && r[0x070 / 4] == 0x00000022);
	assert(r[0x07c / 4] == 0x0000000e && qmi.fmqm_pndn == 0x00000018);
	assert(page[0x40 / 4] == 0xc0000100 && page[0x50 / 4] == 0x00440000);
	/* refused frames are discarded, never enqueued, and counted */
	assert(r[0x068 / 4] == 0x010ee3e8 && r[0x06c / 4] == 0x06600000 && page[0x44 / 4] == 0x076ee3e8);
	/* with OP_FIX_EN this releases their buffers */
	assert(page[0x48 / 4] == 0x010ee3e8);
	assert(r[0x200 / 4] == 0x80000000);
	assert(!r[0x024 / 4]);		/* EBD here would release good frames' buffers as well */
	r[0x214 / 4] = 7;
	assert(fman_pcd_fe_oh_discards(&fm, 5) == 7 && !fman_pcd_fe_oh_discards(&fm, 4));

	assert(fman_port_oh_adv_offload(NULL, page) == -EINVAL && fman_port_oh_adv_offload(&oh, NULL) == -EINVAL);
	oh.port_type = FMAN_PORT_TYPE_RX; assert(fman_port_oh_adv_offload(&oh, page) == -EINVAL);
	oh.port_type = FMAN_PORT_TYPE_OH; r[0] = BMI_PORT_CFG_EN; assert(fman_port_oh_adv_offload(&oh, page) == -EBUSY);

	/* one register that does not take its value: the port stays off */
	u32 *all[] = { r + 5, r + 6, r + 28, r + 31, r + 26, r + 27, r + 128, &qmi.fmqm_pndn, page + 16, page + 17, page + 18, page + 20 };
	for (i = 0; i < ARRAY_SIZE(all); i++) {
		memset(&bmi, 0, sizeof(bmi)); memset(&qmi, 0, sizeof(qmi)); memset(page, 0, sizeof(page));
		attached = enabled = 0; stuck = all[i];
		assert(fman_pcd_fe_oh_start(&fm, 5, 0x777, &ch) == -EIO && !enabled && !attached);
	}
	stuck = NULL; enable_err = -EIO;
	assert(fman_pcd_fe_oh_start(&fm, 5, 0x777, &ch) == -EIO && !enabled && !attached);
	attach_err = -EAGAIN;
	assert(fman_pcd_fe_oh_start(&fm, 5, 0x777, &ch) == -EAGAIN && !enabled && !attached);
	return 0;
}
"""


def test_fe_oh_port_setup(ktree: Path | None = None):
    base = (ktree or Path(os.environ.get("KERNEL_TREE", ROOT / "work/linux-roundtrip"))) / FMAN
    port = (base / "fman_port.c").read_text()
    regs = re.search(r"struct fman_port_oh_bmi_regs \{.*?\n\};\n", port, re.S).group(0)
    with tempfile.TemporaryDirectory() as d:
        Path(d, "regs.h").write_text(regs)
        Path(d, "port.h").write_text(section(port, "PORT"))
        Path(d, "start.h").write_text(section((base / "fman_pcd.c").read_text(), "START"))
        Path(d, "t.c").write_text(HARNESS)
        subprocess.run(["gcc", "-Wall", "-Werror", "-Wno-unused-function", "-o", f"{d}/t", f"{d}/t.c"], check=True)
        subprocess.run([f"{d}/t"], check=True)


if __name__ == "__main__":
    test_fe_oh_port_setup(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print("PASS test_fe_oh_port_setup")
