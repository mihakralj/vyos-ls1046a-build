#!/usr/bin/env python3
"""Host behavioral and wiring test for the LS1046A Lynx 10G SerDes SGMII & XFI
CDR/link recovery watchdog (issues #53 and #54).

Verifies:
  1. Kernel driver + shared state-machine header exist under
     kernel/common/files/drivers/phy/freescale/.
  2. Patch 160-ls1046a-lynx-10g-cdr.patch exists and is staged in
     bin/ci-setup-kernel.sh.
  3. CONFIG_PHY_FSL_LYNX_10G_CDR=y is enabled in 08-dpaa1.config.
  4. board/dtb/mono-gateway-dk.dts defines serdes@1ea0000 (serdes1, mapping
     SGMII lanes A/B and XFI lanes C/D) and serdes@1eb0000 (serdes2, lane B)
     without attaching `phys` to ethernet@ nodes.
  5. arch/serdes-ethernet.md records eth2/mac2 on SerDes2 Lane B SGMII.
  6. Compiles the exact C CDR/link state-machine header with gcc -Wall -Wextra
     -Werror against a mock big-endian MMIO register bank and verifies all
     silicon safety invariants (lane filtering, transient glitch filter,
     RRST|TRST bit preservation, big-endian byte layout, backoff, race guard,
     XFI CDR_LCK==1 wedge recovery vs empty-cage CDR_LCK==0 immunity, carrier
     micro-flap storm recovery + exponential backoff, and strict isolation of
     PCIe/OFF lanes).
"""

from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent

DRIVER_C = ROOT / "kernel/common/files/drivers/phy/freescale/phy-fsl-lynx-10g-cdr.c"
CORE_H = ROOT / "kernel/common/files/drivers/phy/freescale/phy-fsl-lynx-10g-cdr.h"
PATCH = ROOT / "kernel/common/patches/fixes/160-ls1046a-lynx-10g-cdr.patch"
CI_SETUP = ROOT / "bin/ci-setup-kernel.sh"
CFG = ROOT / "kernel/common/kernel-config/08-dpaa1.config"
DTS = ROOT / "board/dtb/mono-gateway-dk.dts"
DOC = ROOT / "arch/serdes-ethernet.md"


HARNESS_C = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint32_t u32;
typedef uint64_t u64;
typedef uint8_t  u8;

#define BIT(nr)            (1UL << (nr))
#define GENMASK(h, l)      (((~0UL) - (1UL << (l)) + 1) & (~0UL >> (64 - 1 - (h))))
#define FIELD_GET(mask, v) (((v) & (mask)) >> __builtin_ctzl(mask))

#include "phy-fsl-lynx-10g-cdr.h"

struct mock_serdes {
    uint8_t mmio[0x2000];
    int writes[LYNX_10G_NUM_LANES];
    u32 write_log[64];
    int write_log_len;
    int sleep_us_total;
    int tcsr3_reads[LYNX_10G_NUM_LANES];
    /* Scripted TCSR3 sequence per lane (used while index < len) */
    u32 scripted_tcsr3[LYNX_10G_NUM_LANES][8];
    int scripted_tcsr3_len[LYNX_10G_NUM_LANES];
    /* Optional GCR0 mutation fired on the Nth write or sleep */
    bool mutate_gcr0_on_confirm;
    u32  mutated_gcr0_val;
    int  mutate_lane;
    /* Track posted-write flushing readback: every GCR0 write must be read back before sleep */
    bool pending_gcr0_flush[LYNX_10G_NUM_LANES];
};

static void mmio_put_be32(uint8_t *buf, u32 off, u32 val)
{
    buf[off + 0] = (val >> 24) & 0xff;
    buf[off + 1] = (val >> 16) & 0xff;
    buf[off + 2] = (val >>  8) & 0xff;
    buf[off + 3] = (val >>  0) & 0xff;
}

static u32 mmio_get_be32(const uint8_t *buf, u32 off)
{
    return ((u32)buf[off + 0] << 24) |
           ((u32)buf[off + 1] << 16) |
           ((u32)buf[off + 2] <<  8) |
           ((u32)buf[off + 3] <<  0);
}

