# Build the single LS1046A image and install it on the live board
**Version 1.1.0** · 2026-06-14 · HADS 1.0.0

> Part of the FDO (formerly ASK2) documentation set. Execution plan: [`plans/FDO-MASTER-PLAN.md`](FDO-MASTER-PLAN.md) (single authoritative). Architecture index: `specs/fdo-rewrite-spec.md`.

> **Single-image model (2026-06-14):** the historical per-flavor `FLAVOR=ask`
> build path has been **retired**. There is now **one** ISO
> (`vyos-<version>-arm64.iso`) that ships every dataplane — mainline
> DPAA, VPP AF_XDP and `fdo.ko`. Install that one image and **enable FDO at
> runtime** per interface and IP family with
> `set interfaces ethernet eth<n> offload ipv4|ipv6` (there is no legacy offload keyword;
> supersedes the retired `set system offload ask` global knob, formerly ASK2). Since
> 2026-10-16 the factory default config enables `offload ipv4 ipv6` on eth1–eth4
> plus a hardware flowtable; this applies only to fresh installs and live boots,
> and `add system image` keeps the existing config (see `CLI-AND-TOOLS.md`). Where the
> text below historically said "build a `FLAVOR=ask` ISO", read "build the
> single image"; where it said `latest-ask.iso`, read `latest.iso`.

---

## AI READING INSTRUCTION

Read `[SPEC]` and `[BUG]` blocks for authoritative facts.
Read `[NOTE]` only if additional context is needed.
`[?]` blocks are unverified — treat with lower confidence.

---

## 1. OVERVIEW

**[SPEC]**
End-to-end recipe, three stages:
- Build the single LS1046A ISO on this Cobalt 100 ARM64 VM.
- Publish it to the LXC 200 HTTP relay.
- Install it on the running LS1046A board via `add system image <url>`, then
  enable the offload at runtime per interface with
  `set interfaces ethernet eth<n> offload ipv4|ipv6` (already on for eth1–eth4
  in the factory default config of fresh installs).

**[SPEC]**
- The HTTP relay on LXC 200 is a systemd service (`tftp-http.service`, rooted at `/srv/tftp/`, listening on `:8080`).
- It survives reboots and replaces the ad-hoc interactive `python3 -m http.server`.

---

## 2. TL;DR

**[SPEC]**
```bash
# PREFERRED (2026-10-05): CI on the self-hosted runner, then deploy (§5a)
gh workflow run "VyOS LS1046A build (self-hosted)" --ref rolling
#   ... wait for success, then run the §5a deploy steps to lxc200

# Then on the running board (operator only — the agent never runs this;
# lab DUT is vyos@192.168.1.185):
add system image http://192.168.1.137:8080/iso/latest.iso
# or pin to a specific build:
add system image http://192.168.1.137:8080/iso/vyos-<version>-arm64.iso

# After install completes:
set system image default-image vyos-<version>-arm64
reboot

# Enable the FDO offload at runtime on an upgraded config (fresh installs
# already carry it on eth1-eth4; the flowtable is in CLI-AND-TOOLS.md):
set interfaces ethernet eth3 offload ipv4
set interfaces ethernet eth3 offload ipv6
commit ; save
```

---

## 3. ARCHITECTURE

**[SPEC]**
```mermaid
flowchart LR
    A[Cobalt 100 ARM64 VM<br/>native build host] -->|bin/dev-build.sh iso| B[bin/local-build.sh<br/>= same CI chain]
    B --> C[vyos-*-arm64.iso<br/>~300–400 MB]
    C -->|rsync over ssh| D[LXC 200 / 192.168.1.137<br/>/srv/tftp/iso/]
    D -->|HTTP :8080| E[LS1046A board<br/>192.168.1.190<br/>add system image]
    E --> F[eMMC mmcblk0p3<br/>new /boot/&lt;image&gt;/]
```

**[SPEC]**
Two artefact paths coexist on `/srv/tftp/`; the same HTTP daemon (rooted at `/srv/tftp/`) serves both:

