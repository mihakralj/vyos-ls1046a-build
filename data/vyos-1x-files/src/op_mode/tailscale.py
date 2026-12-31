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
import time

from tabulate import tabulate
import vyos.opmode
from vyos import tailscale

BASE = ['vpn', 'tailscale']


def _query_context():
    from vyos.configquery import ConfigTreeQuery

    config = ConfigTreeQuery()
    if not config.exists(BASE):
        raise vyos.opmode.UnconfiguredSubsystem('Tailscale is not configured')
    settings = tailscale.effective(config.get_config_dict(
        BASE, key_mangling=('-', '_'), get_first_key=True, with_recursive_defaults=True))
    if settings['disable']:
        raise vyos.opmode.UnconfiguredSubsystem('Tailscale is disabled')
    ethernet = (config.get_config_dict(
        ['interfaces', 'ethernet'], key_mangling=('-', '_'), get_first_key=True)
        if config.exists(['interfaces', 'ethernet']) else {})
    vrfs = config.list_nodes(['vrf', 'name']) if config.exists(['vrf', 'name']) else []
    xfrm_cfg = True if config.exists(['vpn', 'ipsec']) else None
    return settings, ethernet, vrfs, xfrm_cfg


def _settings():
    settings, _, _, _ = _query_context()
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


def _format_offload(report):
    lines = [
        f"Backend:    {report['backend']}",
        f"Interface:  {report['interface']} ({report['link_kind']})",
        f"Requested:  {'yes' if report['requested'] else 'no'}",
        f"Supported:  {'yes' if report['supported'] else 'no'}",
        f"Bound:      {'yes' if report['bound'] else 'no'}",
        f"Active:     {report['active_state']}",
        f"Lease:      {report['lease']}",
        f"Conntrack:  {report['outer_conntrack_bypass']}",
    ]
    counters = report.get('aggregate_counters')
    if counters:
        bound_devs = ', '.join(counters.get('bound_devices') or ()) or 'none'
        lines.append(f'Bound devs: {bound_devs}')
        stats_parts = [
            f'{k}={counters[k]}'
            for k in ('sealed', 'p6_fwd', 'punted', 'rx_stack', 'stopping')
            if k in counters
        ]
        if stats_parts:
            lines.append(f"Counters:   {' '.join(stats_parts)} (device-aggregate)")
    else:
        lines.append('Counters:   unavailable')
    for holdoff in report.get('holdoffs') or ():
        lines.append(f'Hold-off:   {holdoff}')
    if report.get('peers'):
        rows = [
            [
                peer['hostname'],
                ', '.join(peer['addresses']),
                'yes' if peer['online'] else 'no',
                peer['path'],
                'yes' if peer['wgfp_eligible'] else 'no (software)',
                'unknown (aggregate)',
            ]
            for peer in report['peers']
        ]
        lines.append('')
        lines.append(tabulate(
            rows,
            ['Peer', 'Addresses', 'Online', 'Path', 'WGFP eligible', 'Per-peer hits'],
        ))
    return '\n'.join(lines)


def show_status(raw: bool):
    data = _summary()
    return data if raw else _format_status(data)


def show_peers(raw: bool):
    data = _summary()
    if 'peers' not in data:
        raise vyos.opmode.DataUnavailable('tailscaled is not running')
    peers = data['peers']
    return peers if raw else _format_peers(peers)


def show_offload(raw: bool):
    settings, ethernet, vrfs, xfrm_cfg = _query_context()
    status = tailscale.status()
    summary = tailscale.summarize(status)
    report = tailscale.wgfp.inspect_offload(
        settings,
        status_summary=summary,
        ethernet_conf=ethernet,
        vrfs=vrfs,
        xfrm_active=xfrm_cfg,
        path_reasons=tailscale.outer_path_reasons(status, ethernet),
        sample=lambda: time.sleep(1),
    )
    return report if raw else _format_offload(report)


def restart():
    settings = _settings()
    if tailscale._masked(tailscale._run) or not tailscale.ENV_FILE.is_file():
        try:
            tailscale.apply(settings)
        except tailscale.ConfigError as error:
            raise vyos.opmode.InternalError(str(error)) from error
        return
    if settings['backend'] == 'kernel':
        try:
            tailscale.ensure_kernel_link(settings['interface'])
        except tailscale.ConfigError as error:
            raise vyos.opmode.InternalError(str(error)) from error
    subprocess.run([tailscale.SYSTEMCTL, 'restart', tailscale.UNIT], check=True)
    if tailscale.wait_ready() is None:
        raise vyos.opmode.InternalError('tailscaled did not become ready')
    tailscale._run([tailscale.TAILSCALE, f'--socket={tailscale.SOCKET}', 'set',
                    *tailscale.set_args(settings)])
    if settings['backend'] == 'kernel':
        want_ts = settings['interface'] if settings.get('wgfp') else None
        try:
            tailscale.wgfp.reconcile(tailscale_iface=want_ts, update_tailscale=True)
        except tailscale.ConfigError as error:
            raise vyos.opmode.InternalError(str(error)) from error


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
