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

"""Lifecycle helpers for the tailscaled client (vpn tailscale)."""

import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from vyos import ConfigError

try:
    from vyos import wgfp
except ImportError:
    _wgfp_spec = importlib.util.spec_from_file_location(
        'vyos.wgfp', Path(__file__).with_name('wgfp.py'))
    wgfp = importlib.util.module_from_spec(_wgfp_spec)
    sys.modules['vyos.wgfp'] = wgfp
    _wgfp_spec.loader.exec_module(wgfp)
wgfp.ConfigError = ConfigError

UNIT = 'tailscaled.service'
TAILSCALE = '/usr/bin/tailscale'
TAILSCALED = '/usr/sbin/tailscaled'
SYSTEMCTL = '/usr/bin/systemctl'
IP_CMD = '/sbin/ip'
NFT_CMD = '/usr/sbin/nft'
SOCKET = '/run/tailscale/tailscaled.sock'
KEY_DIR = Path('/run/tailscale')
RUN_DIR = Path('/run/vyos-tailscale')
ENV_FILE = RUN_DIR / 'tailscaled.env'
KERNEL_LINK_FILE = RUN_DIR / 'kernel-link'
STATE_DIR = Path('/config/tailscale')
STATE_OWNER = (0, 0)
SYS_NET = '/sys/class/net'
KERNEL_LINK_ALIAS = 'vyos-tailscale'
KERNEL_LINK_MTU = '1280'
ACL_TABLE = 'ts_acl'
BYPASS_MARK = '0x80000'  # tailscaled's own underlay traffic
DEFAULT_CONTROL_URL = 'https://controlplane.tailscale.com'
DEFAULTS = {'backend': 'userspace', 'interface': 'tailscale0', 'port': '41641'}
BACKENDS = ('userspace', 'kernel')
READY_STATES = ('NeedsLogin', 'NeedsMachineAuth', 'Stopped', 'Starting', 'Running')
LOGIN_TIMEOUT = '600s'

INTERFACE_RE = re.compile(r'^tailscale[0-9]{1,3}$')
HOSTNAME_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$')
TAG_RE = re.compile(r'^tag:[A-Za-z][A-Za-z0-9-]{0,63}$')


def _run(argv, check=True, timeout=60, input_text=None):
    return subprocess.run(
        argv, check=check, timeout=timeout, text=True,
        input=input_text,
        stdin=(None if input_text is not None else subprocess.DEVNULL),
        capture_output=True,
    )


def _call(run, argv, check=True, timeout=60, input_text=None):
    if input_text is not None:
        try:
            return run(argv, check=check, timeout=timeout, input_text=input_text)
        except TypeError:
            return _run(argv, check=check, timeout=timeout, input_text=input_text)
    return run(argv, check=check, timeout=timeout)


def effective(conf):
    """Normalize the CLI dict; None means vpn tailscale is not configured."""
    if not conf:
        return None
    values = {**DEFAULTS, **conf}
    tags = values.get('tag', [])
    if isinstance(tags, str):
        tags = [tags]
    dataplane = values.get('dataplane') or {}
    wgfp_node = dataplane.get('wgfp') if isinstance(dataplane, dict) else {}
    return {
        'disable': 'disable' in conf,
        'backend': values['backend'],
        'wgfp': isinstance(wgfp_node, dict) and 'enable' in wgfp_node,
        'interface': values['interface'],
        'port': int(values['port']),
        'hostname': values.get('hostname', ''),
        'login_server': values.get('login_server', ''),
        'tags': sorted(set(tags)),
        'shields_up': 'shields_up' in values.get('firewall', {}),
    }


def validate(settings, wireguard_ports=(), interfaces=(), headscale_stun_port=None):
    if settings is None or settings['disable']:
        return
    if settings['backend'] not in BACKENDS:
        raise ConfigError(f"Tailscale backend '{settings['backend']}' is not supported")
    if settings.get('wgfp') and settings['backend'] != 'kernel':
        raise ConfigError("Tailscale WGFP dataplane requires 'backend kernel'")
    if not INTERFACE_RE.match(settings['interface']):
        raise ConfigError('Tailscale interface must be named tailscaleN')
    if settings['interface'] in interfaces:
        raise ConfigError(f"Interface {settings['interface']} is already configured")
    if not 1 <= settings['port'] <= 65535:
        raise ConfigError('Tailscale port must be between 1 and 65535')
    if settings['port'] in {int(port) for port in wireguard_ports}:
        raise ConfigError(f"UDP port {settings['port']} is already used by a WireGuard interface")
    if headscale_stun_port is not None and settings['port'] == int(headscale_stun_port):
        raise ConfigError(f"UDP port {settings['port']} is already used by Headscale STUN")
    if settings['hostname'] and not HOSTNAME_RE.match(settings['hostname']):
        raise ConfigError('Tailscale hostname must be a single DNS label')
    if settings['login_server']:
        url = urlsplit(settings['login_server'])
        if (url.scheme != 'https' or not url.hostname or url.username or url.password
                or url.query or url.fragment):
            raise ConfigError('Tailscale login-server must be an https:// URL without credentials')
    for tag in settings['tags']:
        if not TAG_RE.match(tag):
            raise ConfigError(f"Invalid Tailscale tag '{tag}', expected tag:<name>")


