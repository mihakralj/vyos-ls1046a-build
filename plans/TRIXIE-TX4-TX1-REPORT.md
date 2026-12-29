# Trixie channel: TX-4 image diff and TX-1 reproducibility check

This report records the offline results for two `trixie` track items in
[`FDO-MASTER-PLAN.md`](FDO-MASTER-PLAN.md):

- `TX-4`: Debian 13 (`trixie` channel) vs Debian 12 (`rolling` channel)
  sysctl, file capability, setuid/setgid, systemd unit, package and kernel
  module differences.
- `TX-1`: two-build reproducible manifest check for the `trixie` channel.

Both checks were made from the root filesystems of the CI ISOs, without
booting them. Effective runtime values, especially kernel sysctl defaults that
no file sets, still need a board-side comparison (see the last section).

## Artifacts used

All artifacts are CI outputs from the local release-build cache. Squashfs
images were extracted read-only with `unsquashfs` as root so that ownership,
modes and `security.capability` xattrs were preserved.

| Role | Artifact | Source commit | Kernel |
|---|---|---|---|
| TX-4 baseline | `vyos-2026.12.23-0745-rolling-arm64.iso` | `rolling` `5f7f607c` | `6.18.70-1-vyos` |
| TX-4 subject | `vyos-2026.12.23-0745-trixie-arm64.iso` | `trixie` `51152ec3` | `7.4.0-1-vyos` |
| TX-1 build A | `vyos-2026.12.22-2319-trixie-arm64.iso` | `trixie` `b0bdc613` | `7.4.0-1-vyos` |
| TX-1 build B | `vyos-2026.12.23-0003-trixie-arm64.iso` | `trixie` `b0bdc613` | `7.4.0-1-vyos` |

Both TX-1 builds also share `vyos-1x` `53d0938b` and `vyos-build` `a8e2a83f`
in their `release-manifest.json`, and so does the TX-4 pair. Each run's `packages.txt`, `modules.txt`, `dpkg-status` and
`release-manifest.json` were read alongside the ISO.

Classification used below:

- **Expected**: a direct consequence of the Debian 13 or Linux 7.4 upgrade.
- **Intentional**: caused by a change in this repository or in `vyos-1x`.
- **Suspicious**: unexplained, a regression risk, or a stale request. Each has
  a recommendation.

## Findings that need action