static u32 mock_read32(void *ctx, u32 off)
{
    struct mock_serdes *m = ctx;
    assert(off + 4 <= sizeof(m->mmio));
    if (off >= 0x800 && off < 0x900) {
        int lane = (off - 0x800) / 0x40;
        u32 reg = (off - 0x800) % 0x40;
        if (reg == LYNX_10G_LN_GCR0) {
            m->pending_gcr0_flush[lane] = false;
        } else if (reg == LYNX_10G_LN_TCSR3) {
            int idx = m->tcsr3_reads[lane]++;
            if (idx < m->scripted_tcsr3_len[lane]) {
                u32 v = m->scripted_tcsr3[lane][idx];
                mmio_put_be32(m->mmio, off, v);
                return v;
            }
        }
    }
    return mmio_get_be32(m->mmio, off);
}

static void mock_write32(void *ctx, u32 off, u32 val)
{
    struct mock_serdes *m = ctx;
    assert(off + 4 <= sizeof(m->mmio));
    assert(off >= 0x800 && off < 0x900);
    int lane = (off - 0x800) / 0x40;
    u32 reg = (off - 0x800) % 0x40;
    /* Watchdog must ONLY ever write LNaGCR0 */
    assert(reg == LYNX_10G_LN_GCR0);
    assert(!m->pending_gcr0_flush[lane]);
    m->pending_gcr0_flush[lane] = true;
    m->writes[lane]++;
    if (m->write_log_len < 64)
        m->write_log[m->write_log_len++] = val;
    mmio_put_be32(m->mmio, off, val);
}

static void mock_sleep_us(void *ctx, unsigned int min_us, unsigned int max_us)
{
    struct mock_serdes *m = ctx;
    assert(min_us > 0 && max_us >= min_us);
    for (unsigned int l = 0; l < LYNX_10G_NUM_LANES; l++)
        assert(!m->pending_gcr0_flush[l]);
    m->sleep_us_total += (int)min_us;
    if (m->mutate_gcr0_on_confirm && min_us >= LYNX_10G_CDR_CONFIRM_US) {
        m->mutate_gcr0_on_confirm = false;
        mmio_put_be32(m->mmio, LYNX_10G_LNaGCR0(m->mutate_lane), m->mutated_gcr0_val);
    }
}

static const struct lynx_10g_cdr_ops mock_ops = {
    .read32   = mock_read32,
    .write32  = mock_write32,
    .sleep_us = mock_sleep_us,
};

static void test_lane_discovery_real_dut1(void)
{
    /* Real DUT1 SerDes1 register dump (big-endian):
     *   Lane 0 (A, eth1 SGMII): 0xaa611080
     *   Lane 1 (B, eth0 SGMII): 0xaa611080
     *   Lane 2 (C, eth4 XFI):   0x33651500
     *   Lane 3 (D, eth3 XFI):   0x33651500
     */
    struct mock_serdes sd1;
    memset(&sd1, 0, sizeof(sd1));
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(0), 0xaa611080);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(1), 0xaa611080);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(2), 0x33651500);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(3), 0x33651500);
    assert(lynx_10g_discover_sgmii_lanes(&mock_ops, &sd1) == 0x03U);
    assert(lynx_10g_discover_xfi_lanes(&mock_ops, &sd1) == 0x0cU);

    /* Real DUT1 SerDes2 register dump (big-endian):
     *   Lane 0 (A, PCIe 3.0):   0x11650000
     *   Lane 1 (B, eth2 SGMII): 0x22611080
     *   Lane 2 (C, OFF):        0x111d0000
     *   Lane 3 (D, PCIe 1.0):   0x11650000
     */
    struct mock_serdes sd2;
    memset(&sd2, 0, sizeof(sd2));
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(0), 0x11650000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(1), 0x22611080);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(2), 0x111d0000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(3), 0x11650000);
    assert(lynx_10g_discover_sgmii_lanes(&mock_ops, &sd2) == 0x02U);
    assert(lynx_10g_discover_xfi_lanes(&mock_ops, &sd2) == 0x00U);
}

