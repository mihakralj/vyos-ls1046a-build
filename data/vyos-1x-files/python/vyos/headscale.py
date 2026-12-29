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

"""Lifecycle helpers for the stock Headscale coordination server (vpn headscale)."""

import ipaddress
import json
import os
import pwd
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from vyos import ConfigError

UNIT = 'headscale.service'
HEADSCALE = '/usr/bin/headscale'
SYSTEMCTL = '/usr/bin/systemctl'
SERVICE_USER = 'headscale'
RUN_DIR = Path('/run/vyos-headscale')
CONFIG_NAME = 'config.yaml'
POLICY_NAME = 'policy.hujson'
TLS_CERT_NAME = 'tls.crt'
TLS_KEY_NAME = 'tls.key'
STATE_DIR = Path('/config/headscale')
POLICY_ROOTS = (Path('/config'), Path('/opt/vyatta/etc/config'))
POLICY_DENY_SUBDIRS = ('headscale', 'tailscale')
SOCKET = '/run/headscale/headscale.sock'
RUN_OWNER_UID = 0
GRPC_LISTEN = '127.0.0.1:50443'
DEFAULTS = {'port': '443', 'prefix': {'ipv4': '100.64.0.0/10', 'ipv6': 'fd7a:115c:a1e0::/48'}}
DERP_DEFAULTS = {'region_id': '999', 'stun_port': '3478'}
# An explicit empty ACL list compiles to deny-all in 0.29; an absent or
# empty policy file means allow-all, so never ship one.
DEFAULT_POLICY = '{"acls": []}\n'
POLICY_MAX_BYTES = 1 << 20

CGNAT = ipaddress.ip_network('100.64.0.0/10')
TAILSCALE_ULA = ipaddress.ip_network('fd7a:115c:a1e0::/48')
DNS_NAME_RE = re.compile(
    r'^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
    r'(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$')


def _run(argv, check=True, timeout=60):
    return subprocess.run(argv, check=check, timeout=timeout, text=True,
                          stdin=subprocess.DEVNULL, capture_output=True)


def _list(value):
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def effective(conf):
    """Normalize the CLI dict; None means vpn headscale is not configured."""
    if not conf:
        return None
    prefix = {**DEFAULTS['prefix'], **conf.get('prefix', {})}
    tls = conf.get('tls', {})
    dns = conf.get('dns', {})
    derp = conf.get('derp', {})
    server = derp.get('server')
    server = {**DERP_DEFAULTS, **server} if isinstance(server, dict) else (
        dict(DERP_DEFAULTS) if server is not None else None)
    return {
        'disable': 'disable' in conf,
        'server_url': conf.get('server_url', ''),
        'listen_address': conf.get('listen_address', ''),
        'port': int(conf.get('port', DEFAULTS['port'])),
        'tls_certificate': tls.get('certificate', ''),
        'trusted_proxies': sorted(set(_list(tls.get('trusted_proxy')))),
        'prefix_v4': prefix['ipv4'],
        'prefix_v6': prefix['ipv6'],
        'policy_file': conf.get('policy', {}).get('file', ''),
        'base_domain': dns.get('base_domain', ''),
        'nameservers': _list(dns.get('nameserver')),
        'derp_server': server is not None,
        'derp_region_id': int(server['region_id']) if server else int(DERP_DEFAULTS['region_id']),
        'stun_port': int(server['stun_port']) if server else int(DERP_DEFAULTS['stun_port']),
        'derp_map_urls': _list(derp.get('map_url')),
    }


def _https_url(value, what, allow_path=False):
    url = urlsplit(value)
    try:
        _ = url.port
    except ValueError as error:
        raise ConfigError(f'{what} has an invalid port') from error
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.query or url.fragment or (not allow_path and url.path not in ('', '/'))):
        raise ConfigError(f'{what} must be an https:// URL without credentials'
                          + ('' if allow_path else ' or path'))
    return url


def _safe_base_domain(server_host, base_domain):
    # Mirrors isSafeServerURL in headscale 0.29 hscontrol/types/config.go.
    host, base = server_host.lower().rstrip('.'), base_domain.lower().rstrip('.')
    if host == base or host.endswith('.' + base):
        raise ConfigError('DNS base-domain must not contain the server-url host; '
                          'MagicDNS would make the control and DERP server unreachable')


