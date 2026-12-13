# Frontier DNS forwarding filtering (T9806)

**Status:** Implemented; image qualification pending. This specification defines the first release; the
[implementation plan](../plans/DNS-FORWARDING-FILTERING-PLAN.md) defines delivery
and qualification. No router changes are required to review this design.

## 1. Scope and upstream review

[VyOS T9806](https://vyos.dev/T9806) proposes opt-in DNS blocking with PowerDNS
Recursor's native Response Policy Zones (RPZ). Frontier will use the existing
`service dns forwarding` resolver on both `rolling` and `trixie`. Python owns
configuration, feed retrieval, validation, publication and reporting. Recursor
alone makes DNS decisions. The only Lua is generated Recursor configuration;
there is no second production resolver, custom per-query hook, or dependency on
the forwarding dataplane.

The issue demonstrates a scratch Recursor 4.8.8 loading HaGeZi Pro (467,562
rules, about 0.8 s to load, roughly 90 MiB additional RSS) and returning
NXDOMAIN with EDNS Extended DNS Error (EDE) 15 for a blocked name. That is
prototype evidence, not an installed-image capacity or reload benchmark.
Frontier `trixie` also carries `vyos-1x-073-pdns-recursor-5.patch`, which keeps
legacy settings enabled on Recursor 5.4 and reads trust anchors from
`/usr/share/dns/root.key`. One Lua configuration contract must work on both
channels; do not migrate the resolver configuration to YAML for this feature.
Qualification uses the packages in the resulting images, not Debian or
upstream version assumptions.

VyOS's DNS `apply()` currently ends in `systemctl reload-or-restart` and
`vyos-hostsd` also issues `reload-lua-config`. The feature must distinguish
filtering-only commits from ordinary resolver changes and coordinate both
reload paths. On both Recursor reference versions a bad `rpzFile` can be
skipped without a failing reload result. A successful command alone is not
evidence that a list is active.

Excluded from v1: hosts/plain/adblock imports, AXFR/IXFR, IP/client/NS
triggers, feed-defined actions other than NXDOMAIN, per-client policies,
automatic HA list replication, forced DNS interception, and external query
logging. Blocking applies only to clients using this forwarding service; it
is not a firewall or a malware-detection guarantee.

## 2. Configuration and policy

All paths are relative to `service dns forwarding filtering`. Defaults apply
only inside a configured subtree. No lists, worker, listener or query history
are enabled by default. Existing DNS configs need no migration.

| Node | Type and validation | Default |
| --- | --- | --- |
| `list <name>` | Tag matching `[a-z0-9][a-z0-9-]{0,31}`; at most eight named lists, including disabled lists. | None |
| `list <name> url <https-url>` | Required, including for disabled lists. Direct HTTPS DNS hostname on port 443 (implicit or explicit), path and optional query, at most 2,048 ASCII bytes. No credentials, fragment, IP literal, or characters invalid in an HTTPS URI. | None |
| `list <name> update-interval <minutes>` | Integer, 5–10,080. The scheduler uses this interval, not the SOA refresh field. | 480 |
| `list <name> max-size <MiB>` | Integer, 1–32. Applies to received wire-body bytes, before parsing. CLI help says MiB (1,048,576 bytes). | 32 |
| `list <name> disable` | Presence flag. Stops updates and removes the policy from the resolver without discarding compatible accepted data. | Absent |
| `allow-domain <name>` and `block-domain <name>` | Multi-value. Case-insensitive ASCII DNS names, including IDNA A-labels, with optional final dot; optional complete first-label `*.`. Normalize and deduplicate within each set. At most 4,096 distinct entries across the two sets. | Empty |
| `logging enable` | Presence flag. Enables only the local, bounded, volatile blocked-response history in §6. | Absent |

Reject empty/root names, bare `*`, partial wildcards, DNS/zonefile escapes,
non-LDH labels, and names that cannot be represented under the generated
zone apex within DNS wire limits. A wildcard matches descendants at any
depth, not the base name. To include the base, configure both forms.

```text
set service dns forwarding filtering list hagezi-pro url 'https://raw.githubusercontent.com/hagezi/dns-blocklists/main/rpz/pro.txt'
set service dns forwarding filtering list hagezi-pro update-interval '480'
set service dns forwarding filtering list hagezi-pro max-size '32'
set service dns forwarding filtering allow-domain 'needed.example.com'
set service dns forwarding filtering block-domain 'ads.example.net'
commit
save
```

Use separate generated zones in this order: local allows (`rpz-passthru.`);
local blocks (`CNAME .`); enabled accepted feeds sorted by canonical list
name (`CNAME .`). Local allows win over local blocks and feeds for the same
evaluated QNAME, including when an allow wildcard overlaps a block exact
name. Duplicates across feeds are valid; the first winning zone gets
attribution for that name. With no match, resolution proceeds normally.
If Recursor reaches a CNAME target without a prior policy decision, that
target can match its own rule. Allowing only a target does not undo an
earlier block on its alias; a passthrough on the initial name suppresses
the lower-priority managed zones for that lookup.
The exact QNAME, wildcard and alias rules are integration-test requirements
on each supported binary, not a Python policy implementation.

Blocks are synthetic NXDOMAIN, with EDE 15 when the query supports EDNS;
passthrough has no filter EDE. Preserve existing DNSSEC behavior on the
unmodified path. Do not infer whether a lookup was blocked from its RCODE
alone. Render a 60 s TTL for generated rules. This does not invalidate
pre-existing answers or bound another client's cache.

### Feed format and sources

RPZ stands for Response Policy Zone. Use the provider's raw RPZ zone, not
its project page or outputs labeled hosts, domains, DNSMasq, or Adblock.
The file is a DNS master file with an SOA and at least one apex NS.
Each `IN CNAME .` rule returns NXDOMAIN for an exact name or a `*.`
wildcard. For example:

```dns
$TTL 60
@ IN SOA localhost. root.localhost. 1 3600 600 86400 60
@ IN NS localhost.
ads.example IN CNAME .
*.trackers.example IN CNAME .
```

Use a final public HTTPS URL on port 443; the downloader does not follow
redirects. These examples are opt-in. Start with one feed and check its
activation status after commit. Multiple large feeds can exceed the combined
rule and download limits even when they fit individually.

| Project | RPZ URL or compatibility note |
| --- | --- |
| [HaGeZi DNS Blocklists](https://github.com/hagezi/dns-blocklists) | [Pro RPZ](https://raw.githubusercontent.com/hagezi/dns-blocklists/main/rpz/pro.txt) |
| [OISD](https://oisd.nl/) | [Small RPZ](https://small.oisd.nl/rpz) or [Big RPZ](https://big.oisd.nl/rpz). Use one, not both. |
| [1Hosts](https://o0.pages.dev/) | [Lite RPZ](https://o0.pages.dev/Lite/rpz.txt). |
| [AdZeroList](https://github.com/eikarna/AdZeroList) | The `bind-rpz.conf` [release asset](https://github.com/eikarna/AdZeroList/releases/latest) redirects and is not a complete zone. Do not configure the asset URL or mirror it unchanged. A trusted source must serve a complete zone that meets Frontier's format and limits. |
| [nextgridit-team/DNS_Blocking](https://github.com/nextgridit-team/DNS_Blocking) | [Malware RPZ category](https://raw.githubusercontent.com/nextgridit-team/DNS_Blocking/main/rpz/categories/malware.rpz). The larger combined Security RPZ contains owners outside Frontier's length limit; use the category above. |
| [Phishing Army](https://phishing.army/downloads/) | [Phishing Army RPZ](https://phishing.army/download/phishing-army-rpz.zone). The file URL uses `/download/`; `/downloads/` is the format index. |

On the router, `show dns forwarding filtering sources` displays the RPZ
format and feed examples without requiring filtering to be configured.

## 3. Ingestion and scheduling

Use Python 3.11-compatible code and packaged dependencies; no runtime
`pip`. The existing conf-mode script performs deterministic validation and
generates the local policy from the candidate tree. It never resolves feed
names or fetches feeds. Use a systemd timer and a Python oneshot worker to
scan eligible feeds. A manual request queues an ID for this same worker,
coalesces repeated requests, and reports **queued**, not **loaded**.

- Make a new enabled feed immediately eligible after commit. Schedule from
  the last attempted refresh using monotonic time during the boot; display
  times in UTC. Add up to 60 s of scheduling jitter on normal periodic runs.
  Retry transient failures after 1, 2, 4, 8, 16, then 30 minutes, capped by
  `update-interval`. Honor a valid `Retry-After` for HTTP 429/503 up to the
  configured interval. Manual refresh may bypass backoff but not the
  one-minute minimum spacing per list or the global one-at-a-time limit.
  Order eligible work oldest due first so one failing list cannot starve
  another. After reboot recalculate due times from valid persisted timestamps;
  clock changes must not lead to a busy loop or indefinitely defer a list.
- Use CA and hostname verification with SNI; no HTTP redirects, implicit
  proxy, credentials, cookies, or compressed response bodies. Fetch from
  global-unicast addresses only. Reject local, private, link-local, shared,
  unspecified, reserved and multicast endpoints (including mapped addresses),
  and pin the connection to an approved DNS answer while still verifying the
  original TLS hostname. A public mirror must use its final HTTPS URL.
  Admins must trust the provider: HTTPS does not establish that a feed's
  blocking decisions are correct.
- Set a 10 s connect/handshake limit, a 10 s idle read limit and a 60 s total
  deadline including name resolution. Check `Content-Length` when present,
  count bytes as they are streamed regardless of headers, and reject
  truncated, oversized or non-successful responses. The coordinator enforces
  the wall deadline even if a worker is stuck resolving a name. Run network
  I/O and parsing without privilege to write committed policy or contact
  Recursor's control socket.
- For the same source identity (list ID plus normalized URL), send accepted
  ETag/Last-Modified validators. `304` is success only if a matching valid
  copy is available; otherwise retry unconditionally within budget (or retry
  at the next attempt). A matching-body `200` is likewise a refresh without
  reloading an already proven generation. Never adopt validators from a
  rejected download. Do not print the URL query string, response content or
  unsanitized remote errors to status or journals.

Accept a bounded DNS master-file subset: ASCII records, UTF-8 comments,
parenthesized SOA, optional `$TTL` and one opening `$ORIGIN`, one SOA and at
least one apex NS, and only IN QNAME `CNAME .` policy records. An omitted
origin with an `@` SOA (the ticket's feed) is valid. Normalize policy owners
relative to the feed's apex. Reject out-of-zone owners, non-QNAME RPZ
namespaces, other RR types/actions, unrecognized directives including
`$INCLUDE`/`$GENERATE`, markup, and a file with no policy entries. Count
unique exact or wildcard rules separately; deduplicate identical records.
Use the distro's `python3-dnspython` for DNS name/RR parsing, with a bounded
streaming reader, not a full in-memory zone in the coordinator. Generate
canonical RPZ bytes from validated names and fixed data; never load the
download directly or insert feed text into Lua. The generated zone identity
and its SOA serial are derived from the rule content. The publisher's
validated uint32 SOA serial is informational metadata only; publishers may
reuse or wrap it.

There is no fixed aggregate rule-count limit. Bound each feed at 600,000
unique rules, all accepted feed downloads at 64 MiB, and enforce the
per-zone and parser resource limits. Before activation, require estimated
headroom of 32 MiB plus 256 bytes per rule across both the current and
candidate managed policies, since both may be resident during reload. This
is an admission estimate, not a measured memory guarantee; qualify peak
memory and DNS response time on the smallest supported router. Insufficient
headroom rejects activation and preserves the last known-good policy.
Limit physical lines to 16 KiB and logical records to 32 KiB; reject NUL
and control characters other than tab and newline (CRLF is accepted).

## 4. Ownership, publication and cache behavior

`/config/dns-filtering/` is the root-only durable cache, containing an atomic
manifest and immutable validated zone objects. Record schema version, source
identity, body and artifact hashes, publisher SOA serial, rule count, byte
sizes, validators and refresh/activation times. Stage and `fsync` files on the
same filesystem as their destination, rename and `fsync` the directory for
the final manifest. Publish all new references before garbage collection.
Keep the accepted generation plus any in-progress rollback reference;
bound temporary space and collect abandoned files on reconciliation.
Use trusted directory descriptors, reject symlinks and invalid ownership,
and grant `pdns` read-only access only to generated runtime policy under
`/run/vyos/dns-filtering/`. Do not put URL metadata, credentials or query
events in the Recursor-readable directory.

The applied config is authoritative; the persistent cache is not a second
configuration source. Rehydrate only validated, currently eligible objects
on boot, with no network requirement. First-load lists are pending; corrupt
or missing caches do not stop forwarding or local policy. Disable keeps a
compatible cache; delete withdraws and prunes it. A URL change or lower
size limit that excludes the cached object explicitly withdraws that object
from use; it does not keep filtering against the former source or limit.
On a saved-config rollback or image switch, use only data found in the
selected image's `/config` that still matches; otherwise fetch again.
Do not synchronize accepted artifacts between VRRP peers. Configure each
peer and verify its own loaded state before relying on failover.

### Activation transaction

1. The worker downloads and validates outside the activation lock. Capture
   the config generation and normalized feed identity before fetching.
   Under the lock recheck the apply barrier, running desired state and
   aggregate budget; discard late results from a disabled, removed or
   superseded config. File writes for commit and worker publication, and
   hostsd Lua reloads, serialize on a shared lock. The policy reload and
   witness run outside it, because they take minutes at millions of rules.
   Before it promotes or restores, a publisher retakes the lock and confirms
   it still owns the publication: no foreign apply barrier, an unchanged
   desired generation (worker), its own journal token, and its own include
   bytes. Otherwise it stops as superseded and writes nothing. hostsd sends
   `reload-lua-config` only when its own Lua changed, and `reload-zones`
   only when forward zones changed. It retries an unacknowledged command on
   the next apply. DNS conf-mode must not call hostsd while
   holding a lock that the hostsd request will acquire. Fence background
   publication across an ordinary DNS apply; ordinary hostsd changes continue
   to use the last stable RPZ include.
2. Build a complete immutable runtime generation and publish its include
   atomically at a stable path read by the base DNS Lua template. Preserve
   trust anchors, hostsd and `zone-cache` from the base template. Only the
   feature-owned include changes on a filtering-only commit; do not
   regenerate the base resolver settings or invoke `reload-or-restart` on
   that path. Mixed changes use the existing ordinary DNS lifecycle.
   Filtering-only commits immediately apply local additions and policy
   withdrawals through the same transaction. They may schedule remote work,
   but never wait for HTTP.
3. Ask the existing private control socket for `reload-lua-config`, with no
   filename argument. Verify the live process epoch (boot ID, PID and start
   time) and the entire expected loaded set before promotion. The baseline
   witness is `rec_control dump-rpz <policyName> -` streamed to a bounded
   verifier, not used on every `show`. Match    the loaded owner/action fingerprint (including the digest-derived apex)
   and expected policy rule count for every
   managed zone; verify expected removals are absent. Keep stable policy
   names for counters. Recursor 4.8.8 file loads can leave a synthetic serial
   in the dump, so do not use that serial as the witness. Prefer a cheaper
   native witness only if it proves the same generation and removals on
   both binaries. Qualify the dump overhead: it can delay DNS replies.
4. Only after verification, atomically promote the durable manifest and
   report the new runtime generation active. On control error, timeout,
   per-zone mismatch or durable write failure, restore and reload the
   previous verified include; verify restoration before reporting it active.
   Keep durable last known-good data. A per-file failure on these packages
   can briefly expose a partial set before rollback; do not report it
   loaded. If the resolver times out, serialize compensation after the
   outstanding reload, retain its referenced files, and mark `unknown`
   until the process is reconciled. Do not restart DNS as a refresh
   fallback. Surface synchronous policy publication failures from config
   apply as config errors and restore the prior effective filtering state;
   at boot, report unavailable cached policies without preventing DNS start.
5. After a coordinator crash, PID change or reboot, reconcile from committed
   config and durable state. Do not trust a runtime witness from another
   process epoch. Restore the last committed include after an interrupted
   publication, verify after Recursor is ready, then resume refreshes.
   Failed recovery attempts back off on the feed retry schedule (60 s
   doubling to 30 min) within one config generation; a new commit resets it.
   If no eligible policy can be loaded, DNS still starts and the error is
   visible. Removing the filtering subtree publishes and verifies an empty
   policy before stopping its timer and history; removing DNS forwarding
   also stops Recursor via the existing lifecycle. Neither action may
   permit a stale worker to republish a removed policy.

Do not globally flush caches for routine list refreshes. Before 5.5 the
packet cache can continue serving old positive or negative answers after a
successful live policy change, including removal. After local-rule changes
request targeted wipes for the changed names (a subtree for wildcards), up
to 256 names per commit. Larger changes, alias dependencies and full-feed
refreshes rely on normal cache expiry, unless the operator explicitly runs
the existing `reset dns forwarding domain <name>` or `reset dns forwarding all`
commands. A failed wipe is a cache warning, not a failed load. Report cache
behavior, not immediate client-visible convergence. On 5.5 or newer test
native QNAME cache invalidation separately, including deletion; do not
assume it clears all older or client-cached answers.

## 5. Operator contract

```text
show dns forwarding filtering sources
show dns forwarding filtering lists
show dns forwarding filtering list hagezi-pro
show dns forwarding filtering statistics
show dns forwarding filtering blocked count 20
update dns forwarding filtering list hagezi-pro
```

Use existing VyOS op-mode dispatch and authorization. `list` and `update`
complete only configured list IDs; unknown lists, disabled update targets
and unconfigured subsystems have explicit errors. Read commands return
normal CLI tables and versioned structured output via the standard op-mode
raw interface. Stable fields:

| View | Contract |
| --- | --- |
| `lists` / `list` | `name`, `state`, `refresh_in_progress`, `refresh_queued`, `rule_count`, `download_bytes`, `zone_bytes`, `loaded_serial` (publisher SOA of the verified artifact), `last_attempt_at`, `last_success_at`, `loaded_at`, `next_refresh_at`, `last_error` (`code`, sanitized `message`, `at`). Null if not known/not applicable. Include effective interval and max size in `list`. `last_success_at` advances on an accepted first load, replacement, unchanged body or valid 304; `loaded_at` changes only when application is verified. |
| `statistics` | Per-resolver-epoch total `queries`, `block_policy_evaluations` and `policy_matches`, plus the counter scope and cache-coverage caveat (raw schema version 2). Read `get-all` for `questions` and `policy-result-nxdomain`, and `rec_control get policy-hits` for the match total: `get-all` omits that labelled counter, and the control socket has no per-policy counters on 4.8.8 or 5.4.9. The match total includes allow (passthru) matches; label it as block and allow. Counts are not query histories; cached responses may not increment policy-evaluation counters. Label missing/ambiguous values unavailable, not zero, and do not subtract evaluations from total queries to invent an allowed/answered count. |
| `blocked` | Only when configured and authorized. Newest first, default `20`, valid range `1..200`. Each observed blocked response records UTC timestamp, escaped QNAME, QTYPE, stable policy/list ID and masked client network. Return collector health and loss/coverage separately from an empty result. |
| `update` | Return the named queue result (`queued`, `already queued`, or `running`). Never stores URL overrides or claims that a policy has loaded; inspect list status for completion. |

`state` is `disabled`, `pending` (eligible, no verified first load and
no failure), `active` (verified), `active-stale` (verified, most recent
refresh failed), `inactive` (no eligible verified copy after failure or
while Recursor is stopped), or `unknown` (active state could not be
verified). A missing metric is not a missing zone. A failed update that
retains the old policy still shows the old serial, size and count. Apply
the same contract to CLI and raw reads. No VyView integration is shipped
in this repository. Any future integration may consume redacted list and
statistics data only, not update commands or query history.

Commit and save the configuration above on an image with T9806. Check
`show dns forwarding filtering list hagezi-pro` for `active`; a first load
without a reachable source is fail-open for that list. Previously accepted
compatible lists are available on offline boot and remain active on refresh
failure. For maintenance, `set service dns forwarding filtering list
hagezi-pro disable` withdraws that list but keeps its cache. `delete service
dns forwarding filtering list hagezi-pro` removes the list and its cache.
`delete service dns forwarding filtering` removes the entire feature
configuration. Commit each change; if needed, clear an affected name's
resolver cache and allow client caches to expire. Repeat setup and verification
on each VRRP peer; cached policies are not replicated.

## 6. Private, opt-in history

Use Recursor's native tagged response-only protobuf export into a dedicated
loopback-only, systemd-owned TCP listener. Do not enable a Recursor webserver
or advertise a new management endpoint. Hold the listener socket while the
feature is enabled so a collector restart cannot redirect logs to another
process. Enable export only after verifying the listener is owned by the
feature. Configure nonblocking/asynchronous reconnect and bounded exporter
queues. Reject malformed or oversized 16-bit-length frames in a bounded
unprivileged Python collector, with connection and read limits. Decode just
the required Recursor protobuf fields with a bounded Python decoder, rather
than generating or installing a separate schema binding. Keep only
`NXDOMAIN` policy actions from owned block zones; ordinary NXDOMAIN and
local allows never appear in the history. Apply IPv4 `/24` and IPv6 `/56`
masking in Recursor and again before retaining an event. This is a
best-effort diagnostic stream, not an audit trail or a second source of
lifetime counters.

Keep at most 1,024 events in RAM and no older than 15 minutes. Do not
write events to disk, syslog, stdout or crash dumps; clear the ring when
logging or DNS is disabled or the collector restarts. Serve it only through
an authorized interactive CLI read path over a private Unix socket. Use
`set service dns forwarding filtering logging enable` and commit to enable
it, or delete that node and commit to turn it off and clear the history.
Collector failures,
overflows or unsupported export surface as degraded/unavailable history and
do not block DNS, updates or statistics. Do not expose addresses, names, or
the history through VyView or a new HTTP API.

## References

- [T9806 issue and prototype](https://vyos.dev/T9806)
- [PowerDNS RPZ evaluation, settings and cache behavior](https://doc.powerdns.com/recursor/lua-config/rpz.html)
- [PowerDNS local control commands and dump caveats](https://doc.powerdns.com/recursor/manpages/rec_control.1.html)
- [PowerDNS Recursor metrics](https://doc.powerdns.com/recursor/metrics.html) and [protobuf events](https://doc.powerdns.com/recursor/lua-config/protobuf.html)
- [Recursor 4.8.8 file loader](https://github.com/PowerDNS/pdns/blob/rec-4.8.8/pdns/rpzloader.cc) and [Recursor 5.4.0 activation](https://github.com/PowerDNS/pdns/blob/rec-5.4.0/pdns/recursordist/rec-main.cc)
- [VyOS forwarding conf-mode](https://github.com/vyos/vyos-1x/blob/f307bdf31965576ca0e775dcb071d8309063a7ae/src/conf_mode/service_dns_forwarding.py) and [hostsd reload path](https://github.com/vyos/vyos-1x/blob/f307bdf31965576ca0e775dcb071d8309063a7ae/src/services/vyos-hostsd) at the rolling patch baseline
- [Frontier vyos-1x build and overlay rules](../data/AGENTS.md)