| Path on LXC 200 | Purpose | Consumer |
|---|---|---|
| `/srv/tftp/vmlinuz`, `initrd.img`, `mono-gw.dtb`, `filesystem.squashfs` | TFTP / live-boot dev loop | Board's U-Boot `dev_boot` / `dev_boot_live` (kernel hot-iteration) |
| `/srv/tftp/iso/<name>.iso` | Full image install | `add system image http://…` from inside running VyOS |

---

## 4. ONE-TIME SETUP

**[NOTE]**
These steps have already been done; documented here for reproducibility.

### 4.1 LXC 200 HTTP service

**[SPEC]**
`/etc/systemd/system/tftp-http.service` on `lxc200` (= 192.168.1.137):

```ini
[Unit]
Description=Static HTTP server for VyOS LS1046A dev-loop (squashfs + ISO downloads)
Documentation=https://github.com/mihakralj/vyos-ls1046a-build
After=network-online.target
Wants=network-online.target

[Service]
Type=exec
WorkingDirectory=/srv/tftp
ExecStart=/usr/bin/python3 -m http.server 8080 --bind 0.0.0.0 --directory /srv/tftp
Restart=on-failure
RestartSec=5
ProtectSystem=strict
ReadOnlyPaths=/srv/tftp
PrivateTmp=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
```

Enabled and active. Verify with:

```bash
ssh lxc200 'sudo systemctl is-active tftp-http && curl -sI http://localhost:8080/iso/ | head -1'
```

### 4.2 `/srv/tftp/iso/` directory

**[SPEC]**
```bash
ssh lxc200 'sudo install -d -m 0755 -o admin -g admin /srv/tftp/iso'
```

---

## 5a. CI BUILD AND DEPLOY (preferred)

**[SPEC]** Use the CI workflow for every image that goes onto a board.
`bin/dev-build.sh iso` (§5) builds the **dirty working tree** and differs from
CI in several ways (2026-10-04 findings):
- it exports `CC="ccache gcc"`;
- it has no minisign secret, so it writes a 10-byte `fake sign` `.minisig`
  and `add system image` signature verification fails;
- it rewrites `latest.iso` without its sidecar.

```bash
# 1. commit + push, then dispatch (workflow_dispatch only)
gh workflow run "VyOS LS1046A build (self-hosted)" --ref rolling
gh run list --workflow "VyOS LS1046A build (self-hosted)" --limit 1

# 2. download the artifact (-R is needed outside a git checkout)
A=$(gh api repos/mihakralj/vyos-ls1046a-build/actions/runs/<run-id>/artifacts --jq '.artifacts[0].name')
gh run download <run-id> -R mihakralj/vyos-ls1046a-build -n "$A" -D /tmp/ci-iso

# 3. publish to lxc200 and refresh BOTH aliases (ISO and .minisig)
V=$A.iso
rsync -a --rsync-path='sudo rsync' -e "ssh -i ~/.ssh/admin_key" \
  /tmp/ci-iso/$V /tmp/ci-iso/$V.minisig admin@192.168.1.137:/srv/tftp/iso/
ssh -i ~/.ssh/admin_key admin@192.168.1.137 "cd /srv/tftp/iso && \
  sudo ln -sfn $V latest.iso && sudo ln -sfn $V.minisig latest.iso.minisig && \
  sha256sum latest.iso.minisig $V.minisig"     # the two hashes must match
curl -sI http://192.168.1.137:8080/iso/latest.iso | head -1   # HTTP/1.0 200 OK
```

The CI `.minisig` is a real 341-byte signature. Only `latest.iso` is an alias
(no per-flavor aliases).

## 5. THE LOCAL BUILD COMMAND — `bin/dev-build.sh iso` (not for board images)

**[SPEC]**
- The `iso` subcommand wraps the full CI chain (`bin/local-build.sh`) and the LXC-200 publish step.

```bash
bin/dev-build.sh iso
```

