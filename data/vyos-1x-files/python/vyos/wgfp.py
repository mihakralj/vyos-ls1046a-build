# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

"""Serialized DPAA1 WireGuard fast-path (wgfp_peer) binding reconciler and status helpers.

Static `interfaces wireguard wg*` devices and an optional `vpn tailscale`
kernel WireGuard link share one sysfs binding list (`wgfp_peer`, capped at
`WGFP_MAX_BIND = 8`). All mutations serialize under one flock, bind enabled
static interfaces first, never add a TUN link, never defer static WireGuard
for an optional link, respect `wgfp_peer_lease`, and confirm unbinding on
readback before a kernel link is deleted.
"""

from contextlib import contextmanager
import errno
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import tempfile

from vyos import ConfigError

WGFP_PARAM = '/sys/module/wireguard/parameters/wgfp_peer'
WGFP_LEASE_PARAM = '/sys/module/wireguard/parameters/wgfp_peer_lease'
WGFP_REVOKE_PARAM = '/sys/module/wireguard/parameters/wgfp_revoke'
DPAA_STATS_SW = '/sys/kernel/debug/dpaa_wgfp/stats_sw'
SYS_NET = '/sys/class/net'
LOCK_FILE = Path('/run/vyos-wgfp.lock')
STATIC_STATE_FILE = Path('/run/vyos-wgfp-static.json')
TAILSCALE_STATE_FILE = Path('/run/vyos-tailscale/wgfp.json')

WGFP_MAX_BIND = 8
DPAA_WGFP_MAX_CONTIG_MTU = 3300


@contextmanager
def _serialized(lock_path=LOCK_FILE):
    if lock_path is None:
        yield
        return
    lock_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _write_json_atomic(path, payload):
    if path is None:
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path, default):
    if path is None or not Path(path).is_file():
        return default
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def link_kind(ifname, sys_net=SYS_NET):
    """Return 'wireguard', 'vrf', 'tun', 'other', or 'absent' for ifname."""
    base = Path(sys_net) / ifname
    if not base.exists():
        return 'absent'
    uevent = base / 'uevent'
    try:
        text = uevent.read_text(encoding='utf-8')
    except OSError:
        text = ''
    for line in text.splitlines():
        if line == 'DEVTYPE=wireguard':
            return 'wireguard'
        if line == 'DEVTYPE=vrf':
            return 'vrf'
    if (base / 'tun_flags').exists():
        return 'tun'
    return 'other'


def is_ready_wireguard_link(ifname, sys_net=SYS_NET):
    return bool(ifname) and link_kind(ifname, sys_net=sys_net) == 'wireguard'


def is_admin_up_link(ifname, sys_net=SYS_NET):
    flags_file = Path(sys_net) / ifname / 'flags'
    try:
        raw = flags_file.read_text(encoding='utf-8').strip()
    except OSError:
        return True
    try:
        return (int(raw, 16) & 0x1) != 0
    except ValueError:
        return False


def read_status(param_path=WGFP_PARAM, opener=open):
    try:
        with opener(param_path) as handle:
            cur = handle.read().strip()
    except OSError as error:
        raise ConfigError(f'Cannot read WireGuard offload status: {error.strerror}') from error
    if 'stopping=1' in cur.split():
        raise ConfigError('WireGuard offload teardown is incomplete; the binding is retained')
    if cur != 'off':
        names = cur.partition(' dev=')[2].strip()
        if not cur.startswith('on ') or not names or names == 'off':
            raise ConfigError('Unrecognized WireGuard offload status')
    return cur


def parse_bound_devices(cur):
    if not cur or cur == 'off' or ' dev=' not in cur:
        return []
    names = cur.partition(' dev=')[2].strip()
    if not names or names == 'off':
        return []
    return names.split()


def parse_counters(cur):
    if not cur or cur == 'off':
        return {'enabled': False, 'stopping': 0, 'bound_devices': []}
    fields = {'enabled': True, 'bound_devices': parse_bound_devices(cur)}
    head = cur.partition(' dev=')[0]
    for tok in head.split()[1:]:
        if '=' in tok:
            k, v = tok.split('=', 1)
            try:
                fields[k] = int(v)
            except ValueError:
                fields[k] = v
    return fields


