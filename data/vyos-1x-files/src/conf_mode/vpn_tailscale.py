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

import sys

from vyos import ConfigError
from vyos import airbag
from vyos import tailscale
from vyos.base import Warning
from vyos.config import Config

airbag.enable()

BASE = ['vpn', 'tailscale']


def get_config(config=None):
    conf = config if config is not None else Config()
    if not conf.exists(BASE):
        return {'settings': None, 'wireguard_ports': [], 'vrfs': []}
    settings = conf.get_config_dict(BASE, key_mangling=('-', '_'), get_first_key=True,
                                    with_recursive_defaults=True)
    wireguard = conf.get_config_dict(['interfaces', 'wireguard'], key_mangling=('-', '_'),
                                     get_first_key=True)
    ports = [options['port'] for options in wireguard.values()
             if isinstance(options, dict) and 'port' in options]
    # Interface types have their own prefixes, but a VRF may be named tailscaleN.
    return {'settings': tailscale.effective(settings), 'wireguard_ports': ports,
            'vrfs': conf.list_nodes(['vrf', 'name'])}


def verify(config):
    tailscale.validate(config['settings'], config['wireguard_ports'], config['vrfs'])


def generate(config):
    pass


def apply(config):
    for message in tailscale.apply(config['settings']):
        Warning(message)


if __name__ == '__main__':
    try:
        c = get_config()
        verify(c)
        generate(c)
        apply(c)
    except ConfigError as e:
        print(e)
        sys.exit(1)