| # | Finding | Class | Recommendation |
|---|---|---|---|
| S1 | Default preemption model changes. Both kernels are built with `PREEMPT_DYNAMIC=y`. `rolling` (6.18) defaults to `none` and keeps `none`, `voluntary`, `full` and `lazy` as runtime modes (`preempt_model_none` and `preempt_model_voluntary` are in its `System.map`). In Linux 7.4 on arm64, `PREEMPT_NONE` and `PREEMPT_VOLUNTARY` are no longer offered, and only `preempt_model_full` and `preempt_model_lazy` remain. The `trixie` kernel therefore defaults to `PREEMPT_LAZY=y`, although `kernel/common/vyos-base/arm64/vyos_defconfig` still requests `CONFIG_PREEMPT_NONE=y`. The request is silently ignored, and nothing on the kernel command line sets `preempt=`. | Expected upstream change, stale request | `lazy` is the closest mode 7.4 offers to `none`. Treat it as a candidate cause of the `TX-5` WireGuard fast-path delta and A/B `preempt=lazy` against `preempt=full` in `TX-5`. Replace the dead `PREEMPT_NONE` request in the `trixie` fragment with `PREEMPT_LAZY`, so the built `.config` matches the request. |
| S2 | The `trixie` fragments request 13 non-`n` symbols that 7.4 does not offer, in addition to 4 that neither kernel offers. Trixie only: `CRYPTO_AES_TI`, `CRYPTO_ANSI_CPRNG`, `CRYPTO_DRBG_HMAC`, `CRYPTO_DRBG_MENU`, `CRYPTO_FCRYPT`, `CRYPTO_GHASH`, `CRYPTO_MICHAEL_MIC`, `CRYPTO_NHPOLY1305`, `CRYPTO_PCBC`, `CRYPTO_RNG_DEFAULT`, `DEBUG_WX`, `NF_CT_PROTO_UDPLITE`, `PROC_SYSCTL`. Both kernels: `HUGETLB_PAGE_OPTIMIZE_VMEMMAP`, `IO_STRICT_DEVMEM` (unreachable once `01-extras.config` sets `STRICT_DEVMEM=n`), `NF_FLOW_TABLE_OFFLOAD`, `PROC_PID_ARCH_STATUS`. | Expected upstream removals and renames, stale requests | No functional loss found. `DEBUG_WX` became `CHECK_WX=y`. `proc_sys_init` is in the 7.4 `System.map`, so `/proc/sys` is still built. UDP-Lite conntrack and the old crypto templates were removed upstream. Clean these lines out of the `trixie` fragments, or rename them, so that the config check (`Done means` in root `AGENTS.md`) can rely on request equals result. |
| S3 | `fastnetmon.service` is enabled in `multi-user.target.wants` on `rolling` (Debian 12 package `1.2.4-2+deb12u1`, runs as root, `--daemonize`) and not enabled on `trixie` (`1.2.9-0+deb13u2`, runs as user `fastnetmon` with `CAP_NET_RAW CAP_IPC_LOCK`). The pinned `vyos-1x` has no DDoS-protection config script, so no CLI owns the daemon on either channel. | Suspicious (`rolling`); `trixie` behaviour is the safer one | On the board, check whether `rolling` runs an unconfigured root `fastnetmon`. If it does, mask it on both channels (`data/hooks/99-mask-services.chroot`), or drop `--custom-package fastnetmon` if nothing uses it. |
| S4 | `/tmp` becomes a tmpfs on `trixie`: systemd 257 ships `tmp.mount` in `local-fs.target.wants` (`size=50%`, `nr_inodes=1m`, `nosuid,nodev`). On `rolling`, `/tmp` lives on the live overlay. | Expected (Debian 13) | Accept. `add system image` downloads to `$HOME`, not `/tmp`, so ISO staging does not use RAM. Confirm with `findmnt /tmp` on the board and watch tmpfs use in soak runs. |
| S5 | `systemd-update-utmp` is gone; Debian 13 moves login records to `wtmpdb` and `lastlog2` (`wtmpdb-update-boot.service`, `lastlog2-import.service`, `pam_wtmpdb`, `pam_lastlog2`; `pam_lastlog` removed from `pam.d/login`). | Expected (Debian 13) | On the board, check `who`, `last` and the VyOS login-history op-mode commands. Some of them may read `/var/run/utmp` or `/var/log/wtmp`. |
| S6 | Both channels carry `/etc/sysctl.d/80-vpp.conf.dpkg-new` (`vm.nr_hugepages=1024`, `vm.hugetlb_shm_group=0`). `vyos-1x` diverts `80-vpp.conf` in its preinst, so the file is never applied. | Intentional upstream; cosmetic | No change needed. The `.dpkg-new` suffix keeps `systemd-sysctl` from reading it. |

## Sysctl configuration files

The table compares the files in `/etc/sysctl.d`, `/usr/lib/sysctl.d` and
`/etc/sysctl.conf`. VyOS's own files (`30-vyos-router.conf`,
`31-vyos-addr_gen_mode.conf`, `32-vyos-podman.conf`) and
`99-ls1046a-quiet-console.conf` are byte-identical on both channels.

