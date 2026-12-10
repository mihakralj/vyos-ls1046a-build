"""ASK/VPP per-port mutex: runs the vpp.py code that patch 031 adds.

iface_filter_eth() deletes 'offload' from the proposed config, so the mutex inputs
have to be recorded before it runs (T-OA-D3).
"""
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
PATCH = Path(__file__).resolve().parents[1] / 'data/vyos-1x-031-offload-ask-cli.patch'


def vpp_hunks():
    section = PATCH.read_text().split('diff --git a/src/conf_mode/vpp.py', 1)[1].split('\ndiff --git ', 1)[0]
    return re.split(r'^@@ .*$', section, flags=re.M)[1:]


def added(hunk):
    return '\n'.join(line[1:] for line in hunk.splitlines() if line.startswith('+'))


def test_mutex_inputs_are_recorded_before_offload_is_filtered_out():
    hunk = next(h for h in vpp_hunks() if "'offload'" in h or 'offload.ipv4' in h)
    assert 'iface_filter_eth(conf, iface)' in hunk, 'ASK state is read outside the filter loop'
    assert hunk.index("iface_config['ask_offload']") < hunk.index('iface_filter_eth(conf, iface)')


class Conf:
    def __init__(self, proposed=(), running=(), flowtables=None):
        self.proposed, self.running, self.flowtables = set(proposed), set(running), flowtables or {}

    def exists(self, path):
        return path[2] + ':' + path[-1] in self.proposed

    def exists_effective(self, path):
        return path[2] + ':' + path[-1] in self.running

    def list_nodes(self, path):
        return list(self.flowtables)

    def return_value(self, path):
        return self.flowtables[path[2]][0]

    def return_values(self, path):
        return self.flowtables[path[2]][1]


@pytest.mark.parametrize('conf, error', [
    (Conf(), None),
    (Conf(proposed=['eth3:ipv4']), 'ASK offload'),
    (Conf(proposed=['eth3:ipv6']), 'ASK offload'),
    (Conf(running=['eth3:ipv4']), 'ASK offload'),
    (Conf(proposed=['eth4:ipv4'], running=['eth4:ipv4']), None),
    (Conf(flowtables={'FT': ('hardware', ['eth3', 'eth4'])}), 'flowtable FT'),
    (Conf(flowtables={'FT': ('hardware', ['eth3.10'])}), 'flowtable FT'),
    (Conf(flowtables={'FT': ('hardware', ['eth4'])}), None),
    (Conf(flowtables={'FT': ('software', ['eth3'])}), None),
])
def test_vpp_is_refused_before_it_takes_the_port(conf, error):
    import textwrap
    record = next(h for h in vpp_hunks() if "iface_config['ask_offload']" in h and 'conf.' in h)
    check = next(h for h in vpp_hunks() if 'raise ConfigError(' in added(h))
    config = {'settings': {'interface': {'eth3': {}}}}
    scope = {'conf': conf, 'config': config, 'iface': 'eth3', 'ConfigError': ValueError,
             'iface_config': config['settings']['interface']['eth3']}
    exec(textwrap.dedent(added(record)), scope)
    if error is None:
        exec(textwrap.dedent(added(check)), scope)
    else:
        with pytest.raises(ValueError, match=error):
            exec(textwrap.dedent(added(check)), scope)
