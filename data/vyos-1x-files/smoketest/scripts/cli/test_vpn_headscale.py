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
import os
import pwd
import stat
import unittest

from base_vyostest_shim import VyOSUnitTestSHIM

from vyos.configsession import ConfigSessionError
from vyos.utils.process import rc_cmd

from test_vpn_openconnect import ca_data
from test_vpn_openconnect import ca_key_data
from test_vpn_openconnect import cert_data
from test_vpn_openconnect import cert_key_data

base_path = ['vpn', 'headscale']
pki_path = ['pki']
pki_name = 'headscale-smoke'

UNIT = 'headscale.service'
RUN_DIR = '/run/vyos-headscale'
CONFIG = f'{RUN_DIR}/config.yaml'
POLICY = f'{RUN_DIR}/policy.hujson'
STATE_DIR = '/config/headscale'
OP_SCRIPT = '/usr/libexec/vyos/op_mode/headscale.py'

listen_address = '127.0.0.1'
port = '18443'
stun_port = '13478'
server_url = 'https://hs.smoke.vyos.invalid'
policy_ok = '/tmp/headscale-smoke-ok.hujson'
policy_bad = '/tmp/headscale-smoke-bad.hujson'
policy_allow = '{"acls": [{"action": "accept", "src": ["*"], "dst": ["*:*"]}]}\n'
policy_deny_all = '{"acls": []}\n'


def systemctl(args):
    return rc_cmd(f'systemctl {args} {UNIT}')


def unit_active():
    return systemctl('is-active --quiet')[0] == 0


def unit_masked():
    return systemctl('is-enabled')[1].strip().startswith('masked')


def main_pid():
    return systemctl('show -P MainPID')[1].strip()


def read(path):
    with open(path, encoding='utf-8') as handle:
        return handle.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(text)


def headscale_sockets():
    """(protocol, local address) of every socket the headscale process listens on."""
    sockets = set()
    for line in rc_cmd('ss -Htulnp')[1].splitlines():
        fields = line.split()
        if len(fields) >= 5 and '"headscale"' in line:
            sockets.add((fields[0], fields[4]))
    return sockets