def check_lease(want_any, cur, lease_path=WGFP_LEASE_PARAM, exists=os.path.exists, opener=open):
    if not (want_any or cur != 'off') or not exists(lease_path):
        return
    try:
        with opener(lease_path) as handle:
            lease = handle.read().strip()
    except OSError as error:
        raise ConfigError(f'Cannot read WireGuard offload reservation: {error.strerror}') from error
    if lease == 'unowned':
        return
    if lease.startswith('owned=') and ' dev=' in lease:
        raise ConfigError('WireGuard offload is reserved by another operation')
    raise ConfigError('Unrecognized WireGuard offload reservation status')


def defer_missing_static(static_ifaces, cur, sys_net=SYS_NET, exists=os.path.exists, warn=True):
    """Enforce replacement safeguards for static WireGuard devices only."""
    missing = [name for name in static_ifaces if not exists(f'{sys_net}/{name}')]
    if missing:
        static_set = set(static_ifaces)
        bound_static = [
            name for name in parse_bound_devices(cur)
            if name.startswith('wg')
        ]
        if any(name not in static_set for name in bound_static):
            raise ConfigError(
                'Cannot defer WireGuard offload replacement; '
                f'interfaces unavailable: {", ".join(missing)}'
            )
        if warn:
            print(f'WARNING: WireGuard offload not applied; interfaces unavailable: {", ".join(missing)}')
        return True
    return False


def record_tailscale_desired(ifname, enabled, state_file=TAILSCALE_STATE_FILE):
    if not enabled or not ifname:
        if state_file is not None:
            Path(state_file).unlink(missing_ok=True)
        return
    _write_json_atomic(Path(state_file), {'interface': ifname, 'enabled': True})


def read_tailscale_desired(state_file=TAILSCALE_STATE_FILE):
    data = _read_json(state_file, {})
    if isinstance(data, dict) and data.get('enabled') and data.get('interface'):
        return str(data['interface'])
    return None


def record_static_desired(static_ifaces, state_file=STATIC_STATE_FILE):
    if state_file is None:
        return
    cleaned = sorted({str(i) for i in (static_ifaces or ()) if i})
    _write_json_atomic(Path(state_file), {'interfaces': cleaned})


def read_static_desired(state_file=STATIC_STATE_FILE, sys_net=SYS_NET):
    if state_file is not None and Path(state_file).is_file():
        data = _read_json(state_file, {})
        if isinstance(data, dict) and isinstance(data.get('interfaces'), list):
            return sorted({str(i) for i in data['interfaces'] if i})
    # Fallback before first WireGuard commit in this boot: discover live admin-UP wg* links.
    net_dir = Path(sys_net)
    if not net_dir.is_dir():
        return []
    found = []
    for entry in sorted(net_dir.iterdir(), key=lambda p: p.name):
        if (entry.name.startswith('wg')
                and is_ready_wireguard_link(entry.name, sys_net=sys_net)
                and is_admin_up_link(entry.name, sys_net=sys_net)):
            found.append(entry.name)
    return found


def compute_desired_binding(static_ifaces, tailscale_iface=None, sys_net=SYS_NET,
                            max_bind=WGFP_MAX_BIND):
    """Return (desired_list, warnings) with static interfaces prioritized first."""
    warnings = []
    ordered = list(dict.fromkeys(static_ifaces))
    if len(ordered) > max_bind:
        excluded = ordered[max_bind:]
        warnings.append(
            f'WireGuard offload covers {max_bind} interfaces; '
            f'{", ".join(excluded)} stay on the software path'
        )
        ordered = ordered[:max_bind]

    if tailscale_iface:
        kind = link_kind(tailscale_iface, sys_net=sys_net)
        if kind == 'tun':
            warnings.append(
                f'Tailscale interface {tailscale_iface} is a TUN device; '
                'WGFP requires a kernel WireGuard link'
            )
        elif kind == 'wireguard':
            if tailscale_iface not in ordered:
                if len(ordered) >= max_bind:
                    warnings.append(
                        f'WireGuard offload covers {max_bind} interfaces; '
                        f'{tailscale_iface} stays on the software path'
                    )
                else:
                    ordered.append(tailscale_iface)
        # If absent, skip silently without deferring static WireGuard.
    return ordered, warnings