def tun_arg(settings):
    if settings['backend'] == 'kernel':
        return f"wgkernel:{settings['interface']}"
    return settings['interface']


def daemon_env(settings):
    return f"PORT={settings['port']}\nTUN={tun_arg(settings)}\n"


def render_fence_ruleset(ifname):
    return (
        f'table inet {ACL_TABLE}\n'
        f'delete table inet {ACL_TABLE}\n'
        f'table inet {ACL_TABLE} {{\n'
        '\tchain gen_fence_vyos {\n\t}\n'
        '\tchain input {\n'
        '\t\ttype filter hook input priority filter - 5; policy accept;\n'
        f'\t\tiifname "{ifname}" drop\n'
        '\t}\n'
        '\tchain forward {\n'
        '\t\ttype filter hook forward priority filter - 5; policy accept;\n'
        f'\t\tiifname "{ifname}" drop\n'
        f'\t\toifname "{ifname}" drop\n'
        '\t}\n'
        '\tchain output {\n'
        '\t\ttype filter hook output priority filter - 5; policy accept;\n'
        f'\t\toifname "{ifname}" drop\n'
        '\t}\n'
        '}\n'
    )


def _install_acl_fence(ifname, run=_run):
    if not INTERFACE_RE.match(ifname):
        raise ConfigError(f'Refusing to fence invalid interface {ifname}')
    _call(run, [NFT_CMD, '-f', '-'], input_text=render_fence_ruleset(ifname))
    listed = _call(run, [NFT_CMD, 'list', 'table', 'inet', ACL_TABLE]).stdout
    if (f'iifname "{ifname}"' not in listed or f'oifname "{ifname}"' not in listed):
        raise ConfigError(f'Failed to verify inet {ACL_TABLE} fail-closed fence for {ifname}')


def _delete_acl_table(run=_run):
    _call(run, [NFT_CMD, 'delete', 'table', 'inet', ACL_TABLE], check=False)


def _read_link_alias(ifname, sys_net=SYS_NET):
    alias_path = Path(sys_net) / ifname / 'ifalias'
    try:
        return alias_path.read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _teardown_kernel_link(ifname, run=_run, sys_net=SYS_NET, wgfp_kwargs=None):
    """Unbind WGFP, fence, wipe kernel WireGuard state, delete link, and drop ts_acl."""
    if not ifname:
        return
    wgfp.unbind_and_confirm(ifname, sys_net=sys_net, **(wgfp_kwargs or {}))
    kind = wgfp.link_kind(ifname, sys_net=sys_net)
    if kind == 'wireguard':
        alias = _read_link_alias(ifname, sys_net=sys_net)
        if alias and alias != KERNEL_LINK_ALIAS:
            raise ConfigError(
                f'Refusing to delete foreign WireGuard interface {ifname} (alias {alias!r})')
        _install_acl_fence(ifname, run=run)
        _call(run, [TAILSCALED, '--cleanup', f'--tun=wgkernel:{ifname}'], check=False)
        _call(run, [IP_CMD, 'link', 'delete', 'dev', ifname], check=False)
    _delete_acl_table(run=run)


