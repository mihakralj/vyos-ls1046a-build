#!/usr/bin/env python3
#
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

import json
import re
import subprocess
import sys
from typing import Optional

import vyos.opmode
from tabulate import tabulate
from vyos import headscale

BASE = ['vpn', 'headscale']
USER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$')
AUTH_ID_RE = re.compile(r'^hskey-authreq-[A-Za-z0-9_-]{24}$')
DURATION_RE = re.compile(r'^[1-9][0-9]{0,3}[mhd]$')


def _settings():
    from vyos.configquery import ConfigTreeQuery

    config = ConfigTreeQuery()
    if not config.exists(BASE):
        raise vyos.opmode.UnconfiguredSubsystem('Headscale is not configured')
    settings = headscale.effective(config.get_config_dict(
        BASE, key_mangling=('-', '_'), get_first_key=True, with_recursive_defaults=True))
    if settings['disable']:
        raise vyos.opmode.UnconfiguredSubsystem('Headscale is disabled')
    return settings


def _cli(*args):
    _settings()
    try:
        return headscale.cli(list(args))
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        raise vyos.opmode.DataUnavailable(f'Headscale: {error}') from error


def _user(name):
    if not USER_RE.match(name):
        raise vyos.opmode.IncorrectValue('User name must be 1-64 of A-Z a-z 0-9 . _ @ -')
    return name


def _user_id(name):
    for user in headscale.summarize_users(_cli('users', 'list')):
        if user['name'] == name:
            return user['id']
    raise vyos.opmode.IncorrectValue(f"Headscale user '{name}' does not exist")


def _status():
    settings = _settings()
    healthy = headscale.health() is not None
    data = {'server_url': settings['server_url'], 'healthy': healthy,
            'version': '', 'users': 0, 'nodes': 0, 'nodes_online': 0}
    version = subprocess.run([headscale.HEADSCALE, 'version', '-o', 'json'], check=False,
                             capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10)
    try:
        data['version'] = json.loads(version.stdout).get('version', '')
    except (ValueError, AttributeError):
        pass
    if healthy:
        nodes = headscale.summarize_nodes(_cli('nodes', 'list'))
        data['users'] = len(headscale.summarize_users(_cli('users', 'list')))
        data['nodes'] = len(nodes)
        data['nodes_online'] = sum(node['online'] for node in nodes)
    return data


def show_status(raw: bool):
    data = _status()
    if raw:
        return data
    return '\n'.join([
        f"Server URL: {data['server_url']}",
        f"Health:     {'ok' if data['healthy'] else 'unavailable'}",
        f"Version:    {data['version'] or 'unavailable'}",
        f"Users:      {data['users']}",
        f"Nodes:      {data['nodes_online']} online of {data['nodes']}",
    ])


def show_users(raw: bool):
    users = headscale.summarize_users(_cli('users', 'list'))
    if raw:
        return users
    return tabulate([[u['id'], u['name'], u['created']] for u in users], ['ID', 'User', 'Created'])


def show_nodes(raw: bool):
    nodes = headscale.summarize_nodes(_cli('nodes', 'list'))
    if raw:
        return nodes
    rows = [[n['id'], n['name'], n['user'], ', '.join(n['addresses']),
             'yes' if n['online'] else 'no', n['last_seen'] or '-',
             ', '.join(n['approved_routes']) or '-'] for n in nodes]
    return tabulate(rows, ['ID', 'Node', 'User', 'Addresses', 'Online', 'Last seen', 'Routes'])


def add_user(name: str):
    """Create a Headscale user (namespace for nodes and keys)."""
    _cli('users', 'create', _user(name))
    print(f"Created Headscale user '{name}'")


def delete_user(name: str):
    """Delete a Headscale user that owns no nodes."""
    _cli('users', 'destroy', '--identifier', str(_user_id(_user(name))), '--force')
    print(f"Deleted Headscale user '{name}'")


def generate_preauth_key(raw: bool, user: str, expiration: Optional[str] = None,
                         reusable: bool = False):
    """Generate a pre-authorized key; it is shown once and never stored by VyOS."""
    expiration = expiration or '1h'
    if not DURATION_RE.match(expiration):
        raise vyos.opmode.IncorrectValue('Expiration must be like 30m, 1h or 7d')
    args = ['preauthkeys', 'create', '--user', str(_user_id(_user(user))),
            '--expiration', expiration]
    if reusable:
        args.append('--reusable')
    key = headscale.summarize_preauth_key(_cli(*args))
    if raw:
        return key
    return '\n'.join([
        f"Key:        {key['key']}",
        f"User:       {user}",
        f"Expiration: {key['expiration']}",
        f"Reusable:   {'yes' if key['reusable'] else 'no'}",
        "Use it once with 'connect tailscale auth-key' on the client; it is not shown again.",
    ])


def add_node(auth_id: str, user: str):
    """Register a node from the auth ID shown in its login URL."""
    if not AUTH_ID_RE.match(auth_id):
        raise vyos.opmode.IncorrectValue('Auth ID must look like hskey-authreq-<24 characters>')
    node = headscale.summarize_nodes([_cli('auth', 'register', '--auth-id', auth_id,
                                           '--user', _user(user))])[0]
    print(f"Registered node {node['id']} '{node['name']}' for user '{user}'")


def delete_node(node_id: int):
    """Remove a node; it must log in again to rejoin."""
    _cli('nodes', 'delete', '--identifier', str(node_id), '--force')
    print(f'Deleted Headscale node {node_id}')


def restart():
    """Re-validate and publish the policy file, then restart the server."""
    from vyos.configquery import ConfigTreeQuery

    settings = _settings()
    if (headscale._masked(headscale._run)
            or not (headscale.RUN_DIR / headscale.CONFIG_NAME).is_file()):
        pki = {}
        if settings['tls_certificate']:
            pki = ConfigTreeQuery().get_config_dict(
                ['pki'], key_mangling=('-', '_'), get_first_key=True,
                no_tag_node_value_mangle=True)
        try:
            headscale.apply(settings, headscale.tls_material(settings, pki))
        except headscale.ConfigError as error:
            raise vyos.opmode.InternalError(str(error)) from error
        return
    try:
        headscale.refresh_policy(settings)
    except headscale.ConfigError as error:
        raise vyos.opmode.IncorrectValue(str(error)) from error
    subprocess.run([headscale.SYSTEMCTL, 'restart', headscale.UNIT], check=True)
    if headscale.wait_ready() is None:
        raise vyos.opmode.InternalError('headscale did not become healthy')


if __name__ == '__main__':
    try:
        res = vyos.opmode.run(sys.modules[__name__])
        if res:
            print(res)
    except (ValueError, vyos.opmode.Error, subprocess.CalledProcessError) as e:
        print(e)
        sys.exit(1)