def reconcile(static_ifaces=None, tailscale_iface=None, update_static=False,
              update_tailscale=False, param_path=WGFP_PARAM,
              lease_path=WGFP_LEASE_PARAM, sys_net=SYS_NET,
              lock_path=LOCK_FILE, static_state_file=STATIC_STATE_FILE,
              tailscale_state_file=TAILSCALE_STATE_FILE,
              exists=os.path.exists, opener=open):
    """Serialize and converge `/sys/module/wireguard/parameters/wgfp_peer`."""
    with _serialized(lock_path):
        if update_static:
            record_static_desired(static_ifaces, static_state_file)
        else:
            static_ifaces = (list(static_ifaces) if static_ifaces is not None
                             else read_static_desired(static_state_file, sys_net=sys_net))

        if update_tailscale:
            record_tailscale_desired(tailscale_iface, bool(tailscale_iface), tailscale_state_file)
        elif tailscale_iface is None:
            tailscale_iface = read_tailscale_desired(tailscale_state_file)

        if not exists(param_path):
            return []

        desired, warnings = compute_desired_binding(
            static_ifaces, tailscale_iface=tailscale_iface, sys_net=sys_net)
        cur = read_status(param_path=param_path, opener=opener)
        check_lease(bool(desired), cur, lease_path=lease_path, exists=exists, opener=opener)
        if defer_missing_static(static_ifaces, cur, sys_net=sys_net, exists=exists):
            return warnings

        want = ' '.join(desired) or 'off'
        have = ' '.join(parse_bound_devices(cur)) or 'off'
        if have == want:
            return warnings

        try:
            with opener(param_path, 'w') as handle:
                handle.write(want)
        except OSError as error:
            if error.errno == errno.ENODEV:
                cur = read_status(param_path=param_path, opener=opener)
                check_lease(bool(desired), cur, lease_path=lease_path, exists=exists, opener=opener)
                # If the optional Tailscale link vanished mid-write, retry once
                # with surviving static interfaces before failing.
                if tailscale_iface and tailscale_iface in desired and not is_ready_wireguard_link(tailscale_iface, sys_net=sys_net):
                    static_only, static_warnings = compute_desired_binding(
                        static_ifaces, tailscale_iface=None, sys_net=sys_net)
                    fallback_want = ' '.join(static_only) or 'off'
                    if (' '.join(parse_bound_devices(cur)) or 'off') != fallback_want:
                        try:
                            with opener(param_path, 'w') as handle:
                                handle.write(fallback_want)
                        except OSError as fb_err:
                            raise ConfigError(
                                f'WireGuard offload fallback for "{fallback_want}" failed: {fb_err.strerror}'
                            ) from fb_err
                        fb_after = read_status(param_path=param_path, opener=opener)
                        fb_got = ' '.join(parse_bound_devices(fb_after)) or 'off'
                        if fb_got != fallback_want:
                            raise ConfigError(
                                f'WireGuard offload fallback readback mismatch: got "{fb_got}", expected "{fallback_want}"'
                            ) from error
                    return warnings + static_warnings
                if cur == 'off' and defer_missing_static(static_ifaces, cur, sys_net=sys_net, exists=exists):
                    return warnings
            raise ConfigError(f'WireGuard offload for "{want}" failed: {error.strerror}') from error

        after = read_status(param_path=param_path, opener=opener)
        got = ' '.join(parse_bound_devices(after)) or 'off'
        if got != want:
            raise ConfigError(f'WireGuard offload readback mismatch: got "{got}", expected "{want}"')
        return warnings


