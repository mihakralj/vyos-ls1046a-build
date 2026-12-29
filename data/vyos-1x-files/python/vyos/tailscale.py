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

"""Lifecycle helpers for the stock tailscaled client (vpn tailscale)."""

import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from vyos import ConfigError

UNIT = 'tailscaled.service'
TAILSCALE = '/usr/bin/tailscale'
SYSTEMCTL = '/usr/bin/systemctl'
SOCKET = '/run/tailscale/tailscaled.sock'
KEY_DIR = Path('/run/tailscale')
RUN_DIR = Path('/run/vyos-tailscale')
ENV_FILE = RUN_DIR / 'tailscaled.env'
STATE_DIR = Path('/config/tailscale')
STATE_OWNER = (0, 0)
DEFAULT_CONTROL_URL = 'https://controlplane.tailscale.com'
DEFAULTS = {'backend': 'userspace', 'interface': 'tailscale0', 'port': '41641'}
BACKENDS = ('userspace',)
READY_STATES = ('NeedsLogin', 'NeedsMachineAuth', 'Stopped', 'Starting', 'Running')
LOGIN_TIMEOUT = '600s'

INTERFACE_RE = re.compile(r'^tailscale[0-9]{1,3}$')
HOSTNAME_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$')
TAG_RE = re.compile(r'^tag:[A-Za-z][A-Za-z0-9-]{0,63}$')


def _run(argv, check=True, timeout=60):
    return subprocess.run(argv, check=check, timeout=timeout, text=True,
                          stdin=subprocess.DEVNULL, capture_output=True)


def effective(conf):
    """Normalize the CLI dict; None means vpn tailscale is not configured."""
    if not conf:
        return None
    values = {**DEFAULTS, **conf}
    tags = values.get('tag', [])
    if isinstance(tags, str):
        tags = [tags]
    return {
        'disable': 'disable' in conf,
        'backend': values['backend'],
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


def daemon_env(settings):
    return f"PORT={settings['port']}\nTUN={settings['interface']}\n"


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
    result = run([TAILSCALE, f'--socket={SOCKET}', 'status', '--json'], check=False, timeout=15)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except ValueError:
        return None


def prefs(run=_run):
    result = run([TAILSCALE, f'--socket={SOCKET}', 'debug', 'prefs'], check=False, timeout=15)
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
    return run([SYSTEMCTL, 'is-active', '--quiet', UNIT], check=False).returncode == 0


def _masked(run):
    result = run([SYSTEMCTL, 'is-enabled', UNIT], check=False)
    return result.stdout.strip().startswith('masked')


def stop(run=_run, env_file=ENV_FILE):
    """Return to the shipped inert state; persistent identity is kept."""
    if _active(run):
        run([SYSTEMCTL, 'stop', UNIT])
    env_file.unlink(missing_ok=True)
    if not _masked(run):
        run([SYSTEMCTL, 'mask', UNIT])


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


def apply(settings, run=_run, env_file=ENV_FILE, state_dir=STATE_DIR, wait=wait_ready):
    """Converge tailscaled on settings and return warnings for the operator."""
    if settings is None or settings['disable']:
        stop(run, env_file)
        return []
    ensure_state_dir(state_dir)
    env = daemon_env(settings)
    try:
        previous = env_file.read_text(encoding='utf-8')
    except FileNotFoundError:
        previous = None
    _write_atomic(env_file, env, 0o644)
    try:
        if _masked(run):
            run([SYSTEMCTL, 'unmask', UNIT])
        if previous != env or not _active(run):
            run([SYSTEMCTL, 'restart', UNIT])
        current = wait(run)
        if current is None:
            raise ConfigError('tailscaled did not become ready')
        run([TAILSCALE, f'--socket={SOCKET}', 'set', *set_args(settings)])
    except (ConfigError, OSError, subprocess.SubprocessError) as error:
        detail = (getattr(error, 'stderr', None) or str(error)).strip()
        stop(run, env_file)
        raise ConfigError(f'Tailscale apply failed, service stopped: {detail}') from error
    warnings = []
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
    run([TAILSCALE, f'--socket={SOCKET}', 'set', *set_args(settings)])
    return result.returncode


def _ips(values):
    return [str(value) for value in values or []]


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