| Item | `rolling` | `trixie` | Class |
|---|---|---|---|
| `fs.protected_hardlinks/symlinks/regular/fifos` = 1/1/2/1 | `usr/lib/sysctl.d/99-protect-links.conf` (procps) | `etc/sysctl.d/50-debian-defaults.conf` (this repo, `board/scripts/50-debian-defaults.conf`) | Intentional: Debian 13 moved them to `linux-sysctl-defaults`, which the image does not install. Same values. |
| `net.ipv4.ping_group_range` | unset (kernel default `1 0`, so nobody) | `0 2147483647` (same file) | Intentional: replaces the `cap_net_raw` file capability that Debian 13 dropped from `ping`. Every user can open ICMP datagram sockets, which matches the Debian and Fedora default. |
| `kernel.core_pattern` | `/var/core/core-%e-%p-%t` | `usr/lib/sysctl.d/10-coredump-debian.conf` sets `core`, then `30-vyos-router.conf` overrides it with `/var/core/core-%e-%p-%t` | Expected: the file is ordered before VyOS's and loses. |
| `/etc/sysctl.conf` and `99-sysctl.conf` symlink | present (empty) | absent | Expected: procps 4.0.4 removes them. Nothing in the repo or in `vyos-1x` writes `/etc/sysctl.conf`. |
| `kernel.pid_max = 4194304` | `50-pid-max.conf` | `50-pid-max.conf` | Same. |
| systemd `DefaultLimitCORE=0:infinity`, `limits.d` core 0/infinity | absent | `usr/lib/systemd/system.conf.d/10-coredump-debian.conf`, `etc/security/limits.d/10-coredump-debian.conf` | Expected (Debian 13 systemd): the soft core limit becomes 0. The VyOS `core_pattern` only applies when a process raises its own limit. |

A file diff cannot see defaults that come from the kernel itself, because no
file sets them. Those values need the board-side `sysctl -a` comparison.

## File capabilities

| Binary | `rolling` | `trixie` | Class |
|---|---|---|---|
| `/usr/bin/ping` | `cap_net_raw=ep` | none | Expected (Debian 13 `iputils-ping`); covered by `ping_group_range`. |
| `/usr/sbin/etherwake` | none | `cap_net_raw=ep` | Expected (Debian 13 package postinst). Low risk: it can only send Wake-on-LAN frames. |

The other 18 entries match exactly: `arping`, `date`, `fping`, `ip`, `kmod`,
`mtr-packet`, `owping`, `powstream`, `tcpdump`, `twping`, `squid/pinger`,
`arp`, `conntrack`, `ethtool`, `radius_shell`, `sysctl`, `tc` and the two
`xtables` multi-binaries.

## Setuid and setgid binaries

Owners and groups were resolved against each image's own `/etc/passwd` and
`/etc/group`. Using the host's name service gives wrong names here.

| Binary | `rolling` | `trixie` | Class |
|---|---|---|---|
| `/usr/lib/aarch64-linux-gnu/utempter/utempter` (setgid `utmp`) | present | absent | Expected: `libutempter0` is no longer pulled in on Debian 13. It is one privileged binary fewer. |

The other 29 setuid/setgid files are identical in path, mode and owner,
including `vyos-cfg-overlay-helper`, `vyos-op-run`, `sudo`, `pppd`, `pppoe`
and `lldpcli`.

## Users and groups

`trixie` adds the system user and group `fastnetmon` (see S3) and the group
`clock`, which systemd 257 uses for `/dev/rtc`. No login shells changed.

## systemd units

`/lib` → `/usr/lib` symlink target changes (the Debian 13 merged-`/usr`
layout) are left out below. All `/etc/systemd/system/*.d/` drop-ins written
by VyOS and this repository are byte-identical on both channels.