def ensure_kernel_link(ifname, run=_run, sys_net=SYS_NET,
                       link_marker=KERNEL_LINK_FILE, wgfp_kwargs=None):
    """Create and fail-closed fence a VyOS-owned kernel WireGuard link before tailscaled starts."""
    if link_marker is not None and link_marker.is_file():
        old_if = link_marker.read_text(encoding='utf-8').strip()
        if old_if and old_if != ifname:
            if _active(run):
                _call(run, [SYSTEMCTL, 'stop', UNIT])
            _teardown_kernel_link(old_if, run=run, sys_net=sys_net, wgfp_kwargs=wgfp_kwargs)
            link_marker.unlink(missing_ok=True)

    kind = wgfp.link_kind(ifname, sys_net=sys_net)
    if kind not in ('absent', 'wireguard'):
        # Switching userspace TUN -> kernel WireGuard: stop tailscaled so its
        # TUN closes before creating the kernel WireGuard device of the same name.
        if _active(run):
            _call(run, [SYSTEMCTL, 'stop', UNIT])
        _call(run, [IP_CMD, 'link', 'delete', 'dev', ifname], check=False)
        kind = wgfp.link_kind(ifname, sys_net=sys_net)
        if kind not in ('absent', 'wireguard'):
            raise ConfigError(f'Interface {ifname} still exists as {kind}; cannot create kernel WireGuard link')

    if kind == 'wireguard':
        alias = _read_link_alias(ifname, sys_net=sys_net)
        if alias != KERNEL_LINK_ALIAS:
            raise ConfigError(
                f'Existing WireGuard link {ifname} is not owned by VyOS (alias {alias!r})')

    # Fence traffic in inet ts_acl BEFORE creating or activating the link.
    _install_acl_fence(ifname, run=run)

    if kind == 'absent':
        _call(run, [IP_CMD, 'link', 'add', 'dev', ifname, 'type', 'wireguard'])
        _call(run, [IP_CMD, 'link', 'set', 'dev', ifname, 'mtu', KERNEL_LINK_MTU,
                    'alias', KERNEL_LINK_ALIAS])

    if link_marker is not None:
        _write_atomic(link_marker, ifname + '\n', 0o600)


def control_url(settings):
    return settings['login_server'] or DEFAULT_CONTROL_URL


def set_args(settings):
    """Preferences VyOS owns that `tailscale set` can change in place."""
    return [
        f"--hostname={settings['hostname']}",
        f"--shields-up={str(settings['shields_up']).lower()}",
        '--accept-dns=false',
        '--accept-routes=false',
        '--auto-update=false',
        '--ssh=false',
        '--webclient=false',
    ]


def login_args(settings, key_file=None):
    # `tailscale login` resets every preference it is not given, so pass the
    # full managed set and re-apply set_args() after it returns.
    args = [
        TAILSCALE, f'--socket={SOCKET}', 'login',
        f'--login-server={control_url(settings)}',
        f"--advertise-tags={','.join(settings['tags'])}",
        f"--hostname={settings['hostname']}",
        f"--shields-up={str(settings['shields_up']).lower()}",
        '--accept-dns=false',
        '--accept-routes=false',
        '--ssh=false',
        f'--timeout={LOGIN_TIMEOUT}',
    ]
    if key_file is not None:
        args.append(f'--auth-key=file:{key_file}')
    return args