def _resolve_policy_path(raw_path, policy_path=Path, policy_roots=None):
    candidate = policy_path(raw_path)
    if not candidate.is_absolute():
        raise ConfigError('Headscale policy file must be an absolute path')
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as error:
        raise ConfigError(f"Headscale policy file '{candidate}' does not exist") from error
    roots = []
    for root in (POLICY_ROOTS if policy_roots is None else policy_roots):
        try:
            roots.append(Path(root).resolve(strict=False))
        except OSError:
            continue
    allowed_root = next(
        (root for root in roots if resolved != root and resolved.is_relative_to(root)),
        None,
    )
    if allowed_root is None:
        raise ConfigError('Headscale policy file must reside under /config')
    for subdir in POLICY_DENY_SUBDIRS:
        denied = (allowed_root / subdir).resolve(strict=False)
        if resolved == denied or resolved.is_relative_to(denied):
            raise ConfigError(f'Headscale policy file must not reside in /config/{subdir}')
    if not resolved.is_file():
        raise ConfigError(f"Headscale policy file '{candidate}' does not exist")
    if resolved.stat().st_size > POLICY_MAX_BYTES:
        raise ConfigError('Headscale policy file is larger than 1 MiB')
    return resolved


def validate(settings, policy_path=Path, policy_roots=None):
    if settings is None or settings['disable']:
        return
    if not settings['server_url']:
        raise ConfigError('Headscale server-url is required')
    url = _https_url(settings['server_url'], 'Headscale server-url')
    if not settings['listen_address']:
        raise ConfigError('Headscale listen-address is required')
    try:
        listen_ip = ipaddress.ip_address(settings['listen_address'])
    except ValueError as error:
        raise ConfigError('Headscale listen-address must be an IP address') from error
    if listen_ip.is_unspecified:
        raise ConfigError('Headscale listen-address must not be unspecified (0.0.0.0 or ::)')
    if not 1 <= settings['port'] <= 65535:
        raise ConfigError('Headscale port must be between 1 and 65535')

    if bool(settings['tls_certificate']) == bool(settings['trusted_proxies']):
        raise ConfigError("Headscale needs exactly one of 'tls certificate' "
                          "or 'tls trusted-proxy'")
    for proxy in settings['trusted_proxies']:
        try:
            network = ipaddress.ip_network(proxy, strict=False)
        except ValueError as error:
            raise ConfigError(f"Invalid trusted-proxy prefix '{proxy}'") from error
        if network.prefixlen == 0:
            raise ConfigError('trusted-proxy must not be 0.0.0.0/0 or ::/0')

    for key, supernet, label in (('prefix_v4', CGNAT, 'ipv4'), ('prefix_v6', TAILSCALE_ULA, 'ipv6')):
        try:
            network = ipaddress.ip_network(settings[key])
        except ValueError as error:
            raise ConfigError(f"Invalid Headscale prefix {label} '{settings[key]}'") from error
        if network.version != supernet.version or not network.subnet_of(supernet):
            raise ConfigError(f'Headscale prefix {label} must lie within {supernet}')

    if settings['base_domain']:
        if not DNS_NAME_RE.match(settings['base_domain']):
            raise ConfigError('Headscale DNS base-domain must be a DNS name')
        _safe_base_domain(url.hostname, settings['base_domain'])
    for server in settings['nameservers']:
        try:
            ipaddress.ip_address(server)
        except ValueError as error:
            raise ConfigError(f"Headscale DNS nameserver '{server}' must be an IP address") from error

    if not settings['derp_server'] and not settings['derp_map_urls']:
        raise ConfigError("Headscale needs 'derp server' or at least one 'derp map-url'; "
                          'it refuses to start with an empty DERP map')
    for map_url in settings['derp_map_urls']:
        _https_url(map_url, 'Headscale DERP map-url', allow_path=True)
    if not 900 <= settings['derp_region_id'] <= 999:
        raise ConfigError('Headscale DERP region-id must be between 900 and 999')
    if not 1 <= settings['stun_port'] <= 65535:
        raise ConfigError('Headscale DERP stun-port must be between 1 and 65535')

    if settings['policy_file']:
        _resolve_policy_path(settings['policy_file'], policy_path=policy_path,
                             policy_roots=policy_roots)


