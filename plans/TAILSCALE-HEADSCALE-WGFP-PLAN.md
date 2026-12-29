# Tailscale and Headscale on VyOS Frontier

**Status: Phase 1 (shared-port WGFP RX punt and scoped `wgfp_revoke`), Phases
2A–2C (packaging, client CLI, standalone Headscale), Phases 3a–3d (hybrid
kernel handshake, fail-closed `table inet ts_acl` policy enforcement with
bidirectional established-flow revocation, `sharedsock` direct UDP port
sharing, native loopback-bound MagicDNS and link-bound TSMP/diagnostic ICMP,
and VyOS `vpn tailscale backend kernel`), and Phase 4 (`vyos.wgfp` serialized
`wgfp_peer` reconciler, `vpn tailscale dataplane wgfp enable`, and `show vpn
tailscale offload`) are implemented on `rolling` and `trixie` and verified in
host and QEMU E2E suites. Mode C (2E co-located edge hub), DUT checks, the
cold-DUT WGFP soak and exact-ISO qualification remain open.** Both pipelines ship the packages inert on `rolling`
(Debian 12) and `trixie` (Debian 13). Each service starts only when its
corresponding VPN configuration is committed.
Keep one image per channel. The proposed default client is `vpn tailscale
backend userspace`: stock `tailscaled` with `wireguard-go` and a Linux TUN named
`tailscale0`, **not** `--tun=userspace-networking` (no TUN).

On the NXP LS1046A, the WireGuard Fast Path (WGFP) uses DPAA1 for steering
and Cortex-A72 NEON for packet encryption, not a CAAM crypto offload.
[Kernel setup](../bin/ci-setup-kernel.sh) builds WireGuard and conntrack in.
Neither the kernel backend experiment nor WGFP blocks the stock release.

| Mode | What the operator configures | Required result |
| --- | --- | --- |
| A: client/router | `vpn tailscale` with Tailscale SaaS or external Headscale | Host access, direct and relayed connectivity; subnet routing and exit-node use/advertisement only when explicitly configured and authorized. |
| B: coordination server | `vpn headscale` | Independent HTTPS service with persistent identity, policy and registrations; optional embedded DERP/STUN. No local client required. |
| C: edge hub (experimental, 2E) | Both, with `control-plane use-local-headscale` | Independently gated. Headscale becomes ready before local enrollment. Neither control reachability nor bootstrap DNS depends on the tunnel. No implicit routing grants or acceleration. |

