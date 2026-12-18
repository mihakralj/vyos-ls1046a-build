# Frontier DNS forwarding filtering (T9806)

**Status:** Implemented; image qualification is still open. This spec defines the first release. The [implementation plan](../plans/DNS-FORWARDING-FILTERING-PLAN.md) tracks build gates and board tests. No router changes are needed to review this design.

## 1. Scope and design choices

[VyOS T9806](https://vyos.dev/T9806) adds opt-in DNS blocking on top of PowerDNS Recursor's native Response Policy Zones (RPZ). VyOS Frontier runs this feature inside the existing `service dns forwarding` resolver on both `rolling` and `trixie` channels. Python owns configuration, feed fetches, validation, publication, and reporting. PowerDNS Recursor alone evaluates DNS queries. The only Lua is the generated Recursor file. There is no custom per-query Lua hook and no tie to the packet forwarding dataplane.

Keeping filtering inside the existing resolver is a real design fork. One strong alternative, raised during spec review, is a two-resolver model: leave the default Recursor untouched and run a second filtering instance on separate listen addresses per network. That split has clear merit. It shields unfiltered subnets from policy reloads and makes per-network opt-in direct. Frontier took that isolation concern seriously: filtering commits write only a separate Lua include, never restart Recursor, and pass a `MemAvailable` admission check before reload. Still, running a second Recursor doubles process supervision, splits cache RAM, and complicates `vyos-hostsd` reloads on small routers. For v1, Frontier stays with one Recursor instance to keep one cache, one service lifecycle, and one `vyos-hostsd` path. The trade-off is plain: per-client and per-network policy splits stay out of v1.

T9806 cites a scratch run of PowerDNS Recursor 4.8.8 loading HaGeZi Pro (467,562 rules, about 0.8 s to load, roughly 90 MiB extra RSS) and returning `NXDOMAIN` with EDNS Extended DNS Error (EDE) 15. Treat that as a prototype check, not an installed-image limit or reload benchmark. On `trixie`, Frontier also ships `vyos-1x-073-pdns-recursor-5.patch`, which keeps legacy settings on Recursor 5.4 and reads trust anchors from `/usr/share/dns/root.key`. One Lua file contract must work on both channels. Do not port the resolver to YAML for this feature. Qualification tests only the packages built into the Frontier images, not assumed Debian or upstream versions.

VyOS DNS `apply()` normally ends with `systemctl reload-or-restart`, and `vyos-hostsd` also runs `reload-lua-config`. Filtering-only commits must stay distinct from normal DNS commits and keep both reload paths in sync. On both Recursor versions, a bad `rpzFile` can be skipped while the reload command still exits zero. A clean exit code never proves a list is live.

Out of scope for v1: hosts, plain-domain, and Adblock imports; AXFR and IXFR zone transfers; IP, client, and NS triggers; feed actions other than `NXDOMAIN`; per-client or per-network rules; HA list sync; forced DNS interception; and external query logs or blocked-query history. Blocking works only for clients that use this forwarding service. It is neither a firewall nor a malware-detection guarantee.

## 2. Configuration and policy

All nodes live under `service dns forwarding filtering`. Defaults apply only when that subtree exists. No lists or worker run by default. Existing non-filtering DNS setups need no migration.

| Node | Type and rules | Default |
| --- | --- | --- |
| `list <name>` | Tag matching `[a-z0-9][a-z0-9-]{0,31}`; at most eight named lists, counting disabled ones. Names `allow`, `block`, `vyos-allow`, and `vyos-block` are reserved. | None |
| `list <name> url <https-url>` | Required, even when disabled. Direct HTTPS DNS host on port 443 (implicit or explicit), path, and optional query, up to 2,048 ASCII bytes. No credentials, fragment, IP literal, spaces, control bytes, or invalid URI characters. | None |
| `list <name> update-interval <hours>` | Integer, 1 to 168. The scheduler uses this value, not the feed SOA refresh field. | 8 |
| `list <name> max-size <MiB>` | Integer, 1 to 32. Counts raw wire bytes before parsing. All list limits added together, counting disabled feeds, must stay at or below 64 MiB. | 8 |
| `list <name> disable` | Presence flag. Stops fetches and withdraws the zone from Recursor, while keeping valid cached files on disk. | Absent |
| `allow-domain <name>` and `block-domain <name>` | Multi-value. Case-insensitive ASCII DNS names (including IDNA A-labels), optional final dot, optional full first-label `*.`. Normalized and deduplicated per set. Up to 4,096 distinct names across both sets. | Empty |

Reject empty or root names, bare `*` (global wildcards), nested or mid-label wildcards, DNS or zone escapes, RPZ meta suffixes (`rpz-client-ip`, `rpz-ip`, `rpz-nsdname`, `rpz-nsip`), labels that begin or end with a hyphen, and labels with characters outside ASCII letters, digits, hyphens, and underscores. Also reject names past 219 characters (the limit that fits under the generated `rpz-vyos-<24-hex>.` apex within the 253-character DNS name limit). A wildcard hits child names at any depth, never the base name. Add both forms to match the base domain as well.

```text
set service dns forwarding filtering list hagezi-pro url 'https://raw.githubusercontent.com/hagezi/dns-blocklists/main/rpz/pro.txt'
set service dns forwarding filtering list hagezi-pro update-interval '8'
set service dns forwarding filtering list hagezi-pro max-size '32'
set service dns forwarding filtering allow-domain 'needed.example.com'
set service dns forwarding filtering block-domain 'ads.example.net'
commit
save
```

RPZ checks run top-down across separate generated zones in fixed order: local allows (`rpz-passthru.`), local blocks (`CNAME .`), and then enabled accepted feeds sorted by list name (`CNAME .`). Local allows take precedence over local blocks and remote feeds for the same QNAME, even when an allow wildcard overlaps an exact block. Duplicate rules across feeds are valid; the first matching zone claims the hit. If nothing matches, normal DNS lookup runs.

CNAME chains follow the same order. If Recursor chases a CNAME target with no prior hit, that target can still match a rule. Allowing a CNAME target alone does not undo an earlier block on its alias, because Recursor checks the alias first. In the other direction, a passthrough hit on the first name skips all lower-priority managed zones for that lookup. Exact QNAME, wildcard, and alias behavior are integration-test checks on each Recursor binary, not rules coded in Python.

Blocked names return synthetic `NXDOMAIN` with EDE 15 (`Blocked by <policyName>`) when the query uses EDNS. Passthrough answers carry no filter EDE. Normal DNSSEC checks stay intact on unmodified paths. Never guess that a lookup was blocked from its response code (RCODE) alone. Generated rules use a 60 s Time To Live (TTL). That TTL does not purge old cached answers or cap client caches.

### Feed format and sources

Many blocklist projects publish the same domain data in several formats: hosts files, plain domain lists, DNSMasq files, and Adblock rules. Frontier reads only the raw RPZ master file. That file is a DNS zone with one SOA, at least one apex NS, and `IN CNAME .` rows for exact names or `*.` wildcards:

```dns
$TTL 60
@ IN SOA localhost. root.localhost. 1 3600 600 86400 60
@ IN NS localhost.
ads.example IN CNAME .
*.trackers.example IN CNAME .
```

Give a final public HTTPS URL on port 443. The fetcher never follows HTTP redirects. Every example below is opt-in. Start with one feed and check that it turns `active` after commit. Stacking large feeds can breach the shared download cap, free RAM headroom, or reload time budget even when each list fits alone. More rules do not mean better filtering, and heavy lists can break real services. Pick the smallest list that fits your goal and test client traffic.

| Project | RPZ URL or compatibility note |
| --- | --- |
| [HaGeZi DNS Blocklists](https://github.com/hagezi/dns-blocklists) | [Pro RPZ](https://raw.githubusercontent.com/hagezi/dns-blocklists/main/rpz/pro.txt) |
| [OISD](https://oisd.nl/) | [Small RPZ](https://small.oisd.nl/rpz) or [Big RPZ](https://big.oisd.nl/rpz). Use one, not both. |
| [1Hosts](https://o0.pages.dev/) | [Lite RPZ](https://o0.pages.dev/Lite/rpz.txt). |
| [AdZeroList](https://github.com/eikarna/AdZeroList) | The `bind-rpz.conf` [release asset](https://github.com/eikarna/AdZeroList/releases/latest) redirects and is not a full zone. Do not use that URL or mirror it as-is. A trusted host must serve a full zone that meets Frontier's rules and limits. |
| [nextgridit-team/DNS_Blocking](https://github.com/nextgridit-team/DNS_Blocking) | [Malware RPZ category](https://raw.githubusercontent.com/nextgridit-team/DNS_Blocking/main/rpz/categories/malware.rpz). The full Security RPZ has owners past Frontier's length cap; use the category link above. |
| [Phishing Army](https://phishing.army/downloads/) | [Phishing Army RPZ](https://phishing.army/download/phishing-army-rpz.zone). The zone URL uses `/download/`; `/downloads/` is the index page. |

On the router, `show dns forwarding filtering sources` prints the RPZ format help even when filtering is not set up.

## 3. Fetching, parsing, and timing

The fetch and schedule code targets Python 3.11 and uses packaged dependencies (`python3-dnspython`), with no runtime `pip`. The conf-mode script validates inputs and builds local rules from the candidate tree. It never resolves feed hosts or hits the network. A systemd timer (`vyos-dns-filtering.timer`) wakes a locked-down oneshot worker (`vyos-dns-filtering.service`, capped at `MemoryMax=256M` and `TimeoutStartSec=6min`) to check due feeds. A manual update queues a list name for that same worker, coalesces repeated requests into one job, and replies `queued` (or `already queued` or `running`), never `loaded`.

- **Timing and retry:** A new enabled feed is due right after commit. Within a boot, compute due times from the last try with a monotonic clock, and display times in UTC. Add deterministic scheduling jitter (0 to 60 s) on routine runs. Retry transient errors after 1, 2, 4, 8, 16, and then 30 minutes, capped by `update-interval`. Honor a valid `Retry-After` on HTTP 429 or 503 up to that cap. Manual runs skip backoff, yet still obey the 1-minute floor per list and the global one-at-a-time rule. Run the oldest-due list first so one broken feed cannot starve the rest. After reboot, recompute due times from saved timestamps. Clock jumps must not cause a spin loop or push a list out forever.
- **TLS and trust:** Check CA chains and hostnames with SNI. Reject HTTP redirects, implicit proxies, credentials, cookies, and compressed bodies. Connect only to global-unicast IPs. Block local, private, link-local, shared, unspecified, reserved, special IPv6, and multicast targets (including mapped IPs). Pin the TCP socket to the vetted DNS answer while checking the original TLS host. Public mirrors must use their final HTTPS URL. You still have to trust the list author: HTTPS proves who sent the file, not that every block inside it makes sense.
- **Timeouts and sandboxing:** Enforce a 10 s connect and TLS limit, a 10 s idle read limit, and a 60 s total wall cap including DNS lookup. Check `Content-Length` when sent, count raw stream bytes no matter what headers say, and drop short, oversized, or error replies. The coordinator cuts off the wall clock even if a worker hangs in DNS lookup. Network I/O and parsing run without privileges to write live policy or touch Recursor's control socket, inside an unprivileged helper (`nobody:nogroup`) bounded by a 176 MiB virtual address-space cap (`RLIMIT_AS`) and 64 MiB file-size cap (`RLIMIT_FSIZE`).
- **Cache validators and redaction:** Send saved `ETag` and `Last-Modified` cache validators for each source key (list ID plus normalized URL). HTTP 304 counts as a successful refresh only when a matching valid file is on disk; if not, retry without validators within budget or on the next run. A matching-body HTTP 200 bumps timestamps without reloading an already proven zone. Never keep validators from a failed fetch. Strip URL query strings, response bodies, and raw remote errors from status views and logs.

The parser accepts a tight DNS master-file subset: ASCII records, UTF-8 comments, multi-line SOA blocks in parentheses, optional `$TTL`, at most one `$ORIGIN` before records, one apex SOA, at least one apex NS, and `IN` QNAME `CNAME .` rules. A missing `$ORIGIN` with an `@` SOA (as in HaGeZi Pro) is valid. Normalize owners against the feed apex. Skip valid `CNAME` targets other than `.` and non-QNAME RPZ namespaces (`rpz-client-ip`, `rpz-ip`, `rpz-nsdname`, `rpz-nsip`). Reject out-of-zone owners, malformed records, other RR types or classes, unknown directives such as `$INCLUDE` and `$GENERATE`, markup, and files with zero valid rules. Deduplicate identical rules while counting an exact name and its `*.` wildcard as distinct entries in `rule_count`. Parse through packaged `python3-dnspython` in a bounded stream instead of loading a full zone in the coordinator. Emit clean canonical RPZ bytes (`$TTL 60`, `$ORIGIN rpz-vyos-<24-hex>.`) from vetted names and fixed templates. Never feed raw downloads to Recursor or paste feed text into Lua. Derive the zone apex hash and SOA serial from the rule set itself. Keep the feed's uint32 SOA serial only as display data, since publishers reuse or wrap it.

Frontier sets no fixed total rule cap. Instead, each feed stops at 600,000 unique rules, 2,000,000 lines, 16 KiB per raw line, 32 KiB per logical record, and 64 MiB per built zone file, while configured `max-size` limits and accepted feed downloads are each capped at 64 MiB in aggregate. Reject NUL and control bytes other than tab and newline (CRLF is fine). Before loading, require `MemAvailable` headroom of 32 MiB plus 256 bytes per rule across both the live and candidate zones, because both copies can sit in RAM during a reload. That math is an admission check, not a hard RAM proof; peak RSS and DNS latency still need board tests on the smallest router. When headroom is short, reject the load and keep the last good policy live.

## 4. Files, ownership, and live reloads

`/config/dns-filtering/` is the root-only cache on disk. It holds one atomic manifest (`manifest.json`) and immutable vetted zone files (`objects/<sha256>.rpz`). The manifest records its schema version, and each list entry tracks source key, body and zone SHA-256 hashes, feed SOA serial, rule count, byte sizes, HTTP validators, and refresh or load times. Stage and `fsync` new files on the same filesystem, rename atomically, and `fsync` the parent directory for the manifest. Publish all new references before pruning old files. Keep the live generation plus any active rollback copy, bound temporary space, and sweep orphans on sync. Open directories via trusted file descriptors, reject symlinks and invalid ownership, and grant `pdns` read-only access only to generated runtime policy files (`0644`) under `/run/vyos/dns-filtering/`. Never expose URL metadata, credentials, or query events in any Recursor-readable file (root-only runtime state such as `desired.json` stays mode `0600`).

The running config is the source of truth; the disk cache is never a second config store. On boot, load only vetted cached files that still match the config, with no network needed. Brand-new lists start `pending`. Missing or bad caches never break DNS forwarding or local rules. `disable` keeps a valid cache on disk; `delete` withdraws both the live zone and its files. Changing a URL or lowering `max-size` so the cached file no longer fits drops that zone right away instead of keeping old rules alive. On a saved-config rollback or image switch, reuse only matching files from that image's `/config` and fetch the rest fresh. Do not sync cached files between VRRP peers; configure and verify each peer independently before trusting failover.

### Activation steps

Live reloads run in four stages so big zone loads never block commits or `vyos-hostsd`, and any error leaves Recursor in a clear state.

1. **Stage, lock, and fence:** The worker fetches and parses with no locks held, grabbing the config generation and source key up front. Under `publication.lock`, it checks the apply barrier, desired state, and total byte cap, then drops late work from disabled, deleted, or older configs. Conf-mode and the worker share `publication.lock` for file writes. Live Recursor reloads and verification hold a separate `recursor.lock`, so `reconcile()` does not hold `publication.lock` across a slow reload. Before a commit or rollback write, the writer retakes `publication.lock` and checks that it still owns the publication: no other apply barrier, same desired generation (for workers), same journal token, and same include bytes. If not, it stops cleanly and writes nothing. `vyos-hostsd` swaps its Lua and forward-zone files atomically, queues reloads only when bytes change, and its background thread retries unacknowledged commands (backing off from 1 s to 60 s) as well as on the next apply. A process-tied apply barrier blocks worker writes during normal DNS commits.
2. **Write runtime include:** Build one full immutable runtime set and swap `/run/vyos/dns-filtering/recursor.conf.lua` atomically at the fixed path read by the base DNS Lua template. Keep trust anchors, `vyos-hostsd`, and `zone-cache` untouched in that base template. Filtering-only commits touch only this include file; they skip base config writes and never call `systemctl reload-or-restart`. Mixed commits use the normal DNS path. Filtering-only commits apply local rules and list removals right away in the same transaction. They may trigger the worker asynchronously for remote feeds, yet never block on HTTP.
3. **Reload, witness, and flush cache:** Call `reload-lua-config` (with no filename argument) over Recursor's local control socket inside the 120 s activation window. Check the live process epoch (boot ID, PID, and start time) and the full expected zone list before promoting anything. The baseline witness streams `rec_control dump-rpz <policyName> -` into a bounded checker (96 MiB cap, never run by `show`). Match the live owner-and-action hash (including the digest apex) and exact rule count for every managed zone, and confirm removed zones are gone. Keep fixed policy names (`vyos-allow`, `vyos-block`, `vyos-<list>`) so counters stay intact. Recursor 4.8.8 file loads can show a synthetic serial in `dump-rpz`, so never trust that serial as proof. Use a cheaper native witness only if it proves the exact same load and removal state on both binaries, and measure dump delay under load because streaming can slow DNS replies. After a proven live change or rollback, flush Recursor's cache with `rec_control wipe-cache '.$'` before marking the load active. A Lua reload alone leaves stale hits and misses in the packet cache, and a full wipe clears wildcard and alias links too. An unchanged policy set skips the wipe. Treat a failed wipe as a failed load. Client caches stay untouched.
4. **Promote, roll back, and recover:** Swap the manifest atomically and report the new set active only after the witness and cache wipe pass. On socket error, timeout, zone mismatch, wipe failure, or disk error, restore and reload the last proven include, verify it came back, and keep last good data on disk. Because a bad file on these Recursor builds can expose a partial zone set for a moment before rollback, never report it loaded. If Recursor times out, serialize compensation after the outstanding reload finishes, retain its referenced files, and report `unknown` until synced; never restart Recursor as a fallback. Synchronous publication failures during config apply fail the commit and restore the prior effective filtering state; boot-time failures defer verification and report unavailable cached zones without stopping DNS. After a crash, PID change, or reboot, sync from config and disk without trusting proof from an old epoch. Restore the last committed include after a broken write, verify it once Recursor is up, and resume fetches. Failed boot or sync tries back off on the feed retry curve (60 s doubling to 30 min) within one config generation; a new commit resets it. If no valid zone loads, DNS still boots and shows the error. Deleting `service dns forwarding filtering` writes and verifies an empty include before stopping the timer. Deleting `service dns forwarding` stops Recursor via the normal path. Neither path may let a late worker bring back a removed zone.

## 5. Operator commands

```text
show dns forwarding filtering sources
show dns forwarding filtering lists
show dns forwarding filtering list hagezi-pro
show dns forwarding filtering statistics
update dns forwarding filtering list hagezi-pro
```

All commands use normal VyOS op-mode dispatch and checks. `update` works only on the local CLI and blocks headless API clients (`VYOS_HEADLESS_CLIENT`). Tab completion for `list` and `update` shows only configured list names. Unknown lists, disabled update targets, and unconfigured setups return clear errors. Read commands print human-readable CLI output (tables for list status and statistics) and versioned JSON via the standard raw op-mode path.

| View | Contract |
| --- | --- |
| `lists` / `list` | Raw schema version 1. Fields: `name`, `state`, `refresh_in_progress`, `refresh_queued`, `rule_count`, `download_bytes`, `zone_bytes`, `loaded_serial` (feed SOA of the proven zone), `last_attempt_at`, `last_success_at`, `loaded_at`, `next_refresh_at`, `last_error` (`code`, sanitized `message`, `at`), plus `update_interval_hours` and `max_size`. Use null when unknown or not in use. `last_success_at` moves on a valid first load, swap, unchanged 200 body, or valid 304; `loaded_at` moves only after live verification. |
| `statistics` | Raw schema version 2. Per-process-epoch totals for `queries`, `block_policy_evaluations`, and `policy_matches`, plus `resolver_epoch`, `counter_scope` (which carries the cache-coverage caveat), `lists`, and `available`. Read `get-all` for `questions` and `policy-result-nxdomain`, and `rec_control get policy-hits` for the match total: `get-all` skips that labeled counter, and the socket has no per-zone counters on 4.8.8 or 5.4.9. Because `policy-hits` counts both block and allow (`rpz-passthru`) hits, label it as block and allow. Counts are not query logs, and cached replies may skip RPZ checks. Show missing or ambiguous counts as `unavailable` in CLI output (`null` in raw JSON), never zero, and do not subtract blocks from total queries to guess an allowed count. |
| `update` | Prints `<name>: queued`, `<name>: already queued`, or `<name>: running`. Never stores URL overrides or claims a zone is live; check `list` status for completion. |

Each list sits in one of six states: `disabled`, `pending` (eligible, no proven first load, no error yet), `active` (proven on the current process epoch), `active-stale` (proven, latest fetch failed), `inactive` (no valid copy after an error or while Recursor is down), or `unknown` (live state could not be proven). A missing metric is not a missing zone. When a fetch fails and the old zone stays live, `lists` and `list` still show the live zone's serial, sizes, and rule count. CLI tables and raw JSON share the same rules. No VyView panel ships in this repository; any future integration may read redacted list and counter data only, never run updates.

To enable filtering on an image with T9806, commit and save the commands in §2, then check `show dns forwarding filtering list hagezi-pro` for `active`. A first load with no live upstream fails open for that list. Valid cached lists work across offline boots and stay live through fetch errors. For routine maintenance, `set service dns forwarding filtering list hagezi-pro disable` drops the live zone while keeping its cache, `delete service dns forwarding filtering list hagezi-pro` drops both the list and its files, and `delete service dns forwarding filtering` removes the entire filtering configuration. Commit each edit and let client caches expire. Repeat setup and checks independently on every VRRP peer, because cached zones never sync across peers.

## References

- [T9806 issue and prototype](https://vyos.dev/T9806)
- [PowerDNS RPZ evaluation, settings and cache behavior](https://doc.powerdns.com/recursor/lua-config/rpz.html)
- [PowerDNS local control commands and dump caveats](https://doc.powerdns.com/recursor/manpages/rec_control.1.html)
- [PowerDNS Recursor metrics](https://doc.powerdns.com/recursor/metrics.html)
- [Recursor 4.8.8 file loader](https://github.com/PowerDNS/pdns/blob/rec-4.8.8/pdns/rpzloader.cc) and [Recursor 5.4.0 activation](https://github.com/PowerDNS/pdns/blob/rec-5.4.0/pdns/recursordist/rec-main.cc)
- [VyOS forwarding conf-mode](https://github.com/vyos/vyos-1x/blob/f307bdf31965576ca0e775dcb071d8309063a7ae/src/conf_mode/service_dns_forwarding.py) and [hostsd reload path](https://github.com/vyos/vyos-1x/blob/f307bdf31965576ca0e775dcb071d8309063a7ae/src/services/vyos-hostsd) at the rolling patch baseline