class TestVPNHeadscale(VyOSUnitTestSHIM.TestCase):
    @classmethod
    def setUpClass(cls):
        super(TestVPNHeadscale, cls).setUpClass()
        # ensure we can also run this test on a live system
        cls.cli_delete(cls, base_path)
        cls.cli_set(cls, pki_path + ['ca', pki_name, 'certificate', ca_data.replace('\n', '')])
        cls.cli_set(cls, pki_path + ['ca', pki_name, 'private', 'key', ca_key_data.replace('\n', '')])
        cls.cli_set(cls, pki_path + ['certificate', pki_name, 'certificate', cert_data.replace('\n', '')])
        cls.cli_set(cls, pki_path + ['certificate', pki_name, 'private', 'key', cert_key_data.replace('\n', '')])
        write(policy_ok, policy_allow)
        write(policy_bad, '{"acls": [\n')

    @classmethod
    def tearDownClass(cls):
        cls.cli_delete(cls, base_path)
        cls.cli_delete(cls, pki_path + ['ca', pki_name])
        cls.cli_delete(cls, pki_path + ['certificate', pki_name])
        for path in (policy_ok, policy_bad):
            if os.path.exists(path):
                os.unlink(path)
        super(TestVPNHeadscale, cls).tearDownClass()

    def tearDown(self):
        self.cli_delete(base_path)
        self.cli_commit()
        # Deleting the service returns the shipped inert state but keeps identity
        self.assertFalse(unit_active())
        self.assertTrue(unit_masked())
        for name in ('config.yaml', 'policy.hujson', 'tls.crt', 'tls.key'):
            self.assertFalse(os.path.exists(f'{RUN_DIR}/{name}'), name)
        self.assertTrue(os.path.isdir(STATE_DIR))
        self.assertEqual(headscale_sockets(), set())
        super().tearDown()

    def base_config(self):
        self.cli_set(base_path + ['server-url', server_url])
        self.cli_set(base_path + ['listen-address', listen_address])
        self.cli_set(base_path + ['port', port])

    def assert_healthy(self):
        self.assertTrue(unit_active())
        self.assertFalse(unit_masked())
        rc, out = rc_cmd(f'headscale -c {CONFIG} health -o json')
        self.assertEqual(rc, 0, out)
        self.assertTrue(json.loads(out).get('database_connectivity'))

    def assert_runtime_files(self):
        uid, gid = pwd.getpwnam('headscale')[2:4]
        info = os.stat(RUN_DIR)
        self.assertEqual((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)), (0, gid, 0o750))
        for name in ('config.yaml', 'policy.hujson'):
            info = os.stat(f'{RUN_DIR}/{name}')
            self.assertEqual((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)),
                             (0, gid, 0o640), name)
        info = os.stat(STATE_DIR)
        self.assertEqual((info.st_uid, stat.S_IMODE(info.st_mode)), (uid, 0o700))
        for name in os.listdir(STATE_DIR):
            self.assertEqual(os.lstat(f'{STATE_DIR}/{name}').st_uid, uid, name)

    def test_01_trusted_proxy_embedded_derp(self):
        self.base_config()
        self.cli_set(base_path + ['tls', 'trusted-proxy', '127.0.0.1'])
        self.cli_set(base_path + ['derp', 'server', 'stun-port', stun_port])
        self.cli_set(base_path + ['dns', 'base-domain', 'tailnet.vyos.invalid'])
        self.cli_set(base_path + ['dns', 'nameserver', '192.0.2.53'])
        out = self.cli_commit()
        self.assertIn('deny-all', out)

        self.assert_healthy()
        self.assert_runtime_files()
        config = json.loads(read(CONFIG))
        self.assertEqual(config['server_url'], server_url)
        self.assertEqual(config['listen_addr'], f'{listen_address}:{port}')
        self.assertEqual(config['trusted_proxies'], ['127.0.0.1/32'])
        self.assertEqual(config['tls_cert_path'], '')
        self.assertEqual(config['metrics_listen_addr'], '')
        self.assertEqual(config['derp']['server']['region_id'], 999)
        self.assertTrue(config['dns']['magic_dns'])
        self.assertTrue(config['dns']['override_local_dns'])
        self.assertEqual(read(POLICY), policy_deny_all)

        # HTTP and STUN only: no metrics/debug listener, and without TLS no gRPC TCP listener
        self.assertEqual(headscale_sockets(), {('tcp', f'{listen_address}:{port}'),
                                               ('udp', f'{listen_address}:{stun_port}')})

        # Disable stops the server and keeps identity
        self.cli_set(base_path + ['disable'])
        self.cli_commit()
        self.assertFalse(unit_active())
        self.assertTrue(unit_masked())
        self.assertTrue(os.path.exists(f'{STATE_DIR}/db.sqlite'))
        self.assertTrue(os.path.exists(f'{STATE_DIR}/noise_private.key'))
        self.cli_delete(base_path + ['disable'])
        self.cli_commit()
        self.assert_healthy()

    def test_02_tls_certificate(self):
        self.base_config()
        self.cli_set(base_path + ['tls', 'certificate', pki_name])
        self.cli_set(base_path + ['derp', 'map-url', 'https://controlplane.tailscale.com/derpmap/default'])
        self.cli_commit()

        self.assert_healthy()
        self.assert_runtime_files()
        config = json.loads(read(CONFIG))
        self.assertEqual(config['tls_cert_path'], f'{RUN_DIR}/tls.crt')
        self.assertEqual(config['trusted_proxies'], [])
        self.assertFalse(config['derp']['server']['enabled'])
        # Leaf plus CA chain and the key are readable by the service group only
        self.assertEqual(read(f'{RUN_DIR}/tls.crt').count('BEGIN CERTIFICATE'), 2)
        for name in ('tls.crt', 'tls.key'):
            self.assertEqual(stat.S_IMODE(os.stat(f'{RUN_DIR}/{name}').st_mode), 0o640)
        # TLS turns on remote gRPC; it must stay on loopback
        self.assertEqual(headscale_sockets(), {('tcp', f'{listen_address}:{port}'),
                                               ('tcp', '127.0.0.1:50443')})

        # Switching to proxy mode removes the published key material
        self.cli_delete(base_path + ['tls', 'certificate'])
        self.cli_set(base_path + ['tls', 'trusted-proxy', '127.0.0.1'])
        self.cli_commit()
        self.assert_healthy()
        self.assertFalse(os.path.exists(f'{RUN_DIR}/tls.crt'))
        self.assertFalse(os.path.exists(f'{RUN_DIR}/tls.key'))

    def test_03_verify(self):
        self.cli_set(base_path + ['listen-address', listen_address])
        self.cli_set(base_path + ['port', port])
        self.cli_set(base_path + ['derp', 'server', 'stun-port', stun_port])

        # server-url and exactly one of certificate / trusted-proxy are required
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_set(base_path + ['server-url', server_url])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_set(base_path + ['tls', 'certificate', pki_name])
        self.cli_set(base_path + ['tls', 'trusted-proxy', '127.0.0.1'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(base_path + ['tls', 'certificate'])

        # MagicDNS base domain must not swallow the server-url host
        self.cli_set(base_path + ['dns', 'base-domain', 'smoke.vyos.invalid'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(base_path + ['dns'])

        # Tailnet prefixes must stay inside the Tailscale ranges
        self.cli_set(base_path + ['prefix', 'ipv4', '10.0.0.0/8'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(base_path + ['prefix'])

        self.cli_set(base_path + ['policy', 'file', '/tmp/headscale-smoke-missing.hujson'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(base_path + ['policy'])

        # DERP region ids are limited to the private 900-999 range
        with self.assertRaises(ConfigSessionError):
            self.cli_set(base_path + ['derp', 'server', 'region-id', '1'])

        self.cli_commit()
        self.assert_healthy()

    def test_04_policy(self):
        self.base_config()
        self.cli_set(base_path + ['tls', 'trusted-proxy', '127.0.0.1'])
        self.cli_set(base_path + ['derp', 'server', 'stun-port', stun_port])
        self.cli_set(base_path + ['policy', 'file', policy_ok])
        out = self.cli_commit()
        self.assertNotIn('deny-all', out)
        self.assert_healthy()
        self.assertEqual(read(POLICY), policy_allow)
        pid = main_pid()

        # An invalid policy is rejected before it reaches the running server
        self.cli_set(base_path + ['policy', 'file', policy_bad])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_discard()
        self.assert_healthy()
        self.assertEqual(read(POLICY), policy_allow)
        self.assertEqual(main_pid(), pid)

        # Editing the file is not a config change; 'restart headscale' re-publishes it
        write(policy_ok, '{"acls": [\n')
        rc, out = rc_cmd(f'sudo {OP_SCRIPT} restart')
        self.assertNotEqual(rc, 0, out)
        self.assertEqual(read(POLICY), policy_allow)
        self.assert_healthy()
        write(policy_ok, policy_deny_all)
        self.op_mode(['restart', 'headscale'])
        self.assertEqual(read(POLICY), policy_deny_all)
        self.assert_healthy()
        write(policy_ok, policy_allow)

    def test_05_op_mode(self):
        self.base_config()
        self.cli_set(base_path + ['tls', 'trusted-proxy', '127.0.0.1'])
        self.cli_set(base_path + ['derp', 'server', 'stun-port', stun_port])
        self.cli_commit()
        self.assert_healthy()

        user = 'smoke-user'
        self.op_mode(['add', 'vpn', 'headscale', 'user', user])
        self.assertIn(user, self.op_mode(['show', 'vpn', 'headscale', 'users']))
        key = self.op_mode(['generate', 'vpn', 'headscale', 'preauth-key', 'user', user,
                            'expiration', '30m'])
        self.assertIn('Key:', key)
        self.assertIn('Health:     ok', self.op_mode(['show', 'vpn', 'headscale']))
        self.op_mode(['show', 'vpn', 'headscale', 'nodes'])
        self.op_mode(['delete', 'vpn', 'headscale', 'user', user])
        self.assertNotIn(user, self.op_mode(['show', 'vpn', 'headscale', 'users']))


if __name__ == '__main__':
    unittest.main(verbosity=2)