def read_policy(settings, policy_roots=None):
    if not settings['policy_file']:
        return DEFAULT_POLICY
    resolved = _resolve_policy_path(settings['policy_file'], policy_roots=policy_roots)
    try:
        fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            text = handle.read(POLICY_MAX_BYTES + 1)
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f'Cannot read Headscale policy file: {error}') from error
    if len(text.encode('utf-8')) > POLICY_MAX_BYTES:
        raise ConfigError('Headscale policy file is larger than 1 MiB')
    if not text.strip():
        raise ConfigError('Headscale policy file is empty; an empty policy allows all traffic')
    return text


def tls_material(settings, pki):
    if not settings or not settings['tls_certificate']:
        return None
    from vyos.pki import (
        encode_certificate,
        find_chain,
        load_certificate,
        wrap_private_key,
    )

    cert = (pki or {}).get('certificate', {}).get(settings['tls_certificate'])
    if not cert or 'certificate' not in cert or 'key' not in cert.get('private', {}):
        raise ConfigError('Headscale TLS certificate material is missing')
    cas = {load_certificate(ca['certificate']) for ca in (pki or {}).get('ca', {}).values()
           if 'certificate' in ca}
    chain = find_chain(load_certificate(cert['certificate']), cas)
    return {'cert': '\n'.join(encode_certificate(c) for c in chain),
            'key': wrap_private_key(cert['private']['key']) + '\n'}


def _host_port(address, port):
    return f'[{address}]:{port}' if ':' in address else f'{address}:{port}'


def render_config(settings, run_dir=RUN_DIR, state_dir=STATE_DIR):
    """Headscale config as JSON, which YAML 1.2 (and viper) parses unchanged."""
    tls = bool(settings['tls_certificate'])
    derp_server = {'enabled': False}
    if settings['derp_server']:
        derp_server = {
            'enabled': True,
            'region_id': settings['derp_region_id'],
            'region_code': 'headscale',
            'region_name': 'Headscale Embedded DERP',
            'verify_clients': True,
            'stun_listen_addr': _host_port(settings['listen_address'], settings['stun_port']),
            'private_key_path': str(state_dir / 'derp_server_private.key'),
            'automatically_add_embedded_derp_region': True,
        }
    config = {
        'server_url': settings['server_url'].rstrip('/'),
        'listen_addr': _host_port(settings['listen_address'], settings['port']),
        'metrics_listen_addr': '',
        'grpc_listen_addr': GRPC_LISTEN,
        'grpc_allow_insecure': False,
        # headscale parses these with netip.ParsePrefix, which rejects bare hosts
        'trusted_proxies': [str(ipaddress.ip_network(proxy, strict=False))
                            for proxy in settings['trusted_proxies']],
        'noise': {'private_key_path': str(state_dir / 'noise_private.key')},
        'prefixes': {'v4': settings['prefix_v4'], 'v6': settings['prefix_v6'],
                     'allocation': 'sequential'},
        'derp': {
            'server': derp_server,
            'urls': settings['derp_map_urls'],
            'paths': [],
            'auto_update_enabled': bool(settings['derp_map_urls']),
            'update_frequency': '3h',
        },
        'disable_check_updates': True,
        'database': {'type': 'sqlite', 'sqlite': {
            'path': str(state_dir / 'db.sqlite'), 'write_ahead_log': True}},
        'tls_cert_path': str(run_dir / TLS_CERT_NAME) if tls else '',
        'tls_key_path': str(run_dir / TLS_KEY_NAME) if tls else '',
        'log': {'level': 'info', 'format': 'text'},
        'policy': {'mode': 'file', 'path': str(run_dir / POLICY_NAME)},
        'dns': {
            'magic_dns': bool(settings['base_domain']),
            'base_domain': settings['base_domain'],
            'override_local_dns': bool(settings['nameservers']),
            'nameservers': {'global': settings['nameservers'], 'split': {}},
            'search_domains': [],
        },
        'unix_socket': SOCKET,
        'unix_socket_permission': '0770',
        'logtail': {'enabled': False},
    }
    return json.dumps(config, indent=2, sort_keys=True) + '\n'


def service_owner():
    try:
        entry = pwd.getpwnam(SERVICE_USER)
    except KeyError as error:
        raise ConfigError(f"System user '{SERVICE_USER}' is missing; "
                          'the headscale package is not installed') from error
    return entry.pw_uid, entry.pw_gid