[Headscale upstream does not support co-location](https://headscale.net/stable/about/faq/)
with a Tailscale client on the same host; subnet routing, relays and MagicDNS
can fail. Do not expose Mode C until its independent tests pass. Modes A and B
do not depend on it.

```mermaid
flowchart LR
    V["VyOS commit"] --> H["Headscale (optional)"]
    V --> T["tailscaled"]
    H -. "local coordination" .-> T
    C["SaaS or external Headscale"] -. "alternative" .-> T
    T --> U["Default: wireguard-go + TUN"]
    T --> K["Experimental: kernel WireGuard"]
    U --> S["Linux routing and VyOS firewall"]
    K --> S
    K -->|"Eligible direct flows only, after qualification"| W["Opt-in WGFP"]
```

## Phase 0: evidence and dependencies

This is a source and artifact review, not a DUT result. The
[VPN package pins](../data/vpn-packages.json) are shared by both channels,
independent of their VyOS and Debian feed policies. Record the exact ISO hash
for every qualification result.

| Evidence | Design consequence |
| --- | --- |
| Tailscale [v1.106.7 `tailcfg`](https://github.com/tailscale/tailscale/blob/v1.106.7/tailcfg/tailcfg.go) identifies capability 152 as hybrid post-quantum handshake support. [Headscale v0.29.8](https://github.com/juanfont/headscale/releases/tag/v0.29.8) fixes per-peer capability reporting in [juanfont/headscale#3724](https://github.com/juanfont/headscale/pull/3724). | Require that fix for managed Headscale. It does **not** establish kernel compatibility. Keep upstream negotiation and security policy intact; no capability override or forced downgrade. If either control plane or a required peer cannot interoperate, keep the stock backend. |
| The tagged [`linuxfw` runner](https://github.com/tailscale/tailscale/blob/v1.106.7/util/linuxfw/nftables_runner.go) and [`osrouter`](https://github.com/tailscale/tailscale/blob/v1.106.7/wgengine/router/osrouter/router_linux.go) include native-endian marks, a nil-table guard and checks of effective netfilter state. See [tailscale/tailscale#11803](https://github.com/tailscale/tailscale/issues/11803) and [tailscale/tailscale#19885](https://github.com/tailscale/tailscale/issues/19885). | Test actual ARM64 marks, missing connmark support and failed rule setup. Issue closure is not a router test. |
| [Headscale v0.29.9](https://github.com/juanfont/headscale/releases/tag/v0.29.9) publishes `headscale_0.29.9_linux_arm64.deb` and checksums. [v0.30.0-beta.1](https://github.com/juanfont/headscale/releases/tag/v0.30.0-beta.1) describes strict configuration, positional CLI arguments, gRPC removal and an irreversible migration. | Start with a tested 0.29.x pin containing the fix. Treat 0.30 as a separate port, not an automatically selected template. Require new schema/JSON fixtures, `headscale check all`, API migration and a restore rehearsal before changing trains. |

### Reviewed package provenance

- **Tailscale 1.106.6, built from source** ([pinned commit](https://github.com/tailscale/tailscale/tree/bd219a1824803eebe7d61aa7454d94c684f2d22d)):
  the kernel backend and WGFP need patches, so the vendor DEB is not used.
  The vendor binaries come from Tailscale's Go fork and an internal release
  repository and cannot be reproduced. [ci_vpn_packages.py](../bin/ci_vpn_packages.py)
  fetches the pinned commit, applies [the patch series](../data/tailscale/series),
  and builds `cmd/tailscale` and `cmd/tailscaled` with the pinned stock Go
  toolchain (version, URL, size and SHA-256 in the pin; `GOTOOLCHAIN=local`,
  `-mod=readonly` against upstream's `go.sum`, `GOSUMDB` on). It uses the
  vendor's flags (`CGO_ENABLED=0`, `GOARM64=v8.0`, `-trimpath`, tags
  `osusergo,netgo`) plus `-s -w` and version stamps. It packages upstream's
  units, defaults, `LICENSE` and `PATENTS` in the vendor layout without its
  maintainer scripts. Independent cold-cache builds are bit-identical; the
  pinned `files` hashes are the reviewed output, and any drift fails the build.
  Bump the `+frontierN` version and refresh `files` whenever the commit, toolchain
  or series changes.
- **Headscale 0.29.9 ARM64** ([release source](https://github.com/juanfont/headscale/tree/22e4ee9a40b2d2a2ed2c189c10465fbf2b197323)):
  the GitHub release asset digest and the same release's `checksums.txt` match
  the pinned asset. These are publisher evidence from one release, **not** an
  independently verified signature.
- Review changes to the URL, size, hash, Debian control fields, unit/install
  scripts, installed files and redistribution notices together. Tailscale
  depends on `iptables`; live-build disables recommended packages. Headscale
  declares no package dependencies. Headscale's stock maintainer scripts can
  enable the daemon, so install-time suppression alone does not make it dormant.
- Verify upstream provenance **when updating pins**. Each build checks the
  reviewed SHA-256, length and embedded Debian metadata (for Tailscale, the
  rebuilt payload), including on cache hits; it neither trusts a freshly
  downloaded key/checksum nor resolves versions against a moving index. If an
  upstream asset disappears, an intact digest-matched cache can still build;
  otherwise fail, never substitute.

Phase 2 can ship without Phase 1. Phase 3 requires a working stock reference;
Phase 4 requires the RX fix, stock reference, kernel backend and
[WGFP acceptance gates](FDO-WIREGUARD-FASTPATH-PLAN.md). Failure of an experiment
must not delay a working stock client or server.

## Phase 1: isolate the shared-port receive issue

**Scope.** In [fastpath.c](../kernel/common/files/drivers/net/wireguard/fastpath.c),
`wgfp_pst_rx_sync()` installs an RX record for a stack-observed outer UDP
5-tuple on a particular ingress. `wgfp_peer_frame()` dispatches a matching RX
frame to `wgfp_rx_frame()`. P6 (`wgfp_rx_fast_frame()`) declines non-DATA
messages and keepalives. P3 then sends valid, untagged, otherwise eligible UDP
directly to `wg_packet_receive()` without checking the payload type. This skips
`netif_receive_skb()` and therefore the `AF_PACKET` tap a shared socket needs.
DISCO from the current direct endpoint can be affected. STUN or Geneve from
another tuple normally takes the stack already; sharing the port alone is not
enough. VLAN/PPPoE non-P6 frames already return to the stack.

1. **Reproduce first.** Extend [the host RX harness](../tests/dut/wgfp_rx.c)
   driven by [wireguard_fastpath_rx.py](../tests/wireguard_fastpath_rx.py).
   Its current positive UDP fixture contains just three bytes (`wg!`): replace
   the positive fixture with a valid WireGuard message and keep the short case
   as a stack expectation. Show the missing punt with DISCO (`0x5453f09f92ac`)
   on the matching tuple for IPv4 and IPv6, P6 on and off.
   The P3 harness stubs P6 to decline packets. Use a separate harness running
   the real P6 implementation for P6 acceptance.
2. **Proposed change.** After the existing IP/UDP length and checksum checks,
   before the P3 direct call, set `plain = false` if `udp_len < sizeof(*udp) + 4`.
   Only then, for still-plain packets, read the unaligned little-endian 32-bit
   type from the **copied skb**, never the released DPAA buffer. For anything
   other than initiation, response, cookie or DATA (types 1–4), use the same
   `!plain` stack path. Do not change steering keys, P6 DATA handling or
   WireGuard validation. Preserve checksum, truncation and lifetime tests.
3. **Gate the kernel change.** Before editing, run the three focused Qdrant
   queries and cross-check the [FMan reference](../arch/fman-microcode-210-programming-reference.md)
   and [flow-key spec](../specs/fman-keygen-flow-key-spec.md). Stop on conflict.
   Require independent correctness review of diagnosis and diff, the canonical
   kernel workflow, `bin/test-fixups.sh`, `bin/kernel-roundtrip.sh verify`,
   and an authorized `bin/dev-build.sh kernel` (writes the relay).
4. **Cold-DUT proof when WGFP testing is cleared.** Confirm steering first.
   Compare before/after capture and `wgfp_peer` counter deltas: same-tuple
   non-WG traffic reaches the tap once and `rx_stack` rises; different-tuple
   controls reach the stack without a WGFP hit. Handshakes, cookies and empty
   keepalives still reach WireGuard, not `magicsock`; eligible DATA still
   advances `p6_fwd`. Cover VLAN/PPPoE and malformed lengths. No proof from an
   idle tunnel or `p6_punt` alone. Stop on any lost or misdelivered WG traffic.

## Phase 2: stock packages and VyOS integration

### 2A: pinned packages only, no activation

- [The package build](../bin/ci-build-packages.sh) builds the source-pinned
  Tailscale DEB into a cache keyed on the pin, patch series and builder.
  [The picker](../bin/ci-pick-packages.sh) stages it and the vendor Headscale
  DEB **after** the recursive build and feed-archive sweep. Both caches stay
  outside the sweep; neither source may compete with the reviewed packages,
  even under an alternate basename. The [required-package gate](../bin/ci-check-required-packages.sh)
  and [ISO build](../bin/ci-build-iso.sh) check the selected bytes (Headscale)
  or rebuilt payload (Tailscale) and exact metadata; the ISO requests exact APT
  versions. No extra-packages fallback, vendor APT feed or router-time
  download is needed.
- Live-build denies package start requests via `policy-rc.d`. The
  [final-chroot hook](../data/hooks/99-mask-services.chroot) removes enablement
  links and masks both daemons, `tailscale-wait-online.service` and
  `tailscale-online.target`. None belongs in
  [96-enable-services.chroot](../data/hooks/96-enable-services.chroot).
- Upstream's `92-strip-symbols.chroot` strips every unstripped ELF in
  `/usr/bin` and `/usr/sbin`.
  [vyos-build-018](../data/vyos-build-018-strip-keep-pinned-packages.patch)
  excludes every file owned by the packages the picker lists in
  `/usr/share/vyos-frontier/strip-keep-packages`, and fails the build if one is
  not installed. Pinned payloads ship byte-for-byte and still pass `dpkg --verify`.
  The source-built Tailscale strips at compile time and keeps the same rule.
- The [post-ISO gate](../bin/ci-verify-iso-manifest.py) checks one installed
  stanza per package, exact version/architecture, binary and notice hashes,
  vendor units, final masks and absence of boot dependency links. Matching
  dpkg versions alone do not prove a reused chroot contains the pinned bytes.
  The manifest records installed identity, hashes and masked units.
- Before publication, review [redistribution notices](../LICENSING.md#stock-vpn-packages)
  and boot both exact ISOs unconfigured. Confirm there are no active units,
  listening sockets, `tailscale0`, Tailscale policy routes or enrolled state.
  A package install or static mask check does not prove live behavior.

### 2B: basic stock client (Mode A)

- Unmask only from the later VyOS lifecycle code, with starts gated on current
  runtime config in `/run`. Qualify basic enrollment/status, idempotent commit,
  disable/delete/re-enable, direct and relayed host access, SaaS and external
  Headscale. No subnet routes, exit-node, DNS replacement or local server yet.
- Put new XML, `src/conf_mode/vpn_{headscale,tailscale}.py`, op-mode scripts,
  templates and helpers under [data/vyos-1x-files/](../data/vyos-1x-files/)
  at their upstream paths. Use ordered patches only for edits to upstream
  files. `083` is taken by VPP on `trixie`; `084` is RAID cleanup on both
  channels and `085`–`088` exist. 2B uses `089`; recheck **both** stacks
  before allocating the next number.
- Replay [ci-setup-vyos1x.sh](../bin/ci-setup-vyos1x.sh) ordering (overlay
  before patches) at each channel's **resolved** `VYOS1X_COMMIT`. Check each
  patch in sequence with `git apply --3way --check`, review the applied diff,
  validate Relax NG, run config/op-mode tests and require a fresh successful
  `vyos-1x` package build (`### Cached N vyos-1x .deb(s)`, N >= 1, no
  `Failed to build package vyos-1x`). Verify installed CLI and service behavior
  on both exact ISOs. A patch check or a package cache hit alone is not enough.

#### 2B implementation

- Files: [vpn_tailscale.xml.in](../data/vyos-1x-files/interface-definitions/vpn_tailscale.xml.in),
  [vpn-tailscale.xml.in](../data/vyos-1x-files/op-mode-definitions/vpn-tailscale.xml.in),
  [vpn_tailscale.py](../data/vyos-1x-files/src/conf_mode/vpn_tailscale.py),
  [op_mode/tailscale.py](../data/vyos-1x-files/src/op_mode/tailscale.py), the
  lifecycle helper [vyos/tailscale.py](../data/vyos-1x-files/python/vyos/tailscale.py)
  and the unit drop-in
  [override.conf](../data/vyos-1x-files/src/etc/systemd/system/tailscaled.service.d/override.conf).
  Host tests: [tests/vpn_tailscale.py](../tests/vpn_tailscale.py), in the lead gate.
- The drop-in starts `tailscaled --statedir=/config/tailscale` on the
  configured `--port` and `--tun` and only when
  `/run/vyos-tailscale/tailscaled.env` exists. The unit is never enabled.
  conf_mode writes that file atomically, unmasks, restarts only when the env
  file changed or the unit is inactive, waits for a backend state, then applies
  preferences with `tailscale set`. Any failure stops and re-masks the unit and
  fails the commit. Disable or delete stops the unit (`--cleanup` runs),
  removes the env file and masks again; `/config/tailscale` (mode `0700`,
  root-owned) keeps the node identity.
- The pinned CLI defaults to accepting tailnet DNS and leaves auto-update to the
  tailnet. VyOS always sets `--accept-dns=false`, `--accept-routes=false`,
  `--auto-update=false`, `--ssh=false` and `--webclient=false`.
- `tailscale set` cannot change `--login-server` or tags, and `tailscale login`
  resets every preference it is not given. A changed server or tag set on a
  running node produces a commit warning and needs `disconnect tailscale`
  followed by `connect tailscale`. Login passes the full managed set and then
  reapplies `set`. Login is refused while the node is already running, because
  a second login can create another profile.
- Op mode: `show vpn tailscale [peers]` (allow-listed fields only, no keys,
  endpoints, users or auth URLs), and the privileged `restart tailscale`,
  `connect tailscale [auth-key]` and `disconnect tailscale`. `auth-key` reads
  the key from the terminal into a random `0600` file under `/run/tailscale`,
  passes `--auth-key=file:`, and removes the file on every exit.
- [089](../data/vyos-1x-089-tech-support-skip-vpn-keys.patch) keeps
  `/config/tailscale` and `/config/headscale` out of `generate tech-support
  archive`, which otherwise archives `/config` whole.
- Verified on both channels' ISOs: the CLI smoketest (run as root), non-root
  `show vpn tailscale [peers]`, `connect tailscale auth-key` against an
  on-box Headscale, IPv4 and IPv6 between the nodes, and node identity across
  a warm reboot. A committed but unsaved configuration leaves both units
  unmasked after a reboot; `ConditionPathExists` on the `/run` file keeps them
  inert.
- The stock `ts-input` chain drops `100.64.0.0/10` sources that do not arrive
  on the Tailscale interface. A router managed through another tailnet's
  subnet router without SNAT loses that management path once `tailscaled`
  runs; 2D must account for it.
- Still to verify on a DUT: the stock netfilter mode next to the VyOS nftables
  ruleset, policy rules `5210`–`5270` and table `52` against PBR, and
  enrollment against SaaS. WireGuard's own verify does not yet reject the
  Tailscale port; that check belongs to 2D.

### 2C: standalone Headscale and lifecycle (Mode B)

Expose only tested leaves that map to the pinned binaries. Tailscale commits
at priority 901 with the other VPN services; Headscale must commit at 900 or
lower so a local server exists before the client. Priorities are ordering, not
readiness signals. Validate them against upstream and register dependencies for changes
on either side, including disable/delete in one commit.

| Subtree | First delivery |
| --- | --- |
| `vpn headscale` | `disable`, required HTTPS `server-url`, explicit `listen-address` and `port` (443), one TLS mode (VyOS PKI full chain or trusted terminating proxy), IPv4/IPv6 prefixes within `100.64.0.0/10` and `fd7a:115c:a1e0::/48`, SQLite WAL under `/config/headscale`, file policy, DNS base domain and nameservers, optional embedded DERP with client verification and STUN (`3478/udp`). Keep admin and metrics local. |
| `vpn tailscale` | In 2B: `disable`, `backend userspace` (default), `interface tailscale0`, UDP `port` (41641), `hostname`, `login-server`, tags and `firewall shields-up`. Routing, exit and DNS options follow in 2D; `control-plane use-local-headscale` belongs only to 2E. |
| Operational mode | `show vpn headscale` status, version, users, nodes, routes, policy status and DERP; `show vpn tailscale` status, version, IPs, peers, routes, DNS and `offload`. Separate privileged authentication, approval, logout and restart actions from read-only inspection. Use version-tested structured output, redact before display, and report unsupported fields explicitly. |

Defer PostgreSQL, OIDC, ACME, automatic enrollment, peer-relay hosting, VRF
placement and custom routing tables until they have lifecycle and rollback
tests. Do not expose SSH, webclient, Serve or other optional services just
because a CLI flag exists. No capability-version, ACL-disable or SG switch.

Without OIDC, qualify privileged first-user creation and explicit first-node
registration, approval and removal. Keep Headscale admin commands privileged;
do not broaden access to its unauthenticated local gRPC socket. In v0.29.9,
configured remote DERP-map fetches happen before the listener and embedded DERP
region are ready, and a failed fetch can abort startup. An offline deployment
needs a verified non-empty local map or a tested embedded-only configuration
without remote map URLs. Document expected service degradation otherwise.

#### 2C implementation

- Files: [vpn_headscale.xml.in](../data/vyos-1x-files/interface-definitions/vpn_headscale.xml.in),
  [vpn-headscale.xml.in](../data/vyos-1x-files/op-mode-definitions/vpn-headscale.xml.in),
  [vpn_headscale.py](../data/vyos-1x-files/src/conf_mode/vpn_headscale.py),
  [op_mode/headscale.py](../data/vyos-1x-files/src/op_mode/headscale.py), the
  lifecycle helper [vyos/headscale.py](../data/vyos-1x-files/python/vyos/headscale.py),
  the unit drop-in
  [override.conf](../data/vyos-1x-files/src/etc/systemd/system/headscale.service.d/override.conf),
  the PKI dependency
  [vyos-frontier.json](../data/vyos-1x-files/data/config-mode-dependencies/vyos-frontier.json)
  with [090](../data/vyos-1x-090-pki-headscale-dependency.patch) (PKI `sync_search`).
  Host tests: [tests/vpn_headscale.py](../tests/vpn_headscale.py), in the lead
  gate; with `HEADSCALE_BIN` set they also run the pinned binary. CLI
  smoketests: [test_vpn_headscale.py](../data/vyos-1x-files/smoketest/scripts/cli/test_vpn_headscale.py)
  and [test_vpn_tailscale.py](../data/vyos-1x-files/smoketest/scripts/cli/test_vpn_tailscale.py).
  On-DUT read-only checker: [testrig-vpn-stock.sh](../bin/testrig-vpn-stock.sh)
  (`inert`, `configured`, `enrolled`, `reboot`).
- `vpn headscale` commits at priority 900. The drop-in runs
  `headscale -c /run/vyos-headscale/config.yaml serve` only when that file
  exists and adds `ReadWritePaths=/config/headscale`. conf_mode renders the
  configuration as JSON (valid YAML), and publishes config, policy and TLS
  files `0640 root:headscale` in a `0750` run directory. State under
  `/config/headscale` (SQLite WAL, noise and DERP keys) is `0700` and is
  re-owned recursively by the numeric `headscale` UID on every apply.
- A config or TLS change restarts; a policy-only change is first checked with
  `headscale policy check` through the running server and then reloaded.
  SIGHUP with an invalid policy only logs an error and keeps the old one, so the
  check runs before publication. Any failure stops and re-masks the unit and
  fails the commit. Disable or delete keeps users, nodes and keys.
- Without `policy file` the default is `{"acls": []}`, which is deny-all in
  0.29.9 (an empty or missing policy is allow-all); the commit warns. An empty
  policy file is rejected. Editing the file is not a config change:
  `restart headscale` checks and re-publishes it.
- Deviations from the first-delivery table: no ACME (rejected in verify,
  certbot needs the same port); `derp server region-id` is limited to
  900–999; `trusted-proxy` hosts become `/32` or `/128` because 0.29.9 accepts
  only prefixes, and `/0` is rejected. Metrics and debug are disabled. With TLS,
  0.29.9 always opens remote gRPC; it is pinned to `127.0.0.1:50443`. A `derp
  server` or at least one `derp map-url` is required, because an empty DERP
  map aborts `serve`. `dns base-domain` must not contain the `server-url` host
  (`isSafeServerURL`). Removed keys such as `randomize_client_port` are fatal
  in 0.29.9 and are never rendered.
- Op mode: `show vpn headscale [users|nodes]` (allow-listed fields; no machine,
  node, disco or OIDC data), `restart headscale`, `add|delete vpn headscale
  user`, `add vpn headscale node <auth-id> user <user>`, `delete vpn headscale
  node <id>` and `generate vpn headscale preauth-key user <user> [reusable |
  expiration <dur>]` (single-use, 1 h by default, shown once).
- Verified on both channels' ISOs: the CLI smoketest, VyOS PKI TLS with
  embedded DERP and STUN, sandboxed writes under `/config/headscale`, two
  nodes under an allow-all file policy, and nodes kept across a warm reboot.
  `tls trusted-proxy` takes an address or a prefix (`ip-address` or
  `ip-prefix`; VyOS `ip-host` means an address with a prefix length).
- Still to verify on a DUT: numeric ownership after an image copy, `users
  destroy` on a user that still owns nodes, the two-node deny-all policy, and
  DERP behind a trusted proxy.

### 2D: firewall, routing, DNS, subnets and exit nodes

Opt in to `routing accept-routes`, `routing advertise-routes`, `exit-node
advertise` or `exit-node use`, `exit-node allow-lan-access`, and `dns accept-dns`.

- Check both proposed and active listeners by protocol, address, namespace and
  wildcard/dual-stack overlap. Include static WireGuard, `service https`,
  OpenConnect, DERP/STUN, metrics and PeerAPI. Reject interface ownership
  conflicts. Reserve IPv4 and IPv6 rule priorities `5210`, `5230`, `5250` and
  `5270`, table `52`, and marks (bypass `0x80000`, subnet `0x40000`, mask
  `0xff0000`) before start; check both candidate and live PBR, local-route and
  QoS state. Tailscale startup and cleanup delete using priority/table
  selectors. Check prefix overlap, forwarding sysctls, return routes and
  mutually exclusive exit roles.
- Keep the stock Tailscale packet filter. VyOS owns host firewall/zone policy.
  Set [`--netfilter-mode=off`](https://tailscale.com/docs/reference/netfilter-modes)
  via `tailscale up`/`set` only with explicit VyOS rules for anti-spoofing,
  WAN UDP input, forwarding, marks, reverse-path checks, MSS and any required
  SNAT. Install and verify these protections before bringing up the tunnel;
  otherwise fail the commit. Never flush the VyOS ruleset.
  `nodivert` creates inactive chains, not working integration. Test firewall
  reload and coexistence with user and [automatic flowtables](../data/vyos-1x-058-offload-auto-flowtable.patch);
  keep tailnet flows out of bypass paths until revocation is proven.
- Distinguish Headscale DNS policy, stock in-tunnel MagicDNS and a native
  listener. Do not seize the router resolver. For any native bind, reject
  conflicts with `service dns forwarding` and other UDP **and** TCP port 53
  listeners on the intended addresses (including wildcards). Require bootstrap
  resolution and certificate validation of `server-url` without MagicDNS.

### Shared apply, restart and credential contract (2B onward)

1. Validate the whole candidate, stage private files in the daemon's `/run`
   directory and publish atomically. Run Headscale as `headscale:headscale`
   with `CAP_NET_BIND_SERVICE` only for privileged ports. Keep persistent state
   private in `/config/headscale` and `/config/tailscale`; verify ownership
   after image changes. Review and test systemd drop-ins against the pinned
   units: Headscale uses `ProtectSystem=strict`, `ReadWritePaths=/var/lib/headscale`,
   `RuntimeDirectory=headscale` and includes `CAP_CHOWN`; grant only needed
   write paths/capabilities. Stock Tailscale uses `/var/lib/tailscale/tailscaled.state`
   and `ExecStopPost=... --cleanup`; point it at the intended private state and
   verify cleanup cannot remove other policy. Validate numeric UID/GID and
   permissions after image copies, not just ownership by name.
   Use an explicit deny-by-default Headscale policy, not an empty policy file.
2. Prefer interactive enrollment or a short-lived, single-use key supplied
   out of band. The stock CLI accepts `--auth-key=file:<path>`; restrict the
   temporary file to `0600` in `/run/tailscale` and remove it on all exits.
   Never put the value in `config.boot`, argv, environment, CLI history,
   commit archives, logs, API output or support bundles. Test redaction with a
   sentinel in `show configuration commands`, archive uploads and failed commits.
   Do not regenerate credentials on boot.
3. Restart only for daemon-level changes; wait for the LocalAPI socket and
   check backend state. Use `tailscale set` for supported preference deltas,
   including removal. Do not replay `up --reset` on every commit. Surface
   `NeedsLogin` and require deliberate reauthentication for a server change.
   Verify state after apply; on failure restore the last verified configuration
   or leave the affected service stopped and report why. Disable/delete removes
   owned runtime resources, not identity, registrations or unrelated firewall
   rules. Purge is separate.

### Headscale migration and rollback

**Back up before any version change, including preflight with a new binary.**
In 0.29.9 [`configtest`](https://github.com/juanfont/headscale/blob/v0.29.9/cmd/headscale/cli/configtest.go)
constructs a server. `NewHeadscale` initializes keys and `state.NewState`
opens the [database and runs migrations](https://github.com/juanfont/headscale/blob/v0.29.9/hscontrol/db/db.go).
Never use the production DB or key paths for candidate validation.

1. Follow the [upstream upgrade sequence](https://headscale.net/stable/setup/upgrade/)
   without skipping minor releases. VyOS copies `/config` per image,
   preserving numeric ownership; encrypted config is also per image. Fence
   both services and stop writers at the image-copy boundary. Check space and take a
   consistent, access-restricted snapshot of the database (including WAL state),
   identity/DERP keys, policy and matching configuration. Record source version,
   image, state generation and checksum; verify the backup can be read before
   proceeding and verify copied ownership and permissions before the new boot.
2. Run `configtest` and policy checks against a disposable copy with isolated
   DB, key, socket and cache paths. For a policy-only change use the verified
   0.29 file-policy SIGHUP path and check effective policy, not signal delivery.
   Do not assume `headscale policy reload` exists on 0.29.
3. Persist the version and a migration-in-progress marker before the first
   live open. Clear the marker only after health and registration checks.
   Check compatibility before every start, including automatic image rollback.
   On failed migration or downgrade keep the server stopped, preserve failed
   state and restore the matching pre-upgrade snapshot **before** the old
   daemon    opens it. If the newer image accepted writes, reconcile the state and
   revocations explicitly before starting an older image. A separate older
   `/config` can carry stale grants even without a schema downgrade. If no
   compatible, reconciled state can be verified, fail closed. Rehearse
   interrupted migration, rollback and rejoin without losing users, node
   identities, grants or route approvals. Never initialize an empty replacement.

### 2E: experimental co-location (Mode C)

Require an enabled local server and forbid a second login URL. Wait with a
deadline for the local socket **and** a TLS-verified `GET /health` at the
configured URL, not just a PID. On timeout, report the failed dependency
without attempting enrollment. Do not block unrelated boot work on WAN access.
Stop the client first when removing both services. Qualify bootstrap DNS and
certificate verification without MagicDNS, both relay paths, subnet routes
and rollback before exposing this mode. Do not delay delivery of Modes A or B.

**Stock exit (2A through 2D):** On both channels test A/B and the unconfigured
case, cold boot with and without WAN, idempotent commit, conflict rejection, disable,
delete, re-enable, upgrade and rollback. Exercise unmodified Linux, macOS and
mobile peers, SaaS and Headscale, IPv4/IPv6, direct and forced DERP, DNS,
subnet SNAT and exit-node traffic. Record the stock performance and policy
baseline. No `wgfp_peer` or static WireGuard changes in this phase.

## Phase 3: experimental kernel backend, WGFP off

**Entry decision:** First prove the required peer and control-plane combinations
can use supported handshakes without weakening policy. If SaaS retires support
or the kernel cannot meet a required mode, stop here. Do not advertise support
that the backend does not provide.

**Stock `wireguard.ko` cannot interoperate with current peers.** At the pinned
commit, `peerUsesHybridHandshakes()` in `ipn/ipnlocal/node_backend.go` selects
the hybrid handshake for every peer with capability `>= 152`, unless control
sets `nodecap.DisableHybridHandshakes`. Upstream documents that attribute as a
temporary rollout kill switch that will be deleted. The pinned
`tailscale/wireguard-go` (`5d2f71d3`) implements
`Noise_IKhfs+psk2_25519+MLKEM768_ChaChaPoly_BLAKE2s`:

- The initiator generates an ephemeral ML-KEM-768 key pair and appends the
  AEAD-sealed encapsulation key to the initiation (148 bytes plus 1184 plus 16).
- The responder encapsulates to it, appends the sealed ciphertext to the
  response (92 bytes plus 1088 plus 16) and mixes the KEM shared secret into
  the chain key after the ephemeral-ephemeral DH.
- Retried handshakes set bit 31 of the type field.
- Both sides require `HasKEM` to equal the per-peer hybrid flag; there is no
  fallback in either direction.

In-tree `wireguard.ko` rejects the larger messages and the retry bit, so it
interoperates only after a downgrade, which this plan forbids (Phase 0).
Transport messages are unchanged: type 4, the same header, ChaCha20-Poly1305
keys from `KDF2` of the final chain key, and the same counter and replay
window.

**Preferred: hybrid handshake in `wireguard.ko`, no `wireguard-go`.**

- Kernel crypto (done): `CRYPTO_LIB_MLKEM` (patch 4037, source in
  `kernel/common/files/lib/crypto/mlkem.c` and `include/crypto/mlkem.h`) is
  ML-KEM-768 per FIPS 203, ported from the pq-crystals reference, with the
  section 7.2 encapsulation-key modulus check and the section 7.3
  decapsulation-key hash check. Keccak-f[1600], SHAKE128/256 and
  SHA3-256/512 are private to the file. 6.18's `crypto/sha3_generic.c` has no
  SHAKE XOF, and `CONFIG_CRYPTO_SHA3=m` cannot serve a built-in WireGuard, so
  the library does not depend on it. The polynomial workspace is one heap
  allocation freed with `kfree_sensitive`; every API may sleep. The hidden
  tristate is selected by `WIREGUARD` and `CRYPTO_LIB_MLKEM_KUNIT_TEST`. KUnit suite `mlkem768`: FIPS 202 SHA-3/SHAKE vectors, split
  absorb/squeeze, the C2SP CCTV accumulated test at 100 and 10,000 iterations
  (the values Go's `crypto/mlkem` checks), ek modulus boundary, implicit
  rejection and the dk hash check. It runs in KUnit debug ISOs.
- Hybrid handshake (done): patch `4037-wireguard-hybrid-handshake.patch` on
  `rolling`, `4038` on `trixie`. `WIREGUARD` selects `CRYPTO_LIB_MLKEM`.
  - `messages.h`: `message_handshake_initiation_hybrid` (1348 bytes) and
    `message_handshake_response_hybrid` (1196 bytes), each with an
    `encrypted_kem` field.
  - `noise.c`: the IKhfs schedule, built from shared create/consume cores
    where a NULL KEM field means classic.
    - Initiation: the ek is sealed with nonce 0 under the `es` key and `s`
      with nonce 1.
    - Response: `ee` yields both the chain key and the key that seals the
      ciphertext, and the KEM secret is mixed in before `se`.
    - Received encapsulation keys are checked with `mlkem768_ek_valid()`.
    - KEM secrets are freed with `kfree_sensitive` on every drop path,
      including peer release.
    - A message whose mode differs from the peer's flag is refused; there is
      no fallback.
  - `receive.c`: a handshake message is accepted at exactly its classic or
    its hybrid length. Bit 31 (retry) of the type is masked for initiation
    and response only. MAC1/MAC2 already cover `skb->len`, so `cookie.c` is
    unchanged. The kernel never sets the retry bit: it is outside the
    transcript, and `wireguard-go` only logs it.
  - `send.c`: handshake buffers are heap-allocated at hybrid size.
- Netlink (done): per-peer `WGPEER_A_HYBRID_HANDSHAKE` (u8, maximum 1), a
  Frontier-only uapi attribute, set by `tailscaled` from the peer capability.
  A dump reports it only when it is 1, so classic dumps are unchanged. On
  `trixie` (7.4, YNL) it is declared in
  `Documentation/netlink/specs/wireguard.yaml`, and the policy and uapi enum
  are regenerated with `tools/net/ynl/ynl-regen.sh`.
- Interop (done): `tests/wg-hybrid-interop/run.sh <kernel-src> <build-dir>`
  boots a qemu kernel that has the patch, together with a peer built on the
  pinned `tailscale/wireguard-go`.
  - Exchanges: hybrid and classic, with each side as initiator, and the
    Go-set retry bit.
  - Rejections: all four mode-mismatch cases are refused.
  - Netlink: the flag reads back, clears, and an out-of-range value is
    refused.
  - Rehandshake, a clean dmesg under `PROVE_LOCKING`/`DEBUG_ATOMIC_SLEEP`,
    and the `mlkem768` KUnit suite.

  Re-run it on every Tailscale pin bump: the construction is
  Tailscale-specific and not standardized. Cookie-under-load and the DUT run
  are still open.
- `tailscaled` engine core, step 3a (done, experimental):
  `data/tailscale/0001-wgengine-kernel-wireguard-engine.patch`, build feature
  `kernelwg` (omit with `ts_omit_kernelwg`).
  - `tailscaled --tun=wgkernel:<link>` attaches to an existing `wireguard`
    link, or creates one and deletes it on exit. `userspaceEngine` stays, but
    its `wireguard-go` device is replaced by a genetlink driver of the kernel
    link.
  - Peers are configured eagerly from `SetPeerConfigFunc` and
    `SyncDevicePeer`, with `WGPEER_A_HYBRID_HANDSHAKE` taken from the peer
    capability.
  - Every kernel peer endpoint is a per-peer `127.0.0.1` socket. Datagrams
    that `magicsock` receives (direct, DERP or peer relay) are written to the
    kernel from that peer's socket, and kernel output goes out through
    `magicsock`. Path selection is therefore unchanged, and WireGuard
    payloads are encrypted and decrypted only in the kernel.
  - A 1 s poller derives counters, session state and the hybrid label from
    netlink. It follows the kernel's listen port, and re-pins an endpoint
    that roamed off its loopback socket (with `WGPEER_F_UPDATE_ONLY`).
  - The kernel routes a prefix to one peer only, so a prefix wanted by
    several peers is installed on the peer that the outbound selection picks,
    and the poller follows failover.
  - One `opMu` serializes each peer mutation, from its snapshot to its last
    netlink write.
  - Test: `tests/tailscale-kernel-e2e/run.sh <kernel-src> <build-dir>
    <tailscale-src> <headscale-bin>` boots a qemu kernel with the ML-KEM and
    hybrid-handshake patches. It runs Headscale with embedded DERP, two kernel-engine nodes
    and one stock node, and checks:
    - pings in all directions, and hybrid sessions on the kernel peers and
      the stock peer;
    - a forced DERP relay and recovery after `down`/`up`;
    - link cleanup and a clean dmesg.

  Limits that keep it out of the VyOS CLI until 3b to 3d land:
  - Kernel traffic bypasses tstun, so the packet filter, netstack, quad-100
    MagicDNS, TSMP and disco-ping-over-TSMP do not see it. 3b must install
    the `inet ts-acl` policy before any exposure.
  - Kernel WireGuard checks inbound sources against the single owner of a
    prefix, while Tailscale's `wireguard-go` fork does not. During an HA
    subnet-router handover, traffic sourced via the non-primary router is
    dropped.
  - The kernel listens on a random port; the shared port 41641 is 3c.
  - One socket and one goroutine per peer.
  - A datagram from an endpoint not yet mapped to a peer is dropped.
- `tailscaled` remaining (3b to 3d): the `ts-acl` filter translation, the
  shared UDP port with DISCO and STUN as described below, and native
  services. The retry-over-DERP mirroring becomes a loopback copy of retried
  initiations.

**Fallback: split handshake and data path.** `wireguard-go` keeps only the
handshake; a new netlink operation installs, rotates and expires per-peer
session keypairs, and the kernel carries transport data only. Use it if the
kernel ML-KEM port fails review or performance.

Both designs are new kernel work in `drivers/net/wireguard/` under the kernel
patch rules, the Qdrant gate and independent review. Without one of them,
Phase 3 stops at stock. Re-check this section whenever the pin moves.

Home: the [in-repo patch series](../data/tailscale/series) applied to the
pinned upstream commit, built by the existing package pipeline (a
`mihakralj/tailscale` fork remains an option, subject to maintainer approval).
Record the immutable upstream base, patch series and release owner before
offering `vpn tailscale backend kernel`.
Review upstream weekly, rebase onto each supported stable release, triage
security fixes within 24 hours and qualify critical fixes within 72 hours or
withdraw the experiment. The kernel backend ships in the same source-built
client/daemon pair as a runtime option; the stock `wireguard-go` engine stays
the default. No owner, no kernel option.

The package pipeline provisions this Go build (see
[provenance](#reviewed-package-provenance)): a pinned ARM64 stock toolchain,
`GOTOOLCHAIN=local`, verified `go.sum`, and a cache keyed on arch, toolchain,
source, patches and feature tags. Test the full build first. Only trim features
after testing the exact shipped client/daemon pair; do not remove `netstack` on
a size estimate.

| Boundary | Prototype obligation and stop condition |
| --- | --- |
| Engine | In `cmd/tailscaled`'s `tryEngine()` add `NewKernelEngine` behind the pinned [`wgengine.Engine`](https://github.com/tailscale/tailscale/blob/v1.106.7/wgengine/wgengine.go) contract. Audit TUN/netstack callers, status and callbacks. Use `wgctrl`/rtnetlink to reconcile peers and resolved `AllowedIPs` eagerly on full and incremental maps. Remove stale peers on route withdrawal, logout and profile switch. Require normal upstream security negotiation and interoperability, not just a successful ping. |
| Link ownership | For **kernel only**, VyOS creates and owns `tailscale0` as a `wireguard` link in `init_net`; the engine attaches and never deletes it on restart. Do not claim a stock TUN or static `wg*` link. On backend switch stop forwarding, withdraw owned state, then transfer the name. Prove daemon crash cannot leave stale forwarding active. |
| Direct UDP | Kernel WireGuard owns `P` (default `41641`). Prototype `sharedsock`: `AF_PACKET` + cBPF for local DISCO/STUN/Geneve only, never WG payloads; marked raw sends with route lookup and correct local source. Validate ingress and destination independently of later netfilter hooks. Preserve `magicsock` path selection; exclude the tunnel and static WG links from candidate discovery. No `SO_REUSEPORT` split. |
| DERP and Geneve peer relays | Use per-peer `127.0.0.1:<proxy_port>` endpoints. No DPAA route/template means software, not an accelerated relay. Serialize endpoint changes per peer, stop and drain old writes, discard stale callbacks and verify the endpoint after switching. A fixed delay is not a drain proof. Test both directions, late arrivals, roaming, rekey and direct IPv4/IPv6 recovery without loopback relapse or an `Ip6InHdrErrors` increase. |
| Native services | Prove MagicDNS on `100.100.100.100/32` and `fd7a:115c:a1e0::53/128` with the port-53 guard and no unintended remote access. Test native PeerAPI on self addresses (including exit-node DoH), TSMP protocol 99 on the tunnel only, and route/table cleanup. No blanket service exemptions. |

### Revoking a grant must stop matching established traffic

The experimental engine currently sends `SetFilter` and `SetJailedFilter` to
the TUN wrapper, which does not see kernel WireGuard packets. Those callbacks
and `SetPeerRoutes` publish separate values without an error return, and
incremental control updates can publish filter and peer changes separately.
They do not provide the generation or acknowledgment contract below. Keep the
kernel backend unavailable for normal use until that contract and the exit
tests are satisfied.

`TSK_ACL_TEST=1 tests/tailscale-kernel-e2e/run.sh <kernel-src> <build-dir>
<tailscale-src> <headscale-bin>` exercises a restrictive policy update in
QEMU. It verifies all five paths (`c -> b`, `b -> a`, `a -> b`, `b -> c`,
`c -> a`) before applying the policy, confirms sustained denial on the stock
node (`c -> b`) and restricted `PacketFilter` receipt in the kernel node's
own live netmap (`tailscale debug netmap`), checks that the kernel node
rejects `b -> a`, and re-verifies allowed paths (`a -> b`, `b -> c`,
`c -> a`) after the deny probe so lost connectivity cannot fake a pass. Each
probe covers ICMP, TCP and UDP over IPv4 and IPv6. This
test is expected to fail until kernel ACL enforcement is implemented. It does
not test established-flow revocation or fast-path invalidation.

The prototype must match the stock filter and VyOS zones before routing.
Translate both `SetFilter` and `SetJailedFilter` atomically to a dedicated
`inet ts-acl` policy, scoped to tailnet traffic in input, output and both
forward directions. These are separate upstream callbacks with no error
returns. Define an explicit generation, completion and failure contract across
both callbacks and the netmap consumer. Fence traffic until both policies are
installed and read back; a callback's return is not acknowledgment.
Verify hook ordering against VyOS zones and all flow-add
rules, including patch 058's forward priority 10. Account for peer identity,
replies and pre/post-NAT tuples. Default deny during startup and on unsupported
grants or translation failure.
Never put unconditional `ct state established,related accept` ahead of current
authorization. An nftables transaction alone cannot revoke a fast-path record.

- **Guard ownership and link lifecycle.** Reject unguarded reused links and
  static `wg*` links at attach time; fence the interface in `inet ts-acl`
  before activation and before every restrictive update. Clear kernel peers
  and private key on reused-link shutdown, and ensure a daemon crash
  (`SIGKILL`/OOM) cannot leave an unguarded kernel link forwarding (persistent
  fail-closed fence plus systemd `ExecStopPost` teardown when direct UDP
  lands). VyOS firewall commits delete only `vyos_*` tables rather than
  flushing the whole ruleset, so `inet ts-acl` survives normal VyOS reloads,
  but the engine must still scope rules by `iifname`/`oifname` (not numeric
  `ifindex`), detect link recreation (`RTM_DELLINK`/`RTM_NEWLINK` stale
  `ifindex`) or external ruleset flush, and fail closed on any netlink, key,
  peer-removal or chunked-`AllowedIPs` write error.
- **Fast-path exclusion until revocation is proven.** Exclude tailnet
  interfaces from software/hardware flowtables (`VYOS_FDO_AUTO_FORWARD` and
  user `firewall flowtable` definitions) and keep Tailscale out of `wgfp_peer`
  until scoped invalidation is proven end to end.

- On a restrictive netmap, grant, peer, route or local firewall change, fence
  affected traffic and new admissions first. Invalidate **both directions**
  of affected cached decisions, including WGFP TX, outer RX and learned inner
  return flows. Drain old work, atomically publish the new policy generation
  and reopen only after readback. Never acknowledge success while stale paths
  remain; keep affected traffic blocked and report a failed update on timeout.
- A scoped fence/withdrawal mechanism is **new work**, not an existing API.
  `FDO_CMD_FLUSH_FLOWS` calls [fdo_flow_policy_revoke()](../kernel/fdo/oot-modules/fdo/fdo_flow_offload.c)
  and `dpaa_wgfp_policy_revoke()` globally. A separate `ts-acl` update is not a
  VyOS firewall rebuild. Do not depend on a global flush, unrelated conntrack
  deletion or normal aging. If scope cannot be proven, exclude tailnet traffic
  from software/hardware flowtables and keep Tailscale out of WGFP.
- **Exit test:** establish concurrent allowed TCP and UDP flows and a static WG
  control. Remove one grant under traffic; record sequence numbers before,
  during and after local enforcement acknowledgment, not just a control-plane
  edit. Measure time to enforcement. No packet sent after acknowledgment may
  pass in either direction for the revoked flow; new attempts fail, the control
  and unrelated grants survive. Restore the grant and prove recovery.
  Repeat for IPv4/IPv6, SNAT, peer removal, firewall changes and failed updates,
  first in software and again with confirmed fast-path hits in Phase 4.

**Stop at stock** if filter parity, safe teardown, supported handshakes, native
services or relay handover fail. Never silently switch a live tunnel's backend.

## Phase 4: opt-in WGFP for direct kernel peers only

**Implemented, off by default; production use blocked pending acceptance.** Existing static WireGuard defaults do not
qualify Tailscale. Acceleration is **off by default**. Reject the opt-in
`vpn tailscale dataplane wgfp enable` for `backend userspace`. Production use
requires Phases 1–3, scoped revocation and the WGFP safety gates to pass.
The [fast-path plan](FDO-WIREGUARD-FASTPATH-PLAN.md) tracks P6 firewall
recovery stalls, black-holed flows, buffer ownership, drain and binding rebuild.
The [T-OA-D4 gate](../specs/t-oa-d4-wgfp-wedge-diagnosis.md) requires at least
60 cold-boot saturated spread/P6 cycles with serial capture on post-`F-338`
images on both channels. The guard alone does not close the FMan-global wedge.
Do not change global WGFP settings to enable or disable one Tailscale link.

### One binding owner

[Patch 059](../data/vyos-1x-059-wireguard-offload-auto.patch) computes only
enabled static devices. `wgfp_defer_missing()` can defer the whole update;
there is no registration retry there. `wgfp_peer_cfg_set()` stops the existing
set before starting its replacement. On unregister `wgfp_stop_work_fn()`
tears down the binding and attempts to rebind only survivors when unleased.
Registering the same name later does not restore membership.

1. Extract a single serialized reconciler for `interfaces_wireguard.py`,
   `vpn_tailscale.py` and a daemon-ready/link-recreation hook. Compute the
   current desired set afresh. Bind present, enabled static interfaces first,
   then the opted-in, ready, VyOS-owned kernel link. `wgfp_peer_start()`
   checks kind `wireguard`, not a `wg*` prefix. Never add a TUN. A missing
   optional link cannot defer static WG. Keep the static replacement safeguards:
   reject a change that would leave an unwanted binding while its replacement
   is missing.
2. Respect `WGFP_MAX_BIND = 8`; never displace static tunnels. Report excluded
   links as software. Preflight `/sys/module/wireguard/parameters/wgfp_peer`
   and `wgfp_peer_lease` before mutation. Refuse foreign reservations,
   `stopping=1` and unknown state. Skip unchanged sets. Verify writes; on
   `ENODEV` re-read membership and lease, reconcile surviving static devices
   and schedule bounded retry on readiness. Surface errors, never force
   teardown or overwrite a lease. Unbind and confirm before deleting the link.
3. Extend [wgfp_cli.py](../tests/wgfp_cli.py) and lease tests: static boot
   before Tailscale, commits in either order, no-op, restart without unregister,
   unexpected unregister/recreate, backend switch, disable/delete, 8+1 capacity,
   reserved/busy and failed replacement. Check both membership and traffic:
   no needless static rebind on restart, recovery after unavoidable rebuild.
4. Use the scoped withdrawal barrier on endpoint changes. Before switching to
   relay, retire stale direct templates and records for that peer. Require
   fresh stack observation of the new tuple before restoring direct RX
   steering. Test one roaming peer while another stays direct.

### Eligibility and operator evidence

`verify()` warns on known hold-offs. `show vpn tailscale offload` must explain
actual backend, requested vs bound vs active, peer path, family, hold-off and
counter deltas. A bound name or global FDO throughput is not proof of a hit.
WGFP counters are aggregate: do not report per-peer hits without defensible
attribution. Return unknown where attribution is unavailable. Verify VyView
shows the same state or explicitly marks the fields unsupported.

| Check | Expected behavior |
| --- | --- |
| Port and family | [fdo_hw_wgfp_family()](../kernel/fdo/oot-modules/fdo/fdo_hw.c) and `dpaa_wgfp_family_ok()` require the matching port family: `offload ipv4` for IPv4, `offload ipv6` for IPv6. Check inner ingress and outer physical path independently. Pure L2, unarmed, VPP-owned (`defunct_*`) or non-DPAA ports are not eligible. Never silently arm a port. |
| VRF and XFRM | `wgfp_vrf_count_rebuild()` counts **any** L3 master in `init_net`, even unrelated to this tunnel. `wgfp_rx_path_blocked()` and TX checks hold off both directions; also check RX handlers. `wgfp_rx_xfrm_policy_allows()` punts RX for any inbound XFRM policy or default block. Test attach/remove and recovery, including Mode C. |
| MTU | [DPAA_WGFP_MAX_CONTIG_MTU](../kernel/common/files/include/linux/fsl/dpaa_wgfp.h) is **3300**. `wgfp_ingress_mtu_ok()` declines admission above it: warn and verify software forwarding, including jumbo. Do not reject all MTUs over 1500 or force `sg off`. Test 1500, 3300, 3301, 9000 and live MTU changes. Start with inner MTU 1280; prove PMTU, ICMP/PTB and MSS before trying 1360. |
| Conntrack and NAT | `wgfp_ct_admitted()` accepts eligible established, default-zone IPv4/IPv6 inner TCP/UDP including NAT, not every exit/subnet flow. Locally NATed outer tuples are different and held off. Test SNAT and non-SNAT, both directions, and negative zone/helper cases. |

[Patch 057](../data/vyos-1x-057-conntrack-wireguard-bypass.patch) exempts
configured static WG ports in IPv4/IPv6 `vyos_conntrack`. Keep stock Tailscale
tracked. Before extending `system_conntrack.py` for an enabled kernel listener,
prove sharing `P` with discovery and relay traffic works untracked, honor
`disable-wireguard-bypass` and require explicit WAN input policy for untracked
UDP. Limit matching to local destination and local output, never transit.
Register the `vpn_tailscale` → `system_conntrack` dependency in
`data/config-mode-dependencies/vyos-1x.json` and call dependents on port,
backend, enable/disable and delete changes. Verify old ports return to tracking;
otherwise defer bypass.

### Performance and stop criteria

- Compare stock Tailscale, kernel-only Tailscale, kernel+WGFP Tailscale and
  static WireGuard (with and without WGFP) on the same image, ports, family,
  policy, stream count and **inner MTU**.
  At fixed byte rate, `1420 / 1280 - 1` is about 11% more packets before
  headers. The historical image 0746 IPv4 one-tunnel **5.01 / 5.00 Gbit/s**
  up/down is fastest-of-three static WG, not a Tailscale result or a target.
- Use at least three matched 30-second runs per direction, 1 and 4 streams,
  IPv4/IPv6, direct, plus separate relay and small-packet controls. Report
  medians, retransmits, loss, CPU, thermal and management responsiveness.
  Target direct four-stream median >= 97% of matched static WGFP in each
  direction. Repeat with unrelated FDO traffic; do not count relays as hits.
- Correlate `wgfp_peer` (`sealed`, `rx_stack`, `p6_fwd`, installs/withdrawals)
  with `/sys/kernel/debug/dpaa_wgfp/{stats,stats_sw}`, peer endpoint and
  per-interval traffic. `ctl` is write-only, not a status source. Isolate
  other WG traffic for attribution. Recheck after drain and teardown.
  For jumbo ingress prove no new steering record
  and successful software delivery. Record boot type and image hashes.
- **Stop on the first** wedge, unexplained stall, management loss, queue or
  ownership error, stale forwarding or failed teardown. Preserve serial and
  counter evidence; no retries to hide failures. Keep management `eth0` out
  of experiments. If correctness holds but the performance target fails,
  leave WGFP off and retain the last qualified backend.
