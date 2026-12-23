#!/usr/bin/env python3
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
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

import json
import os
import subprocess
import unittest

from base_vyostest_shim import VyOSUnitTestSHIM

from vyos.configquery import ConfigTreeQuery
from vyos.frontier_capability import validate_capability_document

base_path = ['show', 'system', 'acceleration']
CAAM_PROBE = '/usr/local/bin/caam-check'


class TestOPModeShowSystemAcceleration(VyOSUnitTestSHIM.TestCase):
    def _document(self):
        return json.loads(self.op_mode(base_path + ['json']))

    def test_json_is_valid_capability_document(self):
        doc = self._document()
        self.assertEqual(validate_capability_document(doc), [])
        self.assertEqual(doc['schema_version'], 1)

    def test_summary_and_capabilities_render(self):
        backend = self._document()['backend']['id']
        self.assertIn(f'Backend:        {backend}', self.op_mode(base_path))
        self.assertTrue(
            self.op_mode(base_path + ['capabilities']).startswith(f'Backend: {backend} ')
        )

    def test_caam_unavailable_disables_ipsec(self):
        if not os.access(CAAM_PROBE, os.X_OK):
            self.skipTest('caam-check is not installed')
        caam = json.loads(subprocess.run(
            [CAAM_PROBE, '--capability-json'], capture_output=True, text=True,
            timeout=10, check=True, cwd='/').stdout)
        if caam['available']:
            self.skipTest('CAAM is available')
        for port in self._document()['ports']:
            if port['owner'] in ('fdo-dpaa1', 'kernel-sw'):
                self.assertEqual(port['features']['ipsec_esp'], 'unsupported')

    def test_vpp_interfaces_owned_by_vpp(self):
        ifaces = ConfigTreeQuery().list_nodes(['vpp', 'settings', 'interface'])
        if not ifaces:
            self.skipTest('no VPP interfaces configured')
        ports = {port['ifname']: port for port in self._document()['ports']}
        for ifname in ifaces:
            self.assertIn(ifname, ports)
            self.assertTrue(ports[ifname]['owner'].startswith('vpp-'))


if __name__ == '__main__':
    unittest.main(verbosity=2, failfast=VyOSUnitTestSHIM.TestCase.debug_on())
