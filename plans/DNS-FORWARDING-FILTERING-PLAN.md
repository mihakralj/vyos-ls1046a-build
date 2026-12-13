# Frontier T9806 DNS filtering implementation plan

**Status:** Core implementation present; qualification is incomplete. The
[DNS forwarding filtering specification](../specs/dns-forwarding-filtering-spec.md)
defines behavior and limits. Ship one Python implementation on `rolling` and
`trixie`; do not enable filtering in the default configuration. Deliver the
steps in order, with D5 and D6 required before calling T9806 complete.

Feed fetches and source parsing run unprivileged; only the coordinator can
publish policy. Local-rule reloads request targeted cache wipes. Standalone
ARM64 Recursor probes have verified policy hits, masked history and live
removal on the rolling and Debian 13 binaries. Image qualification remains
open, including installed CLI/API authorization, fault recovery, capacity
and board tests.

## Code and packaging map

Paths below are relative to `vyos-1x`. Put new files under Frontier's
`data/vyos-1x-files/` at the same relative paths; put edits to upstream files
in an ordered `data/vyos-1x-*.patch`. Select a free patch number after
comparing both stacks.

| Surface | Planned change |
| --- | --- |
| `interface-definitions/service_dns_forwarding.xml.in` | Add the `filtering` hierarchy, validators, help and defaults; no migration/version bump for an optional additive subtree. |
| `src/conf_mode/service_dns_forwarding.py` | Normalize and validate the subtree in `get_config`/`verify`; add a filter-only apply path, generation fencing for mixed commits, and no-network boot preparation. Keep the ordinary DNS path for non-filter changes and service removal. |
| `data/templates/dns-forwarding/recursor.conf.lua.j2`, `src/services/vyos-hostsd` | Add a stable managed Lua include and coordinate hostsd runtime Lua publication/reload with filtering. Keep root anchors, forward and authority zones, and zone-cache logic intact. The Trixie Recursor-5 compatibility patch remains channel-specific. |
| `python/vyos/dns_filtering.py`, `src/services/vyos-dns-filtering`, unit files | Install the Python policy coordinator, oneshot worker and timer via normal vyos-1x packaging. D5 adds the separate history decoder, collector and socket. Keep manifests, timer requests and locks out of config.boot. |
| `op-mode-definitions/dns-forwarding.xml.in`, `src/op_mode/dns_filtering.py` | Add show/update actions and restricted completion; use the existing dispatch, raw output and permission conventions. Keep existing DNS commands unchanged. |
| `debian/control` and package registration as required | Declare `python3-dnspython` as a build and runtime dependency. Use the bounded partial protobuf decoder described in the spec. Verify both channels' actual package resources and installed paths. No pip or live-build-only DNS hooks. |
| `tests/`, `smoketest/scripts/cli/test_service_dns_forwarding.py` | Run the Python host cases separately from upstream nose2 (which adds an op-mode `dns.py` to its import path). Extend the image CLI smoke suite. Use synthetic test zones and deterministic fixtures; don't vendor a production feed. |

## Delivery sequence

### D0 — Prove Recursor and VyOS integration contracts

- In disposable test environments with each image's actual packages, record
  `dpkg-query -W pdns-recursor`, `pdns_recursor --version` and the corresponding
  vyos-1x source SHA. Start a scratch Recursor with private socket/listener,
  local authoritative fixtures and the channel's trust-anchor/legacy-settings
  configuration. No production resolver changes. Test normal config, local
  allow/block, exact/wildcard and an alias chain, including UDP/TCP, EDNS and
  unmodified DNSSEC validation.
- Establish failing checks before feature code: a normal DNS commit can
  change the service epoch and a rejected `rpzFile` can return a successful
  control reload. Verify the live dumped apex and rule count, negative
  lookup for removed zones, timeout command ordering and stable policy
  names on both builds. Test per-list/aggregate counters for cold and cached
  queries, and tagged/masked protobuf export across reload and disable.
  Record capability differences rather than requiring identical counters.