static void test_steady_locked_and_isolation(void)
{
    struct mock_serdes sd2;
    struct lynx_10g_lane_state st[LYNX_10G_NUM_LANES];
    struct lynx_10g_cdr_event ev;
    memset(&sd2, 0, sizeof(sd2));
    memset(st, 0, sizeof(st));

    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(0), 0x11650000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaTCSR3(0), 0x04000000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(1), 0x22611080);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaTCSR3(1), 0x08000000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(2), 0x111d0000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaTCSR3(2), 0x04000000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaGCR0(3), 0x11650000);
    mmio_put_be32(sd2.mmio, LYNX_10G_LNaTCSR3(3), 0x04000000);

    for (unsigned int lane = 0; lane < LYNX_10G_NUM_LANES; lane++) {
        enum lynx_10g_cdr_action act =
            lynx_10g_cdr_poll_lane(&mock_ops, &sd2, lane, &st[lane], &ev);
        assert(act == LYNX_10G_CDR_NONE);
        assert(sd2.writes[lane] == 0);
    }
    assert(st[1].resets == 0 && st[1].glitches == 0);
}

static void test_transient_glitch_ignored(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    struct lynx_10g_cdr_event ev;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(0), 0xaa611080);
    sd1.scripted_tcsr3[0][0] = 0x00000000; /* transient drop */
    sd1.scripted_tcsr3[0][1] = 0x08000000; /* recovered on confirm read */
    sd1.scripted_tcsr3_len[0] = 2;

    enum lynx_10g_cdr_action act =
        lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev);
    assert(act == LYNX_10G_CDR_GLITCH);
    assert(sd1.writes[0] == 0);
    assert(st.glitches == 1);
    assert(st.resets == 0);
}

static void test_confirmed_loss_relock_and_bit_preservation(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    struct lynx_10g_cdr_event ev;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(1), 0xaa611080);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaRECR1(1), 0x0000001f);
    sd1.scripted_tcsr3[1][0] = 0x00000000; /* initial read: unlocked */
    sd1.scripted_tcsr3[1][1] = 0x00000000; /* confirm read: still unlocked */
    sd1.scripted_tcsr3[1][2] = 0x00000000; /* 1st poll after RRST: locking */
    sd1.scripted_tcsr3[1][3] = 0x08000000; /* 2nd poll after RRST: locked! */
    sd1.scripted_tcsr3_len[1] = 4;

    enum lynx_10g_cdr_action act =
        lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 1, &st, &ev);
    assert(act == LYNX_10G_CDR_RELOCKED);
    assert(sd1.writes[1] == 2);
    assert(sd1.write_log[0] == 0xaa011080U); /* ONLY RRST BIT(22) + TRST BIT(21) cleared (#53) */
    assert(sd1.write_log[1] == 0xaa611080U); /* exact original restored */
    /* Verify big-endian wire bytes in MMIO */
    assert(sd1.mmio[LYNX_10G_LNaGCR0(1) + 0] == 0xaa);
    assert(sd1.mmio[LYNX_10G_LNaGCR0(1) + 1] == 0x61);
    assert(sd1.mmio[LYNX_10G_LNaGCR0(1) + 2] == 0x10);
    assert(sd1.mmio[LYNX_10G_LNaGCR0(1) + 3] == 0x80);
    assert(st.resets == 1);
    assert(st.relock_ok == 1);
    assert(st.relock_fail == 0);
    assert(st.backoff_ticks == 0);
    assert(ev.recr1_before == 0x0000001fU);
    assert(ev.tcsr3_before == 0x00000000U);
    assert(ev.tcsr3_after == 0x08000000U);
}