def _write_atomic(path, text, mode, owner):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.chown(tmp, *owner)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _open_private_dir(path, owner, mode):
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise ConfigError(f'{path} must be a directory') from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            raise ConfigError(f'{path} must be a directory')
        if (info.st_uid, info.st_gid) != owner:
            os.fchown(fd, *owner)
        if info.st_mode & 0o7777 != mode:
            os.fchmod(fd, mode)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _private_dir(path, owner, mode):
    os.close(_open_private_dir(path, owner, mode))


def ensure_state_dir(owner, path=STATE_DIR):
    """Own state by the numeric headscale UID without following symlinks."""
    top_fd = _open_private_dir(path, owner, 0o700)
    try:
        for _root, dirs, files, dir_fd in os.fwalk('.', dir_fd=top_fd, follow_symlinks=False):
            for name in dirs + files:
                info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                if (info.st_uid, info.st_gid) != owner:
                    os.chown(name, owner[0], owner[1], dir_fd=dir_fd, follow_symlinks=False)
    finally:
        os.close(top_fd)


def _read(path):
    try:
        return path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None


def health(run=_run, run_dir=RUN_DIR):
    result = run([HEADSCALE, '-c', str(run_dir / CONFIG_NAME), 'health', '-o', 'json'],
                 check=False, timeout=15)
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return None
    return data if data.get('database_connectivity') else None


