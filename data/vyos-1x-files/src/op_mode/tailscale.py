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

import getpass
import subprocess
import sys

import vyos.opmode
from tabulate import tabulate
from vyos import tailscale

BASE = ['vpn', 'tailscale']


def _settings():
    from vyos.configquery import ConfigTreeQuery

    config = ConfigTreeQuery()
    if not config.exists(BASE):
        raise vyos.opmode.UnconfiguredSubsystem('Tailscale is not configured')
    settings = tailscale.effective(config.get_config_dict(
        BASE, key_mangling=('-', '_'), get_first_key=True, with_recursive_defaults=True))
    if settings['disable']:
        raise vyos.opmode.UnconfiguredSubsystem('Tailscale is disabled')
    return settings


def _summary():
    _settings()
    return tailscale.summarize(tailscale.status())


def _format_status(data):
    peers = data.get('peers', [])
    lines = [
        f"State:     {data['state']}",
        f"Version:   {data.get('version') or 'unavailable'}",
        f"Hostname:  {data.get('hostname', '')}",
        f"DNS name:  {data.get('dns_name') or '-'}",
        f"Tailnet:   {data.get('tailnet') or '-'}",
        f"Addresses: {', '.join(data.get('addresses', [])) or '-'}",
        f"Peers:     {sum(peer['online'] for peer in peers)} online of {len(peers)}",
    ]
    if data['state'] in ('NeedsLogin', 'NeedsMachineAuth'):
        lines.append("Login required: run 'connect tailscale'")
    for item in data.get('health', []):
        lines.append(f'Health:    {item}')
    return '\n'.join(lines)


def _format_peers(peers):
    rows = [[peer['hostname'], ', '.join(peer['addresses']), peer['os'],
             'yes' if peer['online'] else 'no', peer['connection'],
             peer['rx_bytes'], peer['tx_bytes']] for peer in peers]
    return tabulate(rows, ['Peer', 'Addresses', 'OS', 'Online', 'Connection', 'RX bytes', 'TX bytes'])


def show_status(raw: bool):
    data = _summary()
    return data if raw else _format_status(data)


def show_peers(raw: bool):
    data = _summary()
    if 'peers' not in data:
        raise vyos.opmode.DataUnavailable('tailscaled is not running')
    peers = data['peers']
    return peers if raw else _format_peers(peers)


def restart():
    settings = _settings()
    if tailscale._masked(tailscale._run) or not tailscale.ENV_FILE.is_file():
        try:
            tailscale.apply(settings)
        except tailscale.ConfigError as error:
            raise vyos.opmode.InternalError(str(error)) from error
        return
    subprocess.run([tailscale.SYSTEMCTL, 'restart', tailscale.UNIT], check=True)
    if tailscale.wait_ready() is None:
        raise vyos.opmode.InternalError('tailscaled did not become ready')
    tailscale._run([tailscale.TAILSCALE, f'--socket={tailscale.SOCKET}', 'set',
                    *tailscale.set_args(settings)])


def execute_login(auth_key: bool):
    """Log in with the committed settings; an auth key is read from the terminal."""
    settings = _settings()
    current = tailscale.status()
    if current is None:
        raise vyos.opmode.DataUnavailable('tailscaled is not running')
    if current.get('BackendState') == 'Running':
        raise vyos.opmode.UnsupportedOperation(
            "Already logged in; run 'disconnect tailscale' first to re-authenticate")
    key = getpass.getpass('Auth key: ') if auth_key else None
    try:
        rc = tailscale.login(settings, key)
    except ValueError as error:
        raise vyos.opmode.IncorrectValue(str(error)) from error
    if rc != 0:
        raise vyos.opmode.InternalError('Tailscale login did not complete')


def execute_logout():
    """Log out and expire this node's key; local state is kept."""
    _settings()
    subprocess.run([tailscale.TAILSCALE, f'--socket={tailscale.SOCKET}', 'logout'], check=True)


if __name__ == '__main__':
    try:
        res = vyos.opmode.run(sys.modules[__name__])
        if res:
            print(res)
    except (ValueError, vyos.opmode.Error, subprocess.CalledProcessError) as e:
        print(e)
        sys.exit(1)