| Change on `trixie` | Class | Note |
|---|---|---|
| `irtt.service` enabled by Debian and masked in `/etc` | Intentional (`data/hooks/99-mask-services.chroot`) | `flent` pulls in `irtt`, whose server would listen on UDP 2112. The mask wins over the enable link. |
| `usr-lib-live-mount.mount` in `/etc/systemd/system` plus a `local-fs.target.wants` link | Intentional (`board/systemd/usr-lib-live-mount.mount`) | Restores `/usr/lib/live/mount`, which Debian 13 live-boot no longer binds. |
| `/usr/share/dbus-1/system.d/systemd-localed-read-only.conf` removed | Intentional (same hook) | Lets `system option time-format` use `localectl`. |
| `sshd-keygen.service` wanted by `ssh.service`, `ssh.socket`, `sshd.service` and `sshd@.service` | Expected (OpenSSH `10.6p2-1+vyos0` packaging) | `ConditionFirstBoot=yes`; it only runs `ssh-keygen -A` for missing keys. VyOS manages host keys as before. |
| `lastlog2-import.service`, `wtmpdb-update-boot.service` | Expected | See S5. |
| `grub-common.service` in `multi-user.target` and the sleep targets | Expected | Inert: `ConditionPathExists=/boot/grub/grub.cfg` fails on this U-Boot board. |
| `mdmonitor.service.wants/mdcheck_{start,continue}.timer`, `mdmonitor-oneshot.timer`; `mdadm-shutdown.service` removed | Expected (mdadm 4.4) | They only run with an md array. |
| `audit-rules.service` | Expected (auditd 4.x split) | |
| `sysstat-rotate.timer` | Expected | |
| `tmp.mount` in `usr/lib/.../local-fs.target.wants` | Expected | See S4. |
| `ldconfig.service`, `systemd-hwdb-update.service`, `systemd-journal-catalog-update.service`, `systemd-update-done.service` in `sysinit.target.wants` | Expected (systemd 257) | `ConditionNeedsUpdate=/etc`. They run once on the first boot of each new image and add a few seconds to that boot. |
| `systemd-tpm2-setup*`, `systemd-pcrmachine`, `systemd-pcrextend.socket`, `systemd-pcrlock.socket`, `systemd-creds.socket`, `systemd-sysext.socket`, `systemd-hostnamed.socket`, `systemd-hibernate-clear` | Expected (systemd 257) | TPM units have a TPM condition (the board has no TPM). The sockets are activated on demand. |
| `systemd-journald-audit.socket` | Same on both | Masked in `/etc` on both channels. |
| Removed from `usr/lib` wants: `cryptsetup.target`, `veritysetup.target`, `integritysetup.target`, `remote-cryptsetup.target`, `systemd-repart.service`, `systemd-update-utmp*` | Expected | |
| `ssh-agent.socket` and `keyboxd.socket` user units | Expected | Only active in user sessions. |
| systemd presets add `enable` lines for `systemd-networkd-wait-online`, `systemd-sysext`, `systemd-confext`, `systemd-homed-activate`, `systemd-mountfsd.socket`, `systemd-nsresourced.socket`, `systemd-journald-audit.socket`, and `disable suricata.service` | Expected | Presets act only on `systemctl preset`. None of these appear as enable links in the image except where listed above. |

Masked units: `trixie` drops the `usr/lib` masks for `kexec.service`,
`mdadm.service`, `mdadm-waitidle.service`, `rc.service` and `rcS.service`,
because Debian 13 no longer ships those SysV-generated names. It adds the
`irtt.service` mask. Both channels mask `acpid`, `fancontrol`,
`vyos-grub-update`, `systemd-journald-audit.socket` and the `gpg-agent` user
sockets.

## Security-relevant configuration

| File | Change on `trixie` | Class |
|---|---|---|
| `pam.d/sshd` | `pam_env user_readenv=1` becomes `pam_env` without user env files | Expected; tightens behaviour. |
| `pam.d/common-session` | adds `pam_umask`, `pam_wtmpdb skip_if=sshd`, `pam_lastlog2` | Expected |
| `ssh/sshd_config` (effective lines) | `AcceptEnv` adds `COLORTERM NO_COLOR` | Expected |
| `/etc/dropbear/dropbear_{rsa,ecdsa,ed25519}_host_key.pub` | present; private keys absent; `dropbear.service` not enabled | Expected but untidy: Debian 13 `dropbear` postinst writes `.pub` files, and the private keys are removed by the build. No secret ships. The orphan public keys would not match any key generated later. |
| `etc/credstore`, `etc/credstore.encrypted` | new empty directories, mode 0700 | Expected (systemd 257) |

## Package set

`rolling` lists 809 packages and `trixie` 824. Most of the difference is the
Debian 13 `t64` library rename and soname bumps. Packages that change
behaviour or the security surface:

| Package | `rolling` | `trixie` | Class |
|---|---|---|---|
| `openssh-server` | `1:9.2p1-2+deb12u10` | `1:10.6p2-1+vyos0` | Intentional (custom build). OpenSSH 10 removes DSA. |
| `openssl` / `libssl3(t64)` | `3.0.22-1~deb12u2+vyos1` | `3.5.10-1~deb13u1`, plus `openssl-provider-fips` and `openssl-provider-legacy` | Expected; PQ-capable TLS (see `specs/pq5-openssl-35-evaluation.md`). |
| `strongswan` | `6.0.7-1+vyos0` | `6.2.0-3+vyos0` | Intentional (custom build) |
| `wireguard-tools` | `1.0.20210914-1+b1` | `1.0.20260223-2+vyos0` | Intentional (custom build) |
| `systemd` | `252.39` | `257.13` | Expected |
| `sudo` | `1.9.13p3` | `1.9.16p2` | Expected |
| `pdns-recursor` | `4.8.8-1+deb12u1+vyos0` | `5.4.9` | Expected; covered by the `T9806` plan. |
| `haproxy` | `3.0.29` (bpo) | `3.4.10` | Expected |
| `iptables` | `1.8.9` | `1.8.11` | Expected |
| `nftables`, `iproute2`, `frr`, `vpp`, `podman`, `openvpn`, `vyos-1x` | | identical versions | VyOS-pinned on both channels |
| `fastnetmon` | `1.2.4` | `1.2.9`, non-root | See S3 |
| `irtt` | absent | present, masked | Intentional |
| `wtmpdb`, `lastlog2`, `libpam-wtmpdb`, `libpam-lastlog2` | absent | present | Expected (S5) |
| `gpgv` → `sqv` (APT signature verification) | | | Expected |
| `busybox` → `busybox-static`; `dracut-install`, `initramfs-tools-bin` | | | Expected (initramfs-tools 0.148) |
| `grub-efi-arm64-unsigned` | absent | present | Expected dependency; unused on U-Boot |
| `python3` | `3.11.2` | `3.13.5`, plus `python3-legacycrypt` | Expected |

## Kernel modules and kernel configuration

`modules.txt` lists 1403 files on `rolling` and 1436 on `trixie`. Both carry
the same out-of-tree set: `fdo`, `ipoe`, `ipt_NETFLOW`, `jool`,
`jool_common`, `jool_siit`, `nf_conntrack_rtsp`, `nf_nat_rtsp` and
`vlan_mon`.

| Difference | Class |
|---|---|
| `nfnetlink` module gone: `CONFIG_NETFILTER_NETLINK` is `y` on 7.4 (was `m`) | Expected (selected built-in) |
| `at24` moved from `drivers/misc/eeprom` to `drivers/nvmem`; `sdio_uart` moved to `drivers/tty/serial` | Expected (upstream move) |
| `aes-ce-cipher`, `polyval-ce`, `sha3-ce`, `aes_ti`, `ansi_cprng`, `fcrypt`, `michael_mic`, `nhpoly1305`, `pcbc`, `polyval-generic`, `sha3_generic`, `qcrypto`, `qcom-rng` gone; `crypto/sha3`, `crypto/rng`, `lib/crypto/{libsha3,libnh,gf128mul}` added | Expected (7.x crypto library consolidation) |
| Legacy NICs `acenic`, `s2io`, `hamachi`, `yellowfin`, `moxa`, `vub300`, `apds990x` gone | Expected (removed upstream) |
| New Qualcomm clock, Tegra pinctrl and power-sequencing drivers | Expected (generic arm64 config) |
| `CONFIG_CRYPTO_DEV_FSL_CAAM_PRNG_API` gone; `CAAM_RNG_API=y` and `CAAM_CRYPTO_API_QI=y` unchanged | Expected; the CAAM hwrng and the QI crypto path are unaffected |
| `CONFIG_PHY_FSL_LYNX_10G=n` is a new upstream symbol; this repository's `PHY_FSL_LYNX_10G_CDR=y` is still applied | Review item for the kernel owner: decide whether the mainline Lynx 10G SerDes driver should replace or coexist with the CDR patch. No change is proposed here. |
| `CONFIG_BLK_CGROUP` `n` → `y` | Expected (selected) |
| `CONFIG_STRICT_DEVMEM=n` | Intentional on both channels (`01-extras.config`, DPDK DPAA PMD) |
| `CONFIG_PREEMPT_LAZY=y` replaces `CONFIG_PREEMPT_NONE=y` as the default dynamic mode | S1 |

## TX-1: reproducibility of two same-source `trixie` builds

The two builds from `trixie` `b0bdc613` have byte-identical `packages.txt`,
`modules.txt` and `dpkg-status`. The squashfs trees hold the same 54,529
paths with identical modes and owners. Of the 50,364 regular files, 15
differ:

| Path | Cause | Class |
|---|---|---|
| `etc/os-release`, `opt/vyatta/etc/version`, `usr/share/vyos/version.json` | build-version stamp | By design |
| `etc/mdadm/mdadm.conf` (and the copy inside `boot/initrd.img-7.4.0-1-vyos`) | `mkconf` writes the build timestamp in a comment | Non-reproducible, harmless |
| `boot/initrd.img-7.4.0-1-vyos` | only `mdadm.conf` differs inside the initramfs | Follows from the line above |
| `etc/shadow`, `etc/shadow-` | `lastchg` day field (build day); password hashes identical | Non-reproducible (`SOURCE_DATE_EPOCH` not honoured) |
| `etc/dropbear/*.pub` | random host keys generated during package install | Non-reproducible, no secret ships |
| `etc/nvme/hostid` | random per build | Non-reproducible; one NVMe-oF host ID is shared by every install of the same ISO |
| `etc/wide-dhcpv6/dhcp6cctlkey` | random per build (also on `rolling`) | Non-reproducible. The `dhcp6ctl` key is the same on every install of the same ISO. Low risk because the control socket is local. Regenerating it at first boot is optional hardening. |
| `var/lib/dpkg/info/vyos-http-api-tools.md5sums` | the package (`2.9+mcp1`) is rebuilt every run, and the gzip mtime in `changelog.gz` changes | Non-reproducible package build |
| `usr/lib/python3/dist-packages/vyos/xml_ref/__pycache__/cache.cpython-313.pyc` | bytecode generated during the build | Non-reproducible |
| `var/lib/containers/cache/blob-info-cache-v1.sqlite` | podman cache written during the build | Non-reproducible; could be removed from the image |

The kernel image, `System.map`, all modules (including `fdo.ko`), the device
tree and every other binary are identical. Outside the squashfs,
`EFI/boot/bootaa64.efi`, `efi.img`, `boot/grub/efi.img`, `.disk/info`,
`.disk/mkisofs`, `isolinux/menu.cfg`, `sha256sum.txt`, `version.json` and the
two `live/initrd.img*` files also differ. The GRUB EFI binary and the FAT
images embed build timestamps.

Verdict: functionally reproducible. Every difference is a timestamp, a
version stamp, random per-build key material or a build cache. None changes
the code that runs. For bit-for-bit output, set `SOURCE_DATE_EPOCH`
through live-build and `mkconf`, cache `vyos-http-api-tools` like the other
pinned packages, delete the podman blob cache and the `.pyc` before
squashing, and generate `nvme/hostid` and `dhcp6cctlkey` at first boot.

Not covered: a same-source pair for `rolling` (no two local `rolling` builds
share a commit) and the `TX-2` scratch chroot rebuild.

## Open decision

Preemption model on Linux 7.4 (S1). Linux 7.4 on arm64 offers no way back to
`none` or `voluntary`, either at build time or at run time. The choice is
between `lazy`, the current default, and `full`. Recommendation:

- Keep `lazy`.
- Change the `trixie` fragment to request it explicitly.
- Have `TX-5` measure `lazy` against the `rolling` `none` baseline on the
  forwarding and WireGuard paths before `TX-7`.

## Still needed on the board

These need a booted image of each channel on the same board with the same
config. They are read-only and none needs a cold boot:

- `sudo sysctl -a` on both channels, diffed, to cover kernel defaults that no
  file sets (6.18 vs 7.4).
- `findmnt /tmp` (S4) and `systemctl is-active fastnetmon` on `rolling` (S3).
- `systemctl --failed` and `systemd-analyze blame | head` on the first and
  second boot of a fresh `trixie` image, to see the `ConditionNeedsUpdate`
  units.
- `ping -c1 <gateway>` as the `vyos` user, `who`, `last`, and the VyOS
  login-history op-mode commands (S5).
- `cat /sys/kernel/debug/sched/preempt` on both channels to confirm the
  active preemption mode (S1).
- `grep -A3 stdrng /proc/crypto` to confirm a default crypto RNG still
  registers on 7.4.