- Load a scale fixture at the prototype size and one at the proposed
  aggregate limit. Measure per-generation parsing, reload and dump wall time,
  transient RSS/`MemAvailable`, and DNS response gap while sending queries
  at a low steady rate. Select explicit worker memory/disk quotas, a reload
  deadline and minimum available headroom from these results. If the native
  witness is too disruptive, require an equivalently reliable native proof
  before implementing activation; do not ship on reload status alone.

**Exit:** Both channels have an actual load and removal witness, a cache and
metrics compatibility table, and usable capacity thresholds.

### D1 — Config schema and local rules (requires D0)

- Add CLI/XML and a typed Python config model. Compare normalized effective
  non-filter DNS settings to split filtering-only from mixed commits.
  Atomically render normalized local allows and blocks; make the optional
  include a no-op when filtering is absent. Test empty/removal logic,
  normalized duplicates, bounds, wildcard semantics and errors before
  spelling out integration behavior in the smoke suite.
- Add the shared publication lock and a short-lived DNS-apply barrier.
  Hostsd publishes its own Lua and reloads under that lock, never sees a
  half-written candidate, and continues to use the stable policy during
  mixed applies. DNS conf-mode releases the lock before synchronous
  hostsd calls; the barrier prevents a worker from promoting in that
  interval. Use generation and process identity, not a stale flag file, to
  recover a barrier left behind by a failed apply.

**Exit:** Local-only configuration honors precedence, no URL lookup is
possible during commit, and listen/allow/forwarding changes still use the
ordinary lifecycle. A filtering-only commit does not restart Recursor.

### D2 — HTTPS, parser and scheduler (requires D1)

- Implement source identity, bounded TLS transport, validators and fixed
  wall deadlines. Use a constrained worker and injectable resolver,
  connection and clock for tests. Implement the bounded master-file parser
  and canonical writer; have the coordinator admit only validated
  artifacts with a verified hash and bounded size from the worker spool.
- Add the timer and manual queue with one in-flight candidate, earliest
  due first, backoff and generation-stamped requests. Run the timer while
  filtering is configured so local-only policies also reconcile on restart,
  without downloading disabled feeds. Unit-test truncation, bad length, slow peer,
  304 with and without accepted data, unchanged bytes, rate limits, invalid
  certificates, prohibited addresses, malformed zones and budget rejection.

**Exit:** All feed I/O is asynchronous, rejected inputs leave active data
unchanged, and pending, queued and in-progress can be distinguished.

### D3 — Atomic activation and offline recovery (requires D2)

- Implement the durable manifest and object store plus the runtime include
  transaction. Preserve the previous verified include until promotion is
  durable; record the pending generation so a process crash can reconcile.
  Compare the complete expected zone set to the live witness (including
  removals) before updating accepted metadata. Prove rollback on the exact
  package versions, including partial file-load failure and a late response
  after timeout. If compensation cannot be proven, report `unknown`.
- Exercise reboot offline, unexpected Recursor restart, interrupted rename,
  corrupt manifest/object, full disk, memory admission failure and disabled
  or removed lists. Race a long-running update against a URL change,
  disable, filtering subtree deletion, ordinary DNS commit and a hostsd
  reload. Test a stale worker at the last lock acquisition; checking only
  at dequeue is not enough. Test change and removal with both positive and
  negative packet caches warm.

**Exit:** Only witnessed generations appear active, cached compatible lists
come back before network access, and a failed ordinary refresh does not
restart Recursor or advance accepted state.

### D4 — Status, statistics and manual update (requires D3)

- Implement the files and commands in the spec's operator contract. Use the
  epoch and persisted accepted metadata for loaded fields, and native
  `rec_control` counters for evaluation metrics. Do not scrape answer codes
  or run a zone dump from a view. Report distinct errors for unavailable
  Recursor, absent filtering and an unknown list. Use narrow authorization
  for queuing, with no generic root command execution path.
- Verify the CLI's redacted, versioned raw output. VyView is not implemented
  here; any future integration must be read-only and exclude update and
  query history.

