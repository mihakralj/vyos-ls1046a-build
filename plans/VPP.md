# VPP on the LS1046A board

How VPP works in this image, how to configure it and what limits it. Open work and defect history: [`VPP-AFXDP-ZC-FULLSPEED.md`](VPP-AFXDP-ZC-FULLSPEED.md). The rules for switching a port between the kernel, FDO and VPP: [`DUAL-DATAPLANE.md`](DUAL-DATAPLANE.md).

**Use an image from `2026.12.10-0229-frontier` on.** Earlier images, including the published `2026.12.07-2151-frontier`, contain two faults that can crash the kernel while VPP owns a port.

## Overview

VPP ships in every image and is off until you configure it. It takes over only the ports you assign to it. All other ports stay with the kernel, and can use FDO offload.

```mermaid
flowchart LR
    subgraph K["Kernel"]
        e0["eth0: management"]
        tap["eth3, eth4: LCP taps that VyOS configures"]
    end
    subgraph V["VPP"]
        x["eth3, eth4: AF_XDP zero-copy"]
    end
    subgraph D["fsl_dpa driver"]
        d["defunct_eth3, defunct_eth4: the real ports"]
    end
    x <--> d
    tap <--> x
```

- VPP opens AF_XDP sockets on the kernel's network device. The driver stays bound, so no port is detached from the kernel.
- While VPP owns `eth3`, the real port is named `defunct_eth3`. `eth3` is then a tap that carries the addresses and routes of the VyOS configuration into VPP.
- The DPDK driver for DPAA1 is not used. Its bus probe reinitialises buffer pools and queues that the kernel ports need.

## Configuration

VPP needs isolated CPUs and hugepages. Both take effect after a reboot:

```
set system option kernel cpu isolate-cpus 3
set system option kernel memory hugepage-size 2M hugepage-count 512
```

Then assign the ports. A port must not have `offload ipv4` or `offload ipv6`, and must not be a member of a hardware flowtable. Remove those in an earlier commit; otherwise VyOS refuses the VPP commit.

```
set vpp settings allow-unsupported-nics
set vpp settings interface eth3
set vpp settings interface eth4
set vpp settings poll-sleep-usec 100
set vpp settings resource-allocation cpu-cores 1
set vpp settings resource-allocation memory main-heap-size 256M
```

- `allow-unsupported-nics` is required because the ports are not PCI devices.
- `poll-sleep-usec 100` is required on a board without active cooling. Without the pause, constant polling heated the board past 87 °C and the hardware protection rebooted it after about 30 minutes.
- Use `cpu-cores 1`. Zero-copy has one queue per port, so more workers do not help yet (P6 in the zero-copy plan).

To return the ports to the kernel, delete `vpp` and commit. No reboot is needed.

The image also contains an example, `/opt/vyatta/etc/config.boot.vpp`. It uses the interface names `e2` to `e6`, which do not match the names `eth0` to `eth4` of an installed system, so do not load it unchanged.

## Limits

- **MTU 1766.** A received frame must fit in one VPP buffer. With the default buffer size the kernel log shows `max frame 1792`. VyOS does not check this yet: a larger MTU set in the same commit as VPP is accepted, and large frames are then lost. Keep jumbo frames on kernel ports.
- **Zero-copy only.** `vpp.py` requests zero-copy. If the kernel refuses it, the commit fails and VyOS restores the previous VPP configuration. Copy mode is not safe on these ports, because four CPUs would feed one socket without a lock.
- **Do not raise the MTU of a `defunct_*` port.** The kernel then refuses zero-copy at the next VPP start.
- **Assign both ports of a path to VPP.** If only one is in VPP, traffic crosses the tap and reaches only 1.0 to 2.3 Gbit/s TCP.
- **No hardware flow offload.** VPP forwards on the CPU. A port is either in VPP or in FDO.

## Measured

Image `2026.12.10-0229-frontier`, VPP 25.10, cold boot, `eth3` and `eth4` in VPP, MTU 1500, 10 s iperf3 runs, 3 repetitions:

```
TCP streams   Forward          Reverse
1             5.4 to 6.5       6.5 to 9.3 Gbit/s
4             6.9 to 9.3       6.9 to 9.3 Gbit/s
```

100 cycles of FDO, kernel, VPP, kernel and FDO under traffic left hardware memory unchanged and caused no kernel errors. 20 of 1000 pings through VPP were lost. Packet rates with small frames have not been measured.

## Checks

```
vpp-check                                              # posture, service and zero-copy state
systemctl is-active vpp
sudo vppctl show interface
sudo vppctl show lcp
sudo ethtool -S defunct_eth3 | grep xsk_zc_rx_redirect # rises with received traffic
sudo dmesg | grep 'RX port on XSK'                     # buffer size and max frame
fan-check
```

If a commit that assigns a port fails, check the port's MTU and the number of free hugepages first, then `journalctl -u vpp`.

## Where it is implemented

```
data/vyos-1x-010-vpp-platform-bus.patch               accepts the fsl_dpa driver, enables the af_xdp plugin
data/vyos-1x-022-vpp-af-xdp-no-dpaa-rebind.patch      keeps the kernel driver bound
data/vyos-1x-030-vpp-arm64-resource-defaults.patch    resource defaults for this SoC
data/vyos-1x-031-offload-fdo-cli.patch                refuses FDO and VPP on one port
data/vyos-1x-032-afxdp-bpf-prog.patch                 BPF program and explicit zero-copy mode
kernel/common/files/drivers/net/ethernet/freescale/dpaa/af_xdp_pool/   zero-copy pool
kernel/common/patches/board/4023, 4024, 4027-4029     receive, transmit and portal fixes
```

By default VPP comes from the package feed. On Trixie, the `vpp_2610` option of the self-hosted build workflow (`BUILD_VPP_2610=1`) selects the experimental source build with DPDK 26.07, for unpublished test images only; its resolved commit and installed package version are recorded in the release manifest. VPP 26.10 remains subject to the T-FR-V3 board gates.