**[SPEC]**
What it does, in order:
1. Re-invokes under `sudo` if not already root (`local-build.sh` installs apt build-deps).
2. Verifies LXC 200 is reachable over SSH with the dev key.
3. Cleans stale ISOs at the repo root so the post-build `ls` picks up exactly one new artefact.
4. Runs `bin/local-build.sh` — the same ~15-step chain as `auto-build.yml` on CI:
   - `ci-set-version.sh` (reads `version.json` for the next build number)
   - clone `vyos-build`
   - `ci-setup-vyos1x.sh` (patches vyos-1x)
   - `ci-setup-kernel.sh` (kernel config + patches + Mono DTB)
   - `ci-compile-mono-dtb.sh`
   - `ci-setup-vyos-build.sh` (stages the single image's chroot; installs `board/vyos-config/config.boot.dhcp` as the factory `config.boot.default`, which enables `offload ipv4 ipv6` on eth1–eth4)
   - `ci-build-packages.sh` (kernel + vyos-1x)
   - `ci-pick-packages.sh`
   - `ci-install-extra-packages.sh`
   - `ci-build-iso.sh` (live-build + isohybrid)
5. rsyncs the resulting ISO (`vyos-<v>-arm64.iso` + its `.minisig` if produced) to `admin@192.168.1.137:/srv/tftp/iso/<name>.iso`.
6. Refreshes the stable alias symlink `/srv/tftp/iso/latest.iso → <name>.iso` so dev workflows can hit a stable URL without knowing the exact version.
7. Prints the exact `add system image` command to copy-paste into the board's CLI.

**[SPEC]**
Build wall time on the Cobalt 100:

| Cache state | Wall time |
|---|---|
| Cold (first run; clones vyos-build, builds vyos-1x, builds kernel from scratch) | ~40 min |
| Warm (vyos-1x .deb cache hit, kernel ccache hit) | ~7 min |

- The kernel ccache and vyos-1x .deb cache live under `/tmp/vyos-1x-cache/` and the user's `~/.ccache/` respectively. Both survive reboots on this VM.

---

## 6. INSTALLING ON THE BOARD

**[SPEC]**
Once the ISO is on `/srv/tftp/iso/`, from the running VyOS operational shell on 192.168.1.190:

```bash
# From the running VyOS operational shell on 192.168.1.190
add system image http://192.168.1.137:8080/iso/latest.iso

# VyOS will:
#   1. curl the ISO to /tmp
#   2. loop-mount the ISO9660 (PVD at byte 32768 is the same as for USB install)
#   3. copy /live/filesystem.squashfs to /boot/<new-image>/<new-image>.squashfs
#   4. copy vmlinuz, initrd.img, /mono-gw.dtb to /boot/<new-image>/
#   5. write /boot/grub/grub.cfg (which the U-Boot path ignores) and
#      /boot/vyos.env (which U-Boot DOES read — points at new image name)
#   6. ask whether to set the new image as default

# Confirm install:
show system image

# Optional: explicitly pick it (the install prompt already does this if
# you answered "yes"):
set system image default-image vyos-<version>-arm64

# Reboot to land on the new image:
reboot
```

---

## 7. VERIFYING THE NEW IMAGE HAS FDO BITS

**[SPEC]**
After reboot, run:

```bash
sudo /usr/local/bin/fdo-check    # if installed in the ISO
# or, if fdo-check is not in the ISO yet:
scp /home/vyos/vyos-ls1046a-build/board/scripts/fdo-check vyos@192.168.1.190:/tmp/fdo-check
ssh vyos sudo /tmp/fdo-check
```

**[NOTE] Historical probe table (ASK 1.x kernel patches; ASK 1.x / ask20 in this historical record refers to the early prototype replaced by FDO; the numbered patches below were superseded when the FMan PCD subsystem moved into the common board stack, patches 0092–0164). For current state of each probe see `plans/FDO-MASTER-PLAN.md` §1. The legacy ASK-1.x kernel component names (`fmd_host_cmd`, `askd.service`, `ask-cli`) are retained here for archaeological cross-reference only — none of them exist in the current single-image build.**

**[SPEC]**
What historically changed once offload was engaged (ASK2 in this historical record = FDO):

| Probe | offload disabled | offload engaged (`set interfaces ethernet eth<n> offload ipv4\|ipv6`) |
|---|---|---|
| `caam_qi_ext_consumer_register` in kallsyms | absent | **present** (patch 0001) |
| `ethtool -k eth0 \| grep hw-tc-offload` | `off [fixed]` | **`on [fixed]`** (patch 0002) |
| `fmd_host_cmd` in kallsyms | absent | **present** (patch 0003) |
| `/sys/kernel/debug/fman_pcd/muram_budget` | absent | **present** (patch 0004) |
| `fman_pcd_kg_scheme_create` etc. in kallsyms | absent | **present** (PRs 14b–14f bodies, 0005–0023) |
| `/sys/module/ask`, `genl_family 'ask'` (ASK2 in this historical record; now `/sys/module/fdo`, `genl_family 'fdo'`) | absent | **TBD** — historical ask20 bring-up (superseded by `fdo.ko`) |
| `askd.service`, `ask-cli`, `set system ask` CLI (historical ASK 1.x) | absent | **TBD** — historical prototype |

**[NOTE]**
Historical note. Today `fdo.ko` ships in every image and the `offload ipv4|ipv6` leaves engage it; `fdo-check` is installed at `/usr/local/bin/fdo-check`.

---

## 8. TROUBLESHOOTING

**[BUG] Build fails at "Install host base deps" (no sudo)**
- Symptom: build fails at the host base-deps install step with a permission error.
- Cause: the user isn't in `sudoers` with `NOPASSWD` for the apt steps (`bin/dev-build.sh iso` re-invokes itself under `sudo` automatically, but a manual root run can still hit permission errors elsewhere).
- Fix: grant the user `NOPASSWD` sudo for the apt build-dep steps, then re-run.

**[BUG] `add system image` returns "Could not connect to …"**
- Symptom: `add system image` cannot reach the relay.
- Cause: the `tftp-http` service on lxc200 is down or not listening on `:8080`.
- Fix: verify from the board and lxc200, then restart the unit:
  ```bash
  curl -sI http://192.168.1.137:8080/iso/ | head -1   # expect: HTTP/1.0 200 OK
  ```
  On `lxc200`:
  ```bash
  sudo systemctl status tftp-http      # should be active (running)
  sudo ss -tlnp | grep :8080
  ```
  If dead: `sudo systemctl restart tftp-http` and inspect `journalctl -u tftp-http -n 50`.

**[BUG] `add system image` succeeds but board boots into old image**
- Symptom: install completes, but the board reboots into the previous image.
- Cause: `/boot/vyos.env` (what U-Boot reads, NOT `/boot/grub/grub.cfg`) was not updated by patch `vyos-1x-011-vyos-env-boot.patch`.
- Fix: on the board, inspect and rewrite `vyos.env`:
  ```bash
  cat /boot/vyos.env                                    # vyos_image=<image>
  ls /boot/                                             # one dir per image
  sudo /usr/local/bin/vyos-postinstall                  # rewrites vyos.env
  sudo reboot
  ```

**[BUG] "No ISO matching vyos-\*-arm64.iso"**
- Symptom: the post-build step finds no ISO.
- Cause: `local-build.sh` did not produce an ISO because a prior step (the ISO step is last) failed.
- Fix: scroll up for the failing step. Common culprits:
  - `ci-build-packages.sh` fails because vyos-1x patches don't apply cleanly → run `bin/ci-setup-vyos1x.sh` standalone to see the patch error.
  - `ci-build-iso.sh` fails in live-build because a chroot hook errored → check `vyos-build/build/build.log` or the most recent `*.log` under `vyos-build/build/`.

**[BUG] `latest.iso` symlink points to an old ISO**
- Symptom: the stable alias resolves to a stale or missing ISO.
- Cause: the publish step's `ln -sfn '$iso_name' /srv/tftp/iso/latest.iso` target was renamed or deleted manually, so the symlink dangles.
- Fix: remove the symlink or re-run `bin/dev-build.sh iso`.

---

## 9. CLEANUP / GARBAGE COLLECTION

**[SPEC]**
- `/srv/tftp/iso/` accumulates one ISO per build (~300 MB each).
- To keep only the 3 newest:

```bash
ssh lxc200 'cd /srv/tftp/iso && ls -1t vyos-*-arm64.iso 2>/dev/null | tail -n +4 | xargs -r sudo rm -v'
```

**[SPEC]**
Or nuke everything and rebuild (the `tftp-http.service` keeps serving the empty directory; the next `bin/dev-build.sh iso` repopulates it):

```bash
ssh lxc200 'sudo rm -f /srv/tftp/iso/*.iso /srv/tftp/iso/*.minisig /srv/tftp/iso/latest-*.iso'
```