static void test_persistent_loss_backoff_and_passive_recovery(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    struct lynx_10g_cdr_event ev;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(0), 0xaa611080);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(0), 0x00000000);

    /* Tick 1: first failed reset -> backoff set to 1 */
    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_RELOCK_FAILED);
    assert(st.resets == 1 && st.relock_fail == 1);
    assert(st.backoff_ticks == 1 && st.backoff_remaining == 1);

    /* Tick 2: skipped due to backoff_remaining=1 -> decremented to 0, no write */
    int writes_before = sd1.writes[0];
    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_BACKOFF);
    assert(sd1.writes[0] == writes_before);

    /* Tick 3: retry fails -> backoff doubles to 2 */
    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_RELOCK_FAILED);
    assert(st.resets == 2 && st.backoff_ticks == 2 && st.backoff_remaining == 2);

    /* Run until backoff hits cap (30) */
    for (int i = 0; i < 120; i++)
        lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev);
    assert(st.backoff_ticks == LYNX_10G_CDR_MAX_BACKOFF_TICKS);

    /* Now PHY comes back passively while backed off */
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(0), 0x08000000);
    writes_before = sd1.writes[0];
    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_PASSIVE_RECOVERY);
    assert(sd1.writes[0] == writes_before);
    assert(st.backoff_ticks == 0 && st.backoff_remaining == 0);
}

static void test_lane_held_in_tx_reset_is_not_touched(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    struct lynx_10g_cdr_event ev;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(0), 0xaa411080);
    sd1.scripted_tcsr3[0][0] = 0x00000000;
    sd1.scripted_tcsr3[0][1] = 0x00000000;
    sd1.scripted_tcsr3_len[0] = 2;
    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_NONE);
    assert(sd1.writes[0] == 0);
    assert(st.resets == 0);
}

static void test_link_stuck_reset_backoff_and_recovery(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    unsigned int i, expect_backoff;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(1), 0xaa611080);

    /* Unknown, no-signal, and healthy ticks never write */
    for (i = 0; i < 20; i++) {
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_UNKNOWN) == LYNX_10G_CDR_NONE);
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_NO_SIGNAL) == LYNX_10G_CDR_NONE);
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK) == LYNX_10G_CDR_NONE);
    }
    assert(sd1.writes[1] == 0);

    /* A short stuck spell (normal link-up) below the threshold does nothing */
    for (i = 0; i + 1 < LYNX_10G_LINK_STUCK_TICKS; i++)
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_STUCK) == LYNX_10G_CDR_NONE);
    assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK) == LYNX_10G_CDR_NONE);
    assert(st.link_stuck_ticks == 0 && sd1.writes[1] == 0);

    /* Stuck for the full threshold: one RX+TX lane reset */
    for (i = 0; i + 1 < LYNX_10G_LINK_STUCK_TICKS; i++)
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_STUCK) == LYNX_10G_CDR_NONE);
    assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_STUCK) == LYNX_10G_LINK_RESET);
    assert(sd1.writes[1] == 2);
    assert(sd1.write_log[0] == 0xaa011080U && sd1.write_log[1] == 0xaa611080U);
    assert(st.link_resets == 1 && st.link_backoff_ticks == LYNX_10G_LINK_STUCK_TICKS);
    assert(!sd1.pending_gcr0_flush[1]);

    /* Still stuck: wait out each backoff, then reset again with the backoff doubled, capped */
    expect_backoff = LYNX_10G_LINK_STUCK_TICKS;
    for (int round = 0; round < 12; round++) {
        for (i = 0; i < expect_backoff; i++)
            assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_STUCK) == LYNX_10G_CDR_BACKOFF);
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_STUCK) == LYNX_10G_LINK_RESET);
        expect_backoff = expect_backoff * 2U < LYNX_10G_LINK_MAX_BACKOFF_TICKS ?
                         expect_backoff * 2U : LYNX_10G_LINK_MAX_BACKOFF_TICKS;
        assert(st.link_backoff_ticks == expect_backoff);
    }
    assert(st.link_resets == 13 && st.link_backoff_ticks == LYNX_10G_LINK_MAX_BACKOFF_TICKS);

    /* Carrier returns: report recovery once, clear state; the lane register is intact */
    assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK) == LYNX_10G_LINK_RECOVERED);
    assert(st.link_stuck_ticks == 0 && st.link_backoff_ticks == 0 && st.link_backoff_remaining == 0);
    assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK) == LYNX_10G_CDR_NONE);
    assert(mmio_get_be32(sd1.mmio, LYNX_10G_LNaGCR0(1)) == 0xaa611080U);
    assert(sd1.writes[0] == 0 && sd1.writes[2] == 0 && sd1.writes[3] == 0);
}