def _write_atomic(path, text, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def ensure_state_dir(path=STATE_DIR):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise ConfigError(f'{path} must be a directory') from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            raise ConfigError(f'{path} must be a directory')
        if (info.st_uid, info.st_gid) != STATE_OWNER:
            os.fchown(fd, *STATE_OWNER)
        if info.st_mode & 0o7777 != 0o700:
            os.fchmod(fd, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    finally:
        os.close(fd)


def status(run=_run):
    result = _call(run, [TAILSCALE, f'--socket={SOCKET}', 'status', '--json'], check=False, timeout=15)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def prefs(run=_run):
    result = _call(run, [TAILSCALE, f'--socket={SOCKET}', 'debug', 'prefs'], check=False, timeout=15)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def wait_ready(run=_run, timeout=30.0, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + timeout
    while True:
        current = status(run)
        if current and current.get('BackendState') in READY_STATES:
            return current
        if clock() >= deadline:
            return None
        sleep(0.5)


def _active(run):
    return _call(run, [SYSTEMCTL, 'is-active', '--quiet', UNIT], check=False).returncode == 0


def _masked(run):
    result = _call(run, [SYSTEMCTL, 'is-enabled', UNIT], check=False)
    return result.stdout.strip().startswith('masked')


def _previous_kernel_link(env_file, link_marker):
    if link_marker is not None and link_marker.is_file():
        name = link_marker.read_text(encoding='utf-8').strip()
        if name:
            return name
    if env_file is not None and env_file.is_file():
        for line in env_file.read_text(encoding='utf-8').splitlines():
            if line.startswith('TUN=wgkernel:'):
                return line.split('TUN=wgkernel:', 1)[1].strip()
    return None


def stop(run=_run, env_file=ENV_FILE, link_marker=KERNEL_LINK_FILE,
         sys_net=SYS_NET, wgfp_kwargs=None):
    """Return to the shipped inert state; persistent identity is kept."""
    eff_wgfp_kwargs = {
        'lock_path': env_file.parent / 'wgfp.lock' if env_file != ENV_FILE else wgfp.LOCK_FILE,
        'tailscale_state_file': env_file.parent / 'wgfp.json',
    }
    if wgfp_kwargs:
        eff_wgfp_kwargs.update(wgfp_kwargs)
    prev_klink = _previous_kernel_link(env_file, link_marker)
    unbind_err = None
    if prev_klink:
        try:
            wgfp.unbind_and_confirm(prev_klink, sys_net=sys_net, **eff_wgfp_kwargs)
        except ConfigError as error:
            unbind_err = error
    if _active(run):
        _call(run, [SYSTEMCTL, 'stop', UNIT])
    if prev_klink:
        if unbind_err is None:
            _teardown_kernel_link(prev_klink, run=run, sys_net=sys_net, wgfp_kwargs=eff_wgfp_kwargs)
            if link_marker is not None:
                link_marker.unlink(missing_ok=True)
        else:
            # Keep the bound link registered so kernel unregister cannot block,
            # while fencing it fail-closed and wiping keys/peers via --cleanup.
            _install_acl_fence(prev_klink, run=run)
            _call(run, [TAILSCALED, '--cleanup', f'--tun=wgkernel:{prev_klink}'], check=False)
    env_file.unlink(missing_ok=True)
    if not _masked(run):
        _call(run, [SYSTEMCTL, 'mask', UNIT])
    if unbind_err is not None:
        raise unbind_err


def drift(settings, current_prefs, current_status):
    """Login-time preferences that need a deliberate re-authentication."""
    if not current_prefs or not current_status or current_status.get('BackendState') != 'Running':
        return []
    changes = []
    if (current_prefs.get('ControlURL') or DEFAULT_CONTROL_URL) != control_url(settings):
        changes.append('login-server')
    if sorted(current_prefs.get('AdvertiseTags') or []) != settings['tags']:
        changes.append('tag')
    return changes


def apply(settings, run=_run, env_file=ENV_FILE, state_dir=STATE_DIR, wait=wait_ready,
          link_marker=None, sys_net=SYS_NET, ethernet_conf=None, vrfs=(),
          xfrm_active=None, wgfp_kwargs=None):
    """Converge tailscaled on settings and return warnings for the operator."""
    if link_marker is None:
        link_marker = env_file.parent / 'kernel-link'
    default_wgfp_kwargs = {
        'lock_path': env_file.parent / 'wgfp.lock' if env_file != ENV_FILE else wgfp.LOCK_FILE,
        'tailscale_state_file': env_file.parent / 'wgfp.json',
    }
    if wgfp_kwargs:
        default_wgfp_kwargs.update(wgfp_kwargs)

    if settings is None or settings['disable']:
        stop(run, env_file, link_marker=link_marker, sys_net=sys_net,
             wgfp_kwargs=default_wgfp_kwargs)
        return []

    ensure_state_dir(state_dir)
    prev_klink = _previous_kernel_link(env_file, link_marker)

    if prev_klink and (settings['backend'] != 'kernel' or prev_klink != settings['interface']):
        # Transitioning kernel -> userspace or renaming kernel interface:
        # unbind WGFP, stop daemon, wipe & remove the old VyOS-owned wireguard link.
        wgfp.unbind_and_confirm(prev_klink, sys_net=sys_net, **default_wgfp_kwargs)
        if _active(run):
            _call(run, [SYSTEMCTL, 'stop', UNIT])
        _teardown_kernel_link(prev_klink, run=run, sys_net=sys_net,
                              wgfp_kwargs=default_wgfp_kwargs)
        link_marker.unlink(missing_ok=True)
    elif settings['backend'] == 'kernel' and not settings.get('wgfp'):
        wgfp.unbind_and_confirm(settings['interface'], sys_net=sys_net, **default_wgfp_kwargs)

    if settings['backend'] == 'kernel':
        ensure_kernel_link(settings['interface'], run=run, sys_net=sys_net,
                           link_marker=link_marker, wgfp_kwargs=default_wgfp_kwargs)

    env = daemon_env(settings)
    try:
        previous = env_file.read_text(encoding='utf-8')
    except FileNotFoundError:
        previous = None
    _write_atomic(env_file, env, 0o644)
    warnings = []
    try:
        if _masked(run):
            _call(run, [SYSTEMCTL, 'unmask', UNIT])
        if previous != env or not _active(run):
            _call(run, [SYSTEMCTL, 'restart', UNIT])
        current = wait(run)
        if current is None:
            raise ConfigError('tailscaled did not become ready')
        _call(run, [TAILSCALE, f'--socket={SOCKET}', 'set', *set_args(settings)])
        want_ts_wgfp = settings['interface'] if (settings['backend'] == 'kernel' and settings.get('wgfp')) else None
        warnings.extend(wgfp.reconcile(
            tailscale_iface=want_ts_wgfp,
            update_tailscale=True,
            sys_net=sys_net,
            **default_wgfp_kwargs,
        ))
    except (ConfigError, OSError, subprocess.SubprocessError) as error:
        detail = (getattr(error, 'stderr', None) or str(error)).strip()
        stop(run, env_file, link_marker=link_marker, sys_net=sys_net,
             wgfp_kwargs=default_wgfp_kwargs)
        raise ConfigError(f'Tailscale apply failed, service stopped: {detail}') from error

    if settings.get('wgfp'):
        for holdoff in wgfp.evaluate_holdoffs(
            settings, ethernet_conf=ethernet_conf, vrfs=vrfs,
            xfrm_active=xfrm_active, sys_net=sys_net,
        ):
            warnings.append(f'Tailscale WGFP hold-off: {holdoff}')
    if current.get('BackendState') in ('NeedsLogin', 'NeedsMachineAuth'):
        warnings.append("Tailscale needs login: run 'connect tailscale'")
    changed = drift(settings, prefs(run), current)
    if changed:
        warnings.append(f"Changed {', '.join(changed)} takes effect after "
                        "'disconnect tailscale' and 'connect tailscale'")
    return warnings


def write_key_file(key, directory=KEY_DIR):
    key = key.strip()
    if not key or any(char.isspace() for char in key):
        raise ValueError('Auth key must be a single non-empty token')
    path = directory / f'.vyos-login-{secrets.token_hex(8)}'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, key.encode())
    finally:
        os.close(fd)
    return path


def login(settings, key=None, run=_run, key_dir=KEY_DIR, interactive=subprocess.run):
    """Log in with the committed settings; an auth key only ever lives in a 0600 file."""
    key_file = write_key_file(key, key_dir) if key is not None else None
    try:
        result = interactive(login_args(settings, key_file), check=False, stdin=subprocess.DEVNULL)
    finally:
        if key_file is not None:
            key_file.unlink(missing_ok=True)
    _call(run, [TAILSCALE, f'--socket={SOCKET}', 'set', *set_args(settings)])
    return result.returncode


def _ips(values):
    return [str(value) for value in values or []]


def outer_path_reasons(current, ethernet_conf, reason=None):
    """Per direct peer, keyed by its first tailnet address: why its path stays in software."""
    reason = reason or wgfp.outer_path_reason
    out = {}
    for peer in ((current or {}).get('Peer') or {}).values():
        addresses = _ips(peer.get('TailscaleIPs'))
        if addresses and peer.get('Online') and peer.get('CurAddr'):
            why = reason(peer['CurAddr'], ethernet_conf, BYPASS_MARK)
            if why:
                out[addresses[0]] = why
    return out


def summarize(current):
    """Version-tested, allow-listed view of `tailscale status --json`.

    Keys, auth URLs, account names and endpoints are never copied.
    """
    if not current:
        return {'state': 'unavailable'}
    self_node = current.get('Self') or {}
    tailnet = current.get('CurrentTailnet') or {}
    peers = []
    for peer in (current.get('Peer') or {}).values():
        peers.append({
            'hostname': peer.get('HostName', ''),
            'dns_name': peer.get('DNSName', ''),
            'os': peer.get('OS', ''),
            'addresses': _ips(peer.get('TailscaleIPs')),
            'online': bool(peer.get('Online')),
            'active': bool(peer.get('Active')),
            'connection': ('direct' if peer.get('CurAddr') else
                           f"relay {peer['Relay']}" if peer.get('Relay') else 'idle'),
            'rx_bytes': int(peer.get('RxBytes') or 0),
            'tx_bytes': int(peer.get('TxBytes') or 0),
        })
    peers.sort(key=lambda peer: peer['hostname'])
    return {
        'state': current.get('BackendState', 'unknown'),
        'version': current.get('Version', ''),
        'tun': bool(current.get('TUN')),
        'hostname': self_node.get('HostName', ''),
        'dns_name': self_node.get('DNSName', ''),
        'addresses': _ips(current.get('TailscaleIPs')),
        'tailnet': tailnet.get('Name', ''),
        'health': [str(item) for item in current.get('Health') or []],
        'peers': peers,
    }