**Exit:** Operators can tell active from pending, stale or unknown, queue
one list without restarting DNS, and distinguish an ordinary NXDOMAIN
from a measured policy evaluation.

### D5 — Opt-in private history (requires D4)

- Package the loopback socket and limited collector. Start and check the
  socket before enabling export; withdraw export before giving up the
  socket. Use only tagged response messages from Recursor, explicitly
  discard non-block and unmanaged policy events, and export only the fields
  in the spec over a private, authorized local read path.
- Test log-off, log-on and disable during load, masking before retention,
  history expiry/size, unknown or malformed frames, loader/collector crash,
  bind conflicts and queue drops. Verify that raw operational output never
  bypasses local history authorization: test the existing HTTP/API execution
  path as well as VyView, rather than assuming an XML stanza restricts it.
  Verify collection cannot turn off or delay DNS under backpressure.

**Exit:** `blocked` returns only observed, masked policy blocks; no names or
addresses are written to disk or to journals, and remote clients cannot
access query history or Recursor management.

### D6 — Dual-channel qualification and rollout (requires D5)

| Gate | Evidence to attach |
| --- | --- |
| Host code and schema | Tests fail without the relevant fix, then pass. Run the focused `PYTHONPATH=python/ python3 -m nose2` selectors in the assembled vyos-1x tree, then its XML/op-mode generation, Python/Jinja lint and normal package tests. Include transaction fault injection at every persistent boundary and negative authorization tests. |
| Package replay and CI | Compare `data/vyos-1x-*.patch` across the branches. Check added patch contexts with `git apply --3way --check` against each channel's selected upstream revision with prior patches applied, review the diff, then replay each full ordered stack (including its overlay) through the repository probe. For `rolling`, check the recorded patch baseline and the upstream rolling SHA resolved at build time; for `trixie`, use its `versions.lock` selection and check upstream rolling drift. Dispatch only after the operator authorizes normal review/release steps. Confirm `### Cached N vyos-1x .deb(s)` with `N >= 1`, no `Failed to build package vyos-1x`, and that the delivered package contains the units, scripts, schema and dependencies. |
| DNS behavior and regressions | Run the extended DNS CLI smoke test on both resulting images. Use explicit cases for pass/block/ordinary NXDOMAIN/DNSSEC, cross-list conflicts, local exceptions, forwarding modes, hostsd changes and filtering-disabled defaults. Record `dig` output, `rec_control` witness, `show` output and Recursor process epoch before/after filter commit, refresh, failure and rollback. Check the effective packet-cache behavior with warm positive and negative entries. |
| Persistence and recovery | On a spare LS1046A, run warm restart, offline cold reboot, same-channel image transition and a channel switch with the installer copying `/config`. Verify permissions, rehydrated serial/count and query behavior; record whether each boot was cold or warm. Evict or move an unusable test artifact only in a disposable fixture. Exercise a VRRP peer independently; do not assume cache replication. |
| Capacity and privacy | On the smallest supported LS1046A, run a representative HaGeZi-class list and the admitted upper envelope with other services in use. Keep the Recursor PID, no DNS query failures with an explicit 2 s client deadline during routine reloads, and no OOM or unbounded RSS, disk, or log growth. Compare latency and memory against filtering off; reduce admitted limits if necessary and re-test. Verify no new non-loopback listener, no query data in persistent files/logs and no API exposure. |
| Operator documentation | Document setup, final HTTPS URLs, source trust, supported RPZ subset, rule order, fail-open first load, stale policy retention, cache commands, boot/VRRP behavior, metrics coverage and history privacy. Include removal/disable and how to operate without a reachable feed. |

Do not enable a default feed or publish before the gates pass. If an opt-in
deployment misbehaves, the operator disables the offending list or removes
`service dns forwarding filtering` and commits; verify policy withdrawal and
allow older caches to expire or use the existing reset commands. For an image
rollback, use the saved configuration of that image; older images do not
understand the new subtree. Follow the existing signing/relay procedure on
release and give the operator the exact install URL. Do not automate the
router's image installation.