def wait_ready(run=_run, run_dir=RUN_DIR, timeout=30.0, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + timeout
    while True:
        current = health(run, run_dir)
        if current:
            return current
        if clock() >= deadline:
            return None
        sleep(0.5)


def check_policy(text, run=_run, run_dir=RUN_DIR, owner=None):
    """Validate a candidate policy against the running server before publishing it."""
    fd, tmp = tempfile.mkstemp(dir=run_dir, prefix='.policy-check.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        if owner:
            os.chown(tmp, *owner)
        os.chmod(tmp, 0o640)
        result = run([HEADSCALE, '-c', str(run_dir / CONFIG_NAME), 'policy', 'check', '-f', tmp],
                     check=False, timeout=30)
    finally:
        Path(tmp).unlink(missing_ok=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        raise ConfigError(f'Headscale policy rejected: {detail}')


def _active(run):
    return run([SYSTEMCTL, 'is-active', '--quiet', UNIT], check=False).returncode == 0


def refresh_policy(settings, run=_run, run_dir=RUN_DIR, owner=None):
    """Re-publish an edited policy file; editing it does not trigger a commit."""
    owner = owner or service_owner()
    policy = read_policy(settings)
    if _read(run_dir / POLICY_NAME) == policy:
        return False
    if _active(run):
        check_policy(policy, run, run_dir, (RUN_OWNER_UID, owner[1]))
    _write_atomic(run_dir / POLICY_NAME, policy, 0o640, (RUN_OWNER_UID, owner[1]))
    return True


def _masked(run):
    result = run([SYSTEMCTL, 'is-enabled', UNIT], check=False)
    return result.stdout.strip().startswith('masked')


def stop(run=_run, run_dir=RUN_DIR):
    """Return to the shipped inert state; users, nodes and keys are kept."""
    if _active(run):
        run([SYSTEMCTL, 'stop', UNIT])
    for name in (CONFIG_NAME, POLICY_NAME, TLS_CERT_NAME, TLS_KEY_NAME):
        (run_dir / name).unlink(missing_ok=True)
    if not _masked(run):
        run([SYSTEMCTL, 'mask', UNIT])


def apply(settings, tls=None, run=_run, run_dir=RUN_DIR, state_dir=STATE_DIR,
          owner=None, wait=wait_ready):
    """Converge headscale on settings. tls is {'cert': chain PEM, 'key': key PEM} or None."""
    if settings is None or settings['disable']:
        stop(run, run_dir)
        return []
    owner = owner or service_owner()
    files = {CONFIG_NAME: render_config(settings, run_dir, state_dir)}
    if settings['tls_certificate']:
        if not tls:
            raise ConfigError('Headscale TLS certificate material is missing')
        files[TLS_CERT_NAME], files[TLS_KEY_NAME] = tls['cert'], tls['key']
    policy = read_policy(settings)
    previous = {name: _read(run_dir / name)
                for name in (CONFIG_NAME, TLS_CERT_NAME, TLS_KEY_NAME, POLICY_NAME)}
    restart = any(previous[name] != files.get(name)
                  for name in (CONFIG_NAME, TLS_CERT_NAME, TLS_KEY_NAME))
    policy_changed = previous[POLICY_NAME] != policy
    active = _active(run)
    if active and policy_changed:
        # SIGHUP with an invalid policy only logs an error and keeps the old
        # policy, so reject it while the running server is still untouched.
        check_policy(policy, run, run_dir, (RUN_OWNER_UID, owner[1]))

    ensure_state_dir(owner, state_dir)
    _private_dir(run_dir, (RUN_OWNER_UID, owner[1]), 0o750)
    for name in (TLS_CERT_NAME, TLS_KEY_NAME):
        if name not in files:
            (run_dir / name).unlink(missing_ok=True)
    for name, text in {**files, POLICY_NAME: policy}.items():
        _write_atomic(run_dir / name, text, 0o640, (RUN_OWNER_UID, owner[1]))
    try:
        if _masked(run):
            run([SYSTEMCTL, 'unmask', UNIT])
        if restart or not active:
            run([SYSTEMCTL, 'restart', UNIT])
        elif policy_changed:
            run([SYSTEMCTL, 'reload', UNIT])
        if wait(run, run_dir) is None:
            raise ConfigError('headscale did not become healthy')
    except (ConfigError, OSError, subprocess.SubprocessError) as error:
        detail = (getattr(error, 'stderr', None) or str(error)).strip()
        stop(run, run_dir)
        raise ConfigError(f'Headscale apply failed, service stopped: {detail}') from error
    warnings = []
    if not settings['policy_file']:
        warnings.append('Headscale uses the default deny-all policy; '
                        "set 'vpn headscale policy file' to allow tailnet traffic")
    return warnings


def cli(args, run=_run, run_dir=RUN_DIR, timeout=30):
    """Run a headscale admin command over the local socket and decode its JSON."""
    result = run([HEADSCALE, '-c', str(run_dir / CONFIG_NAME), *args, '-o', 'json'],
                 check=False, timeout=timeout)
    try:
        data = json.loads(result.stdout) if result.stdout.strip() else None
    except ValueError:
        data = None
    if result.returncode != 0:
        detail = data.get('error') if isinstance(data, dict) else None
        raise RuntimeError(detail or (result.stderr or result.stdout).strip()
                           or f"headscale {' '.join(args)} failed")
    return data


def _time(value):
    if not isinstance(value, dict) or not value.get('seconds'):
        return ''
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(int(value['seconds'])))


def summarize_users(users):
    """Allow-listed users; OIDC identity fields are never copied."""
    rows = [{'id': int(user.get('id', 0)), 'name': user.get('name', ''),
             'created': _time(user.get('created_at'))} for user in users or []]
    return sorted(rows, key=lambda row: row['id'])


def summarize_nodes(nodes):
    """Allow-listed nodes; machine, node, disco and auth keys are never copied."""
    rows = []
    for node in nodes or []:
        rows.append({
            'id': int(node.get('id', 0)),
            'name': node.get('given_name') or node.get('name', ''),
            'user': (node.get('user') or {}).get('name', ''),
            'addresses': [str(ip) for ip in node.get('ip_addresses') or []],
            'online': bool(node.get('online')),
            'last_seen': _time(node.get('last_seen')),
            'expiry': _time(node.get('expiry')),
            'tags': sorted(node.get('tags') or []),
            'available_routes': sorted(node.get('available_routes') or []),
            'approved_routes': sorted(node.get('approved_routes') or []),
        })
    return sorted(rows, key=lambda row: row['id'])


def summarize_preauth_key(key):
    """The one place a secret is shown: the key the operator just generated."""
    return {
        'id': int(key.get('id', 0)),
        'user': (key.get('user') or {}).get('name', ''),
        'key': key.get('key', ''),
        'reusable': bool(key.get('reusable')),
        'ephemeral': bool(key.get('ephemeral')),
        'expiration': _time(key.get('expiration')),
        'tags': sorted(key.get('acl_tags') or []),
    }
