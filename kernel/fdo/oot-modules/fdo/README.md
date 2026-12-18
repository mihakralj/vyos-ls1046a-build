# FDO (formerly ASK2) — out-of-tree kernel module (PR1 / M0.1 skeleton)

Reference: `specs/fdo-rewrite-spec.md` (v0.7), `plans/archive/ASK2-IMPLEMENTATION.md` (ASK2 in this historical record = FDO).

## What this is

A skeleton `fdo.ko` (originally brought up in PR1; formerly ASK2) that:

1. Registers a generic-netlink family named **`fdo`** (UAPI version 1).
2. Answers `FDO_CMD_GET_INFO` — with a fully-formed
   nested `FDO_ATTR_INFO` reply (driver version string, genl version, all
   ucode/capabilities/numeric fields stubbed to 0).
3. Has init/exit hooks for every subsystem (`flow`, `flow_offload`,
   `xfrm`, `caam`, `bridge`, `neigh`, `op`, `hostcmd`, `stats`, `debugfs`)
   wired through a strict reverse-order unwind chain in `fdo_main.c`.
4. Exports zero offload functionality. No flows accelerated. No CAAM
   descriptors built. No bridge / xfrm / nf_flow_table integration.
   Each subsystem's `_init()` returns 0 and `_exit()` is a no-op.

PR2 onwards fills in real behavior subsystem by subsystem.

## Files

| File                | Role                                                                 |
|---------------------|----------------------------------------------------------------------|
| `Kbuild`            | builds `fdo.o` from all subsystem `.o`'s; adds `-I$(src)/include` |
| `Kconfig`           | `config NET_FDO` tristate (deps: `NET`, `ARM64`)                  |
| `Makefile`          | OOT wrapper: `make` / `make sign` / `make clean`                  |
| `fdo_main.c`        | `module_init`/`exit` + reverse-order unwind chain                 |
| `fdo_genl.c`        | `genl_family` registration + `FDO_CMD_GET_INFO` doit              |
| `fdo_genl_attr.c`   | nla_policy tables (top + nested categories)                       |
| `fdo_<subsys>.c`    | subsystem implementations (originally `_init()` / `_exit()` stubs) |
| `fdo_trace.h`       | tracepoint definitions                                            |
| `include/fdo_internal.h` | module-private API (function decls + extern policy decls)    |
| `include/uapi/linux/fdo/fdo.h` | UAPI header — userspace + module both compile against |

## Build

```bash
make KDIR=/path/to/linux-6.18-src \
     ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-
```

Produces `fdo.ko`.

## Sign

`MODULE_SIG_FORCE=y` in production VyOS kernels — every `.ko` MUST be
signed by a key in the kernel's `.builtin_trusted_keys` ring or it gets
`Key was rejected by service` on `insmod`.

```bash
make KDIR=... ARCH=arm64 CROSS_COMPILE=... sign
```

This invokes `$KDIR/scripts/sign-file sha512 …/signing_key.{pem,x509}
fdo.ko` and appends the `~Module signature appended~` trailer.

The signing key MUST be the same one whose public certificate is baked
into the running target kernel. CI builds use the VyOS Networks Secure
Boot Signer key (private key in `${{ secrets.MOK_KEY }}`); local builds
use the per-tree auto-generated `certs/signing_key.pem`.

## PR1 verification status

Build verified end-to-end on the LXC dev host (5/12/2026):

```
$ make clean && make KDIR=/home/vyos/kernel-ls1046a-build/work/linux-6.18.26 \
       ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- modules
…
  LD [M]  fdo.ko
$ /home/vyos/kernel-ls1046a-build/work/linux-6.18.26/scripts/sign-file sha512 \
      …/signing_key.pem …/signing_key.x509 fdo.ko
$ tail -c 28 fdo.ko | od -c
0000000   ~   M   o   d   u   l   e       s   i   g   n   a   t   u   r
0000020   e       a   p   p   e   n   d   e   d   ~  \n
```

On-device runtime validation (`fdo.ko` must be
built and signed inside the same CI run that builds the target kernel
so the trust chain matches). The device-side check is then:

```
sudo insmod /tmp/fdo.ko
sudo dmesg | grep fdo:                          # expect "ready (genl …)"
genl ctrl-list | grep -i fdo                    # expect "fdo" family
genl ctrl-resolve name fdo                      # numeric family ID
sudo rmmod fdo
sudo dmesg | grep fdo:                          # expect "unloaded"
```

(See `plans/archive/ASK2-IMPLEMENTATION.md` PR1 acceptance criteria; ASK2 in this historical record = FDO.)

## Future PRs

Each later PR lands one subsystem at a time, replacing
its `_init()` stub with real work. The `genl_small_ops[]` table in
`fdo_genl.c` grows accordingly. Userspace UAPI in `fdo.h` must NOT
be edited except by appending — every existing enum value is
ABI-locked.