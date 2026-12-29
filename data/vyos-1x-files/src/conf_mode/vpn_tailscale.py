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

from vyos import ConfigError, airbag, headscale, tailscale
from vyos.base import Warning  # pylint: disable=redefined-builtin
from vyos.config import Config

airbag.enable()

BASE = ['vpn', 'tailscale']


def get_config(config=None):
    conf = config if config is not None else Config()
    if not conf.exists(BASE):
        return {
            'settings': None,
            'wireguard_ports': [],
            'vrfs': [],
            'headscale_stun_port': None,
            'ethernet': {},
            'xfrm_configured': False,
        }
    settings = conf.get_config_dict(BASE, key_mangling=('-', '_'), get_first_key=True,
                                    with_recursive_defaults=True)
    wireguard = conf.get_config_dict(['interfaces', 'wireguard'], key_mangling=('-', '_'),
                                     get_first_key=True)
    ports = [options['port'] for options in wireguard.values()
             if isinstance(options, dict) and 'disable' not in options and 'port' in options]
    ethernet = conf.get_config_dict(['interfaces', 'ethernet'], key_mangling=('-', '_'),
                                    get_first_key=True)
    stun_port = None
    if conf.exists(['vpn', 'headscale']):
        hs = headscale.effective(conf.get_config_dict(
            ['vpn', 'headscale'], key_mangling=('-', '_'), get_first_key=True,
            with_recursive_defaults=True))
        if hs and not hs['disable'] and hs['derp_server']:
            stun_port = hs['stun_port']
    # Interface types have their own prefixes, but a VRF may be named tailscaleN.
    return {
        'settings': tailscale.effective(settings),
        'wireguard_ports': ports,
        'vrfs': conf.list_nodes(['vrf', 'name']),
        'headscale_stun_port': stun_port,
        'ethernet': ethernet if isinstance(ethernet, dict) else {},
        'xfrm_configured': bool(conf.exists(['vpn', 'ipsec'])),
    }


def verify(config):
    tailscale.validate(config['settings'], config['wireguard_ports'], config['vrfs'],
                       config.get('headscale_stun_port'))


def generate(config):
    pass


def apply(config):
    settings = config['settings']
    kwargs = {}
    if settings and settings.get('wgfp'):
        kwargs = {
            'ethernet_conf': config.get('ethernet'),
            'vrfs': config.get('vrfs') or (),
            'xfrm_active': True if config.get('xfrm_configured') else None,
        }
    for message in tailscale.apply(settings, **kwargs):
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
