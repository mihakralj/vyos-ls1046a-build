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
import stat
import unittest

from base_vyostest_shim import VyOSUnitTestSHIM
from vyos.configsession import ConfigSessionError
from vyos.utils.network import interface_exists
from vyos.utils.process import rc_cmd

base_path = ['vpn', 'tailscale']
wg_path = ['interfaces', 'wireguard', 'wg97']

UNIT = 'tailscaled.service'
SOCKET = '/run/tailscale/tailscaled.sock'
ENV_FILE = '/run/vyos-tailscale/tailscaled.env'
STATE_DIR = '/config/tailscale'


def systemctl(args):
    return rc_cmd(f'systemctl {args} {UNIT}')


def unit_active():
    return systemctl('is-active --quiet')[0] == 0


def unit_masked():
    return systemctl('is-enabled')[1].strip().startswith('masked')


def tailscale_json(*args):
    rc, out = rc_cmd(f'tailscale --socket={SOCKET} ' + ' '.join(args))
    if rc != 0:
        raise AssertionError(out)
    return json.loads(out)


def tailscaled_udp_ports():
    ports = set()
    for line in rc_cmd('ss -Huanp')[1].splitlines():
        fields = line.split()
        if len(fields) >= 4 and '"tailscaled"' in line:
            ports.add(fields[3].rsplit(':', 1)[1])
    return ports


class TestVPNTailscale(VyOSUnitTestSHIM.TestCase):
    @classmethod
    def setUpClass(cls):
        super(TestVPNTailscale, cls).setUpClass()
        # ensure we can also run this test on a live system
        cls.cli_delete(cls, base_path)
        cls.cli_delete(cls, wg_path)

    @classmethod
    def tearDownClass(cls):
        cls.cli_delete(cls, base_path)
        cls.cli_delete(cls, wg_path)
        super(TestVPNTailscale, cls).tearDownClass()

    def tearDown(self):
        self.cli_delete(base_path)
        self.cli_delete(wg_path)
        self.cli_commit()
        # Deleting the service returns the shipped inert state but keeps identity
        self.assertFalse(unit_active())
        self.assertTrue(unit_masked())
        self.assertFalse(os.path.exists(ENV_FILE))
        self.assertFalse(interface_exists('tailscale0'))
        self.assertTrue(os.path.isdir(STATE_DIR))
        self.assertEqual(tailscaled_udp_ports(), set())
        super().tearDown()

    def assert_running(self, port='41641', interface='tailscale0'):
        self.assertTrue(unit_active())
        self.assertFalse(unit_masked())
        with open(ENV_FILE, encoding='utf-8') as handle:
            self.assertEqual(handle.read(), f'PORT={port}\nTUN={interface}\n')
        self.assertTrue(interface_exists(interface))
        self.assertIn(port, tailscaled_udp_ports())
        info = os.stat(STATE_DIR)
        self.assertEqual((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)), (0, 0, 0o700))

    def test_01_needs_login(self):
        self.cli_set(base_path + ['hostname', 'smoke-router'])
        self.cli_set(base_path + ['firewall', 'shields-up'])
        out = self.cli_commit()
        # Nothing is enrolled until the operator runs 'connect tailscale'
        self.assertIn('connect tailscale', out)
        self.assert_running()

        status = tailscale_json('status', '--json')
        self.assertIn(status['BackendState'], ('NeedsLogin', 'NeedsMachineAuth', 'Stopped'))
        prefs = tailscale_json('debug', 'prefs')
        self.assertEqual(prefs['Hostname'], 'smoke-router')
        self.assertTrue(prefs['ShieldsUp'])
        for key in ('CorpDNS', 'RouteAll', 'RunSSH', 'RunWebClient'):
            self.assertFalse(prefs[key], key)

        self.op_mode(['show', 'vpn', 'tailscale'])

        # Disable stops the daemon and keeps identity
        self.cli_set(base_path + ['disable'])
        self.cli_commit()
        self.assertFalse(unit_active())
        self.assertTrue(unit_masked())
        self.assertFalse(interface_exists('tailscale0'))
        self.cli_delete(base_path + ['disable'])
        self.cli_commit()
        self.assert_running()

    def test_02_port_and_interface(self):
        self.cli_set(base_path)
        self.cli_commit()
        self.assert_running()

        self.cli_set(base_path + ['port', '41642'])
        self.cli_set(base_path + ['interface', 'tailscale7'])
        self.cli_commit()
        self.assert_running('41642', 'tailscale7')
        self.assertFalse(interface_exists('tailscale0'))
        self.assertNotIn('41641', tailscaled_udp_ports())

        self.cli_delete(base_path + ['port'])
        self.cli_delete(base_path + ['interface'])
        self.cli_commit()
        self.assert_running()
        self.assertFalse(interface_exists('tailscale7'))

    def test_03_verify(self):
        # Malformed values are rejected by the CLI before commit
        for path, value in ((['login-server'], 'http://hs.smoke.vyos.invalid'),
                            (['login-server'], 'https://user:pass@hs.smoke.vyos.invalid'),
                            (['tag'], 'router'),
                            (['hostname'], 'smoke.router'),
                            (['interface'], 'wg0'),
                            (['port'], '0')):
            with self.assertRaises(ConfigSessionError):
                self.cli_set(base_path + path, value)

        # WGFP dataplane opt-in must be rejected while backend is userspace
        self.cli_set(base_path + ['dataplane', 'wgfp', 'enable'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_delete(base_path + ['dataplane'])

        # The tailscaled UDP port must not collide with a WireGuard interface
        self.cli_set(base_path + ['login-server', 'https://hs.smoke.vyos.invalid'])
        self.cli_set(base_path + ['tag', 'tag:router'])
        rc, key = rc_cmd('wg genkey')
        self.assertEqual(rc, 0, key)
        self.cli_set(wg_path + ['address', '192.0.2.97/32'])
        self.cli_set(wg_path + ['private-key', key.strip()])
        self.cli_set(wg_path + ['port', '41641'])
        with self.assertRaises(ConfigSessionError):
            self.cli_commit()
        self.cli_set(wg_path + ['port', '41697'])
        self.cli_commit()
        # login-server and tags only reach tailscaled at 'connect tailscale'
        self.assert_running()


if __name__ == '__main__':
    unittest.main(verbosity=2)