static void test_link_stuck_never_touches_inactive_lane(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    unsigned int i;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));
    /* TRST held low by someone else, and an empty/unlocked XFI lane (CDR_LCK==0): never written */
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(0), 0xaa411080);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(2), 0x33651500);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(2), 0x00000000);
    for (i = 0; i < 4 * LYNX_10G_LINK_STUCK_TICKS; i++) {
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 0, &st, LYNX_10G_LINK_STUCK) == LYNX_10G_CDR_NONE);
    }
    memset(&st, 0, sizeof(st));
    for (i = 0; i < 4 * LYNX_10G_LINK_STUCK_TICKS; i++)
        assert(lynx_10g_link_poll_lane(&mock_ops, &sd1, 2, &st, LYNX_10G_LINK_STUCK) == LYNX_10G_CDR_NONE);
    assert(sd1.write_log_len == 0 && st.link_resets == 0);
}

static void test_xfi_wedge_reset_and_empty_cage_isolation(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st_c, st_d;
    struct lynx_10g_cdr_event ev;
    unsigned int i;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st_c, 0, sizeof(st_c));
    memset(&st_d, 0, sizeof(st_d));

    /* Lane C = empty SFP+ cage (CDR_LCK==0), Lane D = DAC wedged (CDR_LCK==1, BLOCK_LOCK==0) */
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(2), 0x33651500);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(2), 0x00000000);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(3), 0x33651500);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(3), 0x08000000);

    /* CDR unlock poll must NEVER touch XFI even when CDR_LCK==0 */
    for (i = 0; i < 10; i++)
        assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 2, &st_c, &ev) == LYNX_10G_CDR_NONE);
    assert(sd1.writes[2] == 0);

    /* Wedged XFI Lane D (CDR_LCK==1, no carrier for 5s): pulses 0x33051500 -> 0x33651500 */
    for (i = 0; i + 1 < LYNX_10G_LINK_STUCK_TICKS; i++)
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st_d, LYNX_10G_LINK_STUCK, 0) == LYNX_10G_CDR_NONE);
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st_d, LYNX_10G_LINK_STUCK, 0) == LYNX_10G_LINK_RESET);
    assert(sd1.writes[3] == 2 && sd1.writes[2] == 0);
    assert(sd1.write_log[0] == 0x33051500U && sd1.write_log[1] == 0x33651500U);
    assert(sd1.mmio[LYNX_10G_LNaGCR0(3) + 0] == 0x33);
    assert(sd1.mmio[LYNX_10G_LNaGCR0(3) + 1] == 0x65);
    assert(sd1.mmio[LYNX_10G_LNaGCR0(3) + 2] == 0x15);
    assert(sd1.mmio[LYNX_10G_LNaGCR0(3) + 3] == 0x00);
    assert(st_d.link_resets == 1 && st_d.link_flaps == 0);

    /* If remote peer is disabled right after reset (NO_SIGNAL), clear state without false RECOVERED */
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st_d, LYNX_10G_LINK_NO_SIGNAL, 1) == LYNX_10G_CDR_NONE);
    assert(st_d.link_backoff_ticks == 0 && st_d.link_stuck_ticks == 0);
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st_d, LYNX_10G_LINK_OK, 1) == LYNX_10G_CDR_NONE);
}

