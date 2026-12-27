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
from vyos import headscale
from vyos.base import Warning
from vyos.config import Config
from vyos.configverify import verify_pki_certificate
from vyos.pki import encode_certificate
from vyos.pki import find_chain
from vyos.pki import load_certificate
from vyos.pki import wrap_private_key
from vyos.utils.network import check_port_availability
from vyos.utils.network import is_listen_port_bind_service

airbag.enable()

BASE = ['vpn', 'headscale']


def get_config(config=None):
    conf = config if config is not None else Config()
    if not conf.exists(BASE):
        return {'settings': None}
    data = conf.get_config_dict(BASE, key_mangling=('-', '_'), get_first_key=True,
                                with_recursive_defaults=True, with_pki=True)
    return {'settings': headscale.effective(data), 'pki': data.get('pki', {})}


def _tls_material(config):
    pki = config['pki']
    cert = pki['certificate'][config['settings']['tls_certificate']]
    cas = {load_certificate(ca['certificate']) for ca in pki.get('ca', {}).values()
           if 'certificate' in ca}
    chain = find_chain(load_certificate(cert['certificate']), cas)
    return {'cert': '\n'.join(encode_certificate(c) for c in chain),
            'key': wrap_private_key(cert['private']['key']) + '\n'}


def verify(config):
    settings = config['settings']
    headscale.validate(settings)
    if settings is None or settings['disable']:
        return
    if settings['tls_certificate']:
        verify_pki_certificate(config, settings['tls_certificate'], no_password_protected=True)
        if 'acme' in config['pki']['certificate'][settings['tls_certificate']]:
            raise ConfigError('ACME certificates are not supported for Headscale; '
                              'certbot needs the port Headscale listens on')
    listeners = [(settings['port'], 'tcp')]
    if settings['derp_server']:
        listeners.append((settings['stun_port'], 'udp'))
    for port, protocol in listeners:
        if (not check_port_availability(settings['listen_address'], port, protocol)
                and not is_listen_port_bind_service(port, 'headscale')):
            raise ConfigError(f'{protocol.upper()} port {port} on {settings["listen_address"]} '
                              'is in use by another service or the address is not '
                              'configured on this router')


def generate(config):
    settings = config['settings']
    config['tls'] = None
    if settings and not settings['disable'] and settings['tls_certificate']:
        config['tls'] = _tls_material(config)


def apply(config):
    for message in headscale.apply(config['settings'], config.get('tls')):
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