def unbind_and_confirm(ifname, param_path=WGFP_PARAM, lease_path=WGFP_LEASE_PARAM,
                       sys_net=SYS_NET, lock_path=LOCK_FILE,
                       static_state_file=STATIC_STATE_FILE,
                       tailscale_state_file=TAILSCALE_STATE_FILE,
                       exists=os.path.exists, opener=open):
    """Unbind optional link `ifname` from `wgfp_peer` and confirm removal before link teardown."""
    with _serialized(lock_path):
        if read_tailscale_desired(tailscale_state_file) == ifname:
            record_tailscale_desired(None, False, tailscale_state_file)
        if not exists(param_path):
            return
        try:
            with opener(param_path) as handle:
                raw_cur = handle.read().strip()
        except OSError as error:
            raise ConfigError(f'Cannot read WireGuard offload status: {error.strerror}') from error
        if raw_cur == 'off' or (raw_cur.startswith('on ') and ' dev=' in raw_cur and ifname not in parse_bound_devices(raw_cur)):
            return
        cur = read_status(param_path=param_path, opener=opener)
        bound = parse_bound_devices(cur)
        if ifname not in bound:
            return
        survivors = [name for name in bound if name != ifname and exists(f'{sys_net}/{name}')]
        check_lease(bool(survivors), cur, lease_path=lease_path, exists=exists, opener=opener)
        want = ' '.join(survivors) or 'off'
        try:
            with opener(param_path, 'w') as handle:
                handle.write(want)
        except OSError as error:
            raise ConfigError(f'Failed to unbind {ifname} from WireGuard offload: {error.strerror}') from error
        after = read_status(param_path=param_path, opener=opener)
        if ifname in parse_bound_devices(after):
            raise ConfigError(f'WireGuard offload still lists {ifname} after unbind')


def detect_live_vrf(sys_net=SYS_NET):
    net_dir = Path(sys_net)
    if not net_dir.is_dir():
        return []
    return [
        entry.name for entry in sorted(net_dir.iterdir(), key=lambda p: p.name)
        if link_kind(entry.name, sys_net=sys_net) == 'vrf'
    ]


def detect_live_xfrm():
    try:
        res = subprocess.run(['/sbin/ip', 'xfrm', 'policy', 'list'],
                             check=False, capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=5)
    except OSError:
        return None
    if res.returncode != 0:
        return None
    return bool(res.stdout.strip())


def evaluate_holdoffs(settings, ethernet_conf=None, vrfs=(), xfrm_active=None,
                      static_count=0, sys_net=SYS_NET):
    """Return human-readable WGFP hold-off reasons for verify() warnings and op-mode."""
    if not settings or settings.get('disable'):
        return ['Tailscale is disabled']
    reasons = []
    if settings.get('backend') != 'kernel':
        reasons.append('backend is userspace (WGFP requires backend kernel)')
    if not settings.get('wgfp'):
        reasons.append('dataplane wgfp is not enabled')

    live_vrfs = sorted(set(vrfs or ()) | set(detect_live_vrf(sys_net=sys_net)))
    if live_vrfs:
        reasons.append(f"VRF present in init_net ({', '.join(live_vrfs)}): WGFP holds off both directions")

    if xfrm_active is None:
        xfrm_active = detect_live_xfrm()
    if xfrm_active:
        reasons.append('XFRM/IPsec policy present: inbound XFRM punts WGFP RX to software')

    if ethernet_conf is not None:
        has_v4 = False
        has_v6 = False
        jumbo_ports = []
        for port, pconf in sorted((ethernet_conf or {}).items()):
            if not isinstance(pconf, dict) or 'disable' in pconf:
                continue
            try:
                mtu = int(pconf.get('mtu', 1500))
            except (TypeError, ValueError):
                mtu = 1500
            if mtu > DPAA_WGFP_MAX_CONTIG_MTU:
                jumbo_ports.append(f'{port} (mtu {mtu})')
                continue
            off = pconf.get('offload') or {}
            if isinstance(off, dict):
                if 'ipv4' in off:
                    has_v4 = True
                if 'ipv6' in off:
                    has_v6 = True
        if jumbo_ports:
            reasons.append(
                f"interface MTU exceeds {DPAA_WGFP_MAX_CONTIG_MTU} on {', '.join(jumbo_ports)} "
                '(jumbo ports decline WGFP admission and forward in software)'
            )
        if not has_v4 and not has_v6:
            reasons.append('no eligible ethernet interface (MTU <= 3300) has offload ipv4 or offload ipv6 configured')
        elif not has_v4:
            reasons.append('no eligible ethernet interface has offload ipv4 configured (IPv4 flows stay in software)')
        elif not has_v6:
            reasons.append('no eligible ethernet interface has offload ipv6 configured (IPv6 flows stay in software)')

    if static_count >= WGFP_MAX_BIND:
        reasons.append(
            f'WGFP_MAX_BIND ({WGFP_MAX_BIND}) is full with static WireGuard interfaces; '
            f"{settings.get('interface', 'tailscale0')} stays in software"
        )
    return reasons