static void test_carrier_flap_storm_reset_settle_and_recovery(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    unsigned int i;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    /* Active XFI Lane D with CDR_LCK==1 experiencing ~60 us PCS latch-low micro-flaps */
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(3), 0x33651500);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(3), 0x08000000);

    /* Seed baseline at carrier_downs = 100 */
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 100) == LYNX_10G_CDR_NONE);
    assert(st.flap_seeded && st.flap_base_downs == 100);

    /* 2 isolated flaps across a full 120s window (< threshold 3) must NOT reset */
    for (i = 0; i < LYNX_10G_LINK_FLAP_WINDOW_TICKS; i++) {
        u32 downs = (i < 40) ? 100U : (i < 90 ? 101U : 102U);
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, downs) == LYNX_10G_CDR_NONE);
    }
    assert(sd1.writes[3] == 0 && st.flap_base_downs == 102 && st.flap_window_ticks == 0);

    /* Now 3 micro-flaps within 30s (102 -> 105): triggers immediate RRST|TRST flap reset */
    for (i = 0; i < 10; i++)
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 103) == LYNX_10G_CDR_NONE);
    for (i = 0; i < 10; i++)
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 104) == LYNX_10G_CDR_NONE);
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 105) == LYNX_10G_LINK_FLAP_RESET);
    assert(sd1.writes[3] == 2);
    assert(st.link_resets == 1 && st.link_flaps == 1);
    assert(st.flap_last_downs == 3 && st.flap_last_window == 21);
    assert(st.flap_backoff_ticks == LYNX_10G_LINK_FLAP_INIT_BACKOFF_TICKS);

    /* Reset pulse itself caused 1 carrier bounce (105 -> 106): wait cooldown + settle + seed + 120s clean */
    for (i = 0; i < LYNX_10G_LINK_FLAP_INIT_BACKOFF_TICKS; i++)
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 106) == LYNX_10G_CDR_BACKOFF);
    for (i = 0; i < LYNX_10G_LINK_FLAP_SETTLE_TICKS; i++)
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 106) == LYNX_10G_CDR_NONE);
    /* Seed tick */
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 106) == LYNX_10G_CDR_NONE);
    assert(st.flap_seeded && st.flap_base_downs == 106);

    /* 119 clean ticks, then 120th clean tick reports FLAP_RECOVERED and clears backoff */
    for (i = 0; i + 1 < LYNX_10G_LINK_FLAP_WINDOW_TICKS; i++)
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 106) == LYNX_10G_CDR_NONE);
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, &st, LYNX_10G_LINK_OK, 106) == LYNX_10G_LINK_FLAP_RECOVERED);
    assert(st.flap_backoff_ticks == 0 && sd1.writes[3] == 2);
}

struct device_node { int unused; };
struct device { struct device_node *of_node; struct device *parent; };
struct net_device { struct device dev; };
struct notifier_block { int unused; };
struct netdev_notifier_info { struct net_device *dev; };
struct mutex { int unused; };
struct lynx_10g_cdr_priv {
    struct mutex lock;
    struct notifier_block netdev_nb;
    struct lynx_10g_lane_state lanes[LYNX_10G_NUM_LANES];
    struct device_node *lane_mac_np[LYNX_10G_NUM_LANES];
};
#define NETDEV_UP 1
#define NOTIFY_DONE 0
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define netdev_notifier_info_to_dev(p) (((struct netdev_notifier_info *)(p))->dev)
#define mutex_lock(l) ((void)(l))
#define mutex_unlock(l) ((void)(l))
/* lynx_10g_netdev_event() from the driver */
#include "netdev_event.h"

static void test_port_restarts_are_not_flaps(void)
{
    static struct lynx_10g_cdr_priv priv;
    struct device_node mac = {0}, other = {0};
    struct device macdev = { .of_node = &mac }, otherdev = { .of_node = &other };
    struct net_device ndev = { .dev = { .parent = &macdev } };
    struct net_device peer = { .dev = { .parent = &otherdev } };
    struct netdev_notifier_info info = { .dev = &ndev };
    struct lynx_10g_lane_state *st = &priv.lanes[3];
    struct mock_serdes sd1;
    u32 downs = 100;
    memset(&sd1, 0, sizeof(sd1));
    priv.lane_mac_np[3] = &mac;

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(3), 0x33651500);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(3), 0x08000000);

    /* Each restart drops the carrier once, between two polls */
    for (int n = 0; n < 20; n++) {
        for (int i = 0; i < 10; i++)
            assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, st, LYNX_10G_LINK_OK, downs) == LYNX_10G_CDR_NONE);
        downs++;
        lynx_10g_netdev_event(&priv.netdev_nb, NETDEV_UP, &info);
    }
    assert(sd1.writes[3] == 0 && st->link_resets == 0);

    /* Another port coming up does not hide real flaps on this one */
    info.dev = &peer;
    for (int i = 0; i < 10; i++)
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, st, LYNX_10G_LINK_OK, downs) == LYNX_10G_CDR_NONE);
    lynx_10g_netdev_event(&priv.netdev_nb, NETDEV_UP, &info);
    assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 3, st, LYNX_10G_LINK_OK, downs + 3) == LYNX_10G_LINK_FLAP_RESET);
}

