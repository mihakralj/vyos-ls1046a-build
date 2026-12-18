# MURAM Timestamp Big-Endian Contract (FMan Microcode 210.10.1)

When an external hash or FE-VM opcode chain uses the `UPDATE_STATS_AND_TS` statistics block (`struct fman_ehash_stats_ext`, following the 256-byte `FMAN_EHASH_FLOW_REC_SIZE` record), FMan microcode `210.10.1` processes the fields as big-endian 32/64-bit words directly against MURAM and coherent DDR:

| Record Offset | `fman_ehash_stats_ext` Offset | Size | Endianness | Contract |
|---|---|---|---|---|
| `+256` (`0x100`) | `+0x00` | 8 B (`__be64`) | Big-endian | `packet_count` incremented in place by microcode on HIT |
| `+264` (`0x108`) | `+0x08` | 8 B (`__be64`) | Big-endian | `byte_count` incremented in place by microcode on HIT |
| `+272` (`0x110`) | `+0x10` | 4 B (`__be32`) | Big-endian | `timestamp` — microcode copies the 32-bit word from the MURAM cell pointed to by `timestamp_counter` verbatim without byte-swapping |
| `+276` (`0x114`) | `+0x14` | 4 B (`__be32`) | Big-endian | Reserved (`0`) |
| `+280` (`0x118`) | `+0x18` | 4 B (`__be32`) | Big-endian | `timestamp_counter` — 24-bit MURAM byte offset (`cpu_to_be32(muram_off & 0x00ffffffU)`) of the host-maintained 4-byte timestamp cell |
| `+284` (`0x11C`) | `+0x1C` | 4 B (`__be32`) | Big-endian | Reserved (`0`) |

## Host Byte-Order Rule (`F_347.py`)

1. Because LS1046A runs arm64 in little-endian (`__le`) mode while FMan RISC engines read and copy MURAM 32-bit words in big-endian (`__be32`) order, writing the MURAM timestamp cell with plain `writel()` (`cpu_to_le32` on the bus) byte-reverses the value stored in `+272`, causing `be32_to_cpu(ext->timestamp)` aging comparisons in the host GC thread to read a scrambled 32-bit epoch and mis-expire active hardware flows.
2. All host writes and reads of a MURAM timestamp cell must go through `fman_pcd_muram_write_timestamp_be32()` (`iowrite32be`) and `fman_pcd_muram_read_timestamp_be32()` (`ioread32be`) declared in `include/linux/fsl/fman_pcd.h` and exported by `drivers/net/ethernet/freescale/fman/fman_pcd.c`.
3. Compile-time `static_assert`s in `include/linux/fsl/fman_pcd.h` enforce `sizeof(struct fman_ehash_stats_ext) == 32`, `FMAN_EHASH_FLOW_REC_SIZE + offsetof(..., timestamp) == 272`, and `FMAN_EHASH_FLOW_REC_SIZE + offsetof(..., timestamp_counter) == 280`.