def read_dpaa_sw_stats(stats_path=DPAA_STATS_SW):
    try:
        text = Path(stats_path).read_text(encoding='utf-8')
    except OSError:
        return None
    out = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) == 2:
            key = parts[0].rstrip(':')
            try:
                out[key] = int(parts[1])
            except ValueError:
                out[key] = parts[1]
    return out or None


def outer_path_reason(endpoint, ethernet_conf, mark, run=subprocess.run):
    """Why the route to a peer's underlay endpoint cannot carry WGFP, or None.

    Only a path that ends on a configured ethernet port, directly or through its
    VLANs, is judged; anything else is not claimed either way.
    """
    try:
        host = ipaddress.ip_address(str(endpoint).rpartition(':')[0].strip('[]').partition('%')[0])
        res = run(['/sbin/ip', '-j', 'route', 'get', str(host), 'mark', str(mark)],
                  check=False, capture_output=True, text=True,
                  stdin=subprocess.DEVNULL, timeout=5)
        device = json.loads(res.stdout)[0]['dev'] if res.returncode == 0 else ''
    except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError):
        return None
    port = (ethernet_conf or {}).get(device.partition('.')[0])
    family = f'ipv{host.version}'
    if not isinstance(port, dict) or family in (port.get('offload') or {}):
        return None
    return f"outer path uses {device}, which has no 'offload {family}'"


def punting_only(before, after):
    """True when sampled fast-path frames all went back to the software path."""
    def delta(key):
        return (after or {}).get(key, 0) - (before or {}).get(key, 0)
    return delta('punted') > 0 and delta('sealed') <= 0 and delta('p6_fwd') <= 0