static void test_carrier_flap_persistent_bad_cable_exponential_backoff(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    unsigned int i, expect_cd = LYNX_10G_LINK_FLAP_INIT_BACKOFF_TICKS;
    u32 downs = 0;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(1), 0xaa611080);

    for (int round = 0; round < 6; round++) {
        /* Seed tick */
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK, downs) == LYNX_10G_CDR_NONE);
        downs += LYNX_10G_LINK_FLAP_THRESHOLD;
        assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK, downs) == LYNX_10G_LINK_FLAP_RESET);
        assert(st.flap_backoff_ticks == expect_cd);

        /* Cooldown + settle ticks never reset even while downs keeps rising */
        for (i = 0; i < expect_cd; i++) {
            downs++;
            assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK, downs) == LYNX_10G_CDR_BACKOFF);
        }
        for (i = 0; i < LYNX_10G_LINK_FLAP_SETTLE_TICKS; i++) {
            downs++;
            assert(lynx_10g_link_poll_lane_sample(&mock_ops, &sd1, 1, &st, LYNX_10G_LINK_OK, downs) == LYNX_10G_CDR_NONE);
        }
        expect_cd = expect_cd * 2U < LYNX_10G_LINK_MAX_BACKOFF_TICKS ?
                    expect_cd * 2U : LYNX_10G_LINK_MAX_BACKOFF_TICKS;
    }
    assert(st.link_flaps == 6 && st.link_resets == 6);
    assert(st.flap_backoff_ticks == LYNX_10G_LINK_MAX_BACKOFF_TICKS);
}

static void test_race_guard_aborts_if_lane_reconfigured(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    struct lynx_10g_cdr_event ev;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(0), 0xaa611080);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(0), 0x00000000);
    sd1.mutate_gcr0_on_confirm = true;
    sd1.mutate_lane = 0;
    sd1.mutated_gcr0_val = 0xaa611080U | LYNX_10G_LNaGCR0_RX_PD;

    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_NONE);
    assert(sd1.writes[0] == 0);
    assert(st.resets == 0);
}

static void test_confirm_recovery_after_backoff_reports_passive_recovery(void)
{
    struct mock_serdes sd1;
    struct lynx_10g_lane_state st;
    struct lynx_10g_cdr_event ev;
    memset(&sd1, 0, sizeof(sd1));
    memset(&st, 0, sizeof(st));

    mmio_put_be32(sd1.mmio, LYNX_10G_LNaGCR0(0), 0xaa611080);
    mmio_put_be32(sd1.mmio, LYNX_10G_LNaTCSR3(0), 0x00000000);

    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_RELOCK_FAILED);
    assert(st.backoff_ticks == 1);
    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_BACKOFF);
    sd1.tcsr3_reads[0] = 0;
    sd1.scripted_tcsr3[0][0] = 0x00000000;
    sd1.scripted_tcsr3[0][1] = 0x08000000;
    sd1.scripted_tcsr3_len[0] = 2;
    assert(lynx_10g_cdr_poll_lane(&mock_ops, &sd1, 0, &st, &ev) == LYNX_10G_CDR_PASSIVE_RECOVERY);
    assert(st.backoff_ticks == 0 && st.backoff_remaining == 0);
    assert(st.glitches == 0 && sd1.writes[0] == 2);
    assert(!sd1.pending_gcr0_flush[0]);
    assert(ev.tcsr3_after == 0x08000000U);
}