def inspect_offload(settings, status_summary=None, ethernet_conf=None, vrfs=(),
                    xfrm_active=None, param_path=WGFP_PARAM,
                    lease_path=WGFP_LEASE_PARAM, sys_net=SYS_NET,
                    stats_path=DPAA_STATS_SW, path_reasons=None, sample=None):
    """Build operator-facing offload evidence for `show vpn tailscale offload`.

    `path_reasons` maps a peer's first tailnet address to its outer_path_reason();
    `sample` waits between two counter reads.
    """
    ifname = settings['interface']
    kind = link_kind(ifname, sys_net=sys_net)
    supported = os.path.exists(param_path)
    raw_param = None
    counters = None
    bound = False
    lease_state = 'unavailable'

    if supported:
        try:
            with open(param_path, encoding='utf-8') as handle:
                raw_param = handle.read().strip()
            counters = parse_counters(raw_param)
            bound = ifname in counters.get('bound_devices', [])
        except OSError as error:
            raw_param = f'error: {error.strerror}'
    if os.path.exists(lease_path):
        try:
            with open(lease_path, encoding='utf-8') as handle:
                raw_lease = handle.read().strip()
            if raw_lease == 'unowned':
                lease_state = 'unowned'
            elif raw_lease.startswith('owned='):
                # Redact lease owner token; report only bound target.
                dev_part = raw_lease.partition(' dev=')[2].strip() or 'unknown'
                lease_state = f'reserved (dev={dev_part})'
            else:
                lease_state = 'unknown'
        except OSError:
            lease_state = 'unreadable'

    bound_static = [d for d in (counters or {}).get('bound_devices', []) if d != ifname]
    holdoffs = evaluate_holdoffs(
        settings, ethernet_conf=ethernet_conf, vrfs=vrfs,
        xfrm_active=xfrm_active, static_count=len(bound_static), sys_net=sys_net,
    )
    if not supported:
        holdoffs.insert(0, 'kernel does not expose wgfp_peer (non-DPAA platform)')
    elif raw_param and raw_param.startswith('error:'):
        holdoffs.append(f'wgfp_peer status unreadable ({raw_param})')
    elif (counters or {}).get('stopping'):
        holdoffs.append('WireGuard offload teardown is incomplete (stopping=1)')
    if lease_state.startswith('reserved'):
        holdoffs.append(f'wgfp_peer_lease is {lease_state}')

    blocking = [
        h for h in holdoffs
        if not h.endswith('(IPv4 flows stay in software)')
        and not h.endswith('(IPv6 flows stay in software)')
        and '(jumbo ports decline WGFP admission and forward in software)' not in h
    ]

    peers_out = []
    any_direct_online = False
    any_eligible = False
    for peer in (status_summary or {}).get('peers') or ():
        conn = peer.get('connection', 'idle')
        is_direct = conn == 'direct' and bool(peer.get('online'))
        if is_direct:
            any_direct_online = True
        addresses = list(peer.get('addresses') or ())
        path_reason = (path_reasons or {}).get(addresses[0]) if is_direct and addresses else None
        if path_reason:
            holdoffs.append(f"peer {peer.get('hostname', '')}: {path_reason}")
        eligible = (
            settings['backend'] == 'kernel'
            and settings.get('wgfp', False)
            and kind == 'wireguard'
            and bound
            and not blocking
            and is_direct
            and not path_reason
        )
        any_eligible = any_eligible or eligible
        peers_out.append({
            'hostname': peer.get('hostname', ''),
            'addresses': addresses,
            'online': bool(peer.get('online')),
            'path': conn,
            'wgfp_eligible': eligible,
            'hit_attribution': 'unknown (wgfp counters are device-aggregate only)',
        })

    if not settings.get('wgfp') or settings['backend'] != 'kernel' or not supported:
        active_state = 'disabled'
    elif not bound:
        active_state = 'unbound'
    elif blocking:
        active_state = 'hold-off'
    elif any_eligible:
        active_state = 'eligible-direct'
        if sample is not None:
            sample()
            try:
                latest = parse_counters(Path(param_path).read_text(encoding='utf-8').strip())
            except OSError:
                latest = counters
            if punting_only(counters, latest):
                active_state = 'software (punting)'
                holdoffs.append('fast-path packets are returned to software; check the outer path of each peer')
            counters = latest
        active, templates = (counters.get(key) for key in ('peers', 'tmpl'))
        if active and templates is not None and templates < active:
            holdoffs.append(f'{active - templates} of {active} active WireGuard peers have no usable '
                            'transmit path; packets to them are sent in software')
    elif any_direct_online:
        active_state = 'software (outer path)'
    else:
        active_state = 'bound-no-direct-peers'

    return {
        'backend': settings['backend'],
        'interface': ifname,
        'link_kind': kind,
        'requested': bool(settings.get('wgfp')),
        'supported': supported,
        'bound': bound,
        'active_state': active_state,
        'lease': lease_state,
        'outer_conntrack_bypass': 'deferred (shared UDP port remains tracked for STUN/DISCO)',
        'holdoffs': holdoffs,
        'peers': peers_out,
        'aggregate_counters': counters,
        'dpaa_sw_counters': read_dpaa_sw_stats(stats_path=stats_path),
        'counter_attribution': 'aggregate across all bound WireGuard interfaces; isolate traffic to attribute deltas',
    }