int main(void)
{
    test_lane_discovery_real_dut1();
    test_steady_locked_and_isolation();
    test_transient_glitch_ignored();
    test_confirmed_loss_relock_and_bit_preservation();
    test_persistent_loss_backoff_and_passive_recovery();
    test_lane_held_in_tx_reset_is_not_touched();
    test_race_guard_aborts_if_lane_reconfigured();
    test_link_stuck_reset_backoff_and_recovery();
    test_link_stuck_never_touches_inactive_lane();
    test_xfi_wedge_reset_and_empty_cage_isolation();
    test_carrier_flap_storm_reset_settle_and_recovery();
    test_carrier_flap_persistent_bad_cable_exponential_backoff();
    test_port_restarts_are_not_flaps();
    test_confirm_recovery_after_backoff_reports_passive_recovery();
    printf("OK: all 14 Lynx 10G CDR/XFI C state-machine tests passed\n");
    return 0;
}
"""


def main() -> int:
    failures: list[str] = []

    for label, path in [
        ("driver source", DRIVER_C),
        ("core header", CORE_H),
        ("kernel patch", PATCH),
    ]:
        if not path.is_file():
            failures.append(f"missing {label}: {path.relative_to(ROOT)}")

    ci_txt = CI_SETUP.read_text()
    if "160-ls1046a-lynx-10g-cdr.patch" not in ci_txt:
        failures.append("bin/ci-setup-kernel.sh does not stage 160-ls1046a-lynx-10g-cdr.patch")

    cfg_txt = CFG.read_text()
    if not re.search(r"^CONFIG_PHY_FSL_LYNX_10G_CDR=y$", cfg_txt, re.M):
        failures.append("kernel/common/kernel-config/08-dpaa1.config missing CONFIG_PHY_FSL_LYNX_10G_CDR=y")

    dts_txt = DTS.read_text()
    for needle in [
        "serdes@1ea0000",
        "fsl,ls1046a-serdes1",
        "reg = <0x0 0x1ea0000 0x0 0x2000>;",
        "<&enet7 2>",
        "<&enet6 3>",
        "serdes@1eb0000",
        "fsl,ls1046a-serdes2",
        "reg = <0x0 0x1eb0000 0x0 0x2000>;",
    ]:
        if needle not in dts_txt:
            failures.append(f"board/dtb/mono-gateway-dk.dts missing '{needle}'")
    if re.search(r'\bphys\s*=\s*<&serdes', dts_txt):
        failures.append("board/dtb/mono-gateway-dk.dts must NOT attach phys=<&serdes*> to ethernet@ nodes")

    doc_txt = DOC.read_text()
    if "m2 -->|RGMII|" in doc_txt or "| `eth2` | mac2 | RGMII |" in doc_txt:
        failures.append("arch/serdes-ethernet.md still lists eth2/mac2 as RGMII instead of SerDes2 Lane B SGMII")
    if "0x1EB_0000" not in doc_txt or "mac2" not in doc_txt:
        failures.append("arch/serdes-ethernet.md missing SerDes2/mac2 documentation")

    if CORE_H.is_file():
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "test_cdr.c"
            exe = Path(td) / "test_cdr"
            src.write_text(HARNESS_C)
            event = re.search(r"^static int lynx_10g_netdev_event\(.*?^}\n",
                              DRIVER_C.read_text(), re.M | re.S)
            (Path(td) / "netdev_event.h").write_text(
                event[0] if event else
                "#define lynx_10g_netdev_event(nb, event, info) ((void)(nb), (void)(info))\n")
            res = subprocess.run(
                [
                    "gcc", "-Wall", "-Wextra", "-Werror", "-O2",
                    f"-I{CORE_H.parent}", f"-I{td}",
                    str(src), "-o", str(exe),
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                failures.append(f"host C compile failed:\n{res.stderr}")
            else:
                run = subprocess.run([str(exe)], capture_output=True, text=True)
                if run.returncode != 0:
                    failures.append(f"host C test failed:\n{run.stdout}{run.stderr}")
                else:
                    print(run.stdout.strip())

    if failures:
        print("FAIL:")
        for f in failures:
            print(f"  - {f}")
        return 1

    print("PASS: Lynx 10G SerDes CDR/XFI watchdog wiring, DTS, docs, and C behavioral tests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
