import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import types
from pathlib import Path
from xml.etree import ElementTree

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'data/vyos-1x-files'
SENTINEL = 'tskey-auth-SENTINEL0123456789'


def load_module():
    vyos = types.ModuleType('vyos')
    vyos.__path__ = []
    vyos.ConfigError = type('ConfigError', (Exception,), {})
    sys.modules['vyos'] = vyos
    spec = importlib.util.spec_from_file_location('vyos.tailscale', FILES / 'python/vyos/tailscale.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def ts():
    saved = sys.modules.get('vyos')
    module = load_module()
    module.STATE_OWNER = (os.getuid(), os.getgid())
    yield module
    if saved is None:
        sys.modules.pop('vyos', None)
    else:
        sys.modules['vyos'] = saved


class FakeSystem:
    def __init__(self, masked=True, active=False, state='NeedsLogin', prefs=None):
        self.masked, self.active, self.state = masked, active, state
        self.prefs = prefs or {}
        self.calls = []

    def __call__(self, argv, check=True, timeout=60, input_text=None):
        self.calls.append(list(argv))
        rc, out = 0, ''
        if argv[0].endswith('nft'):
            if argv[1:] == ['-f', '-']:
                self.nft_table = input_text or ''
            elif argv[1:4] == ['list', 'table', 'inet']:
                out = getattr(self, 'nft_table', '')
                rc = 0 if out else 1
            elif argv[1:4] == ['delete', 'table', 'inet']:
                self.nft_table = ''
        elif argv[0].endswith('/ip'):
            if argv[1:4] == ['link', 'add', 'dev'] and hasattr(self, 'sys_net'):
                ifdir = self.sys_net / argv[4]
                ifdir.mkdir(parents=True, exist_ok=True)
                (ifdir / 'uevent').write_text('DEVTYPE=wireguard\n')
            elif argv[1:4] == ['link', 'set', 'dev'] and 'alias' in argv and hasattr(self, 'sys_net'):
                idx = argv.index('alias')
                (self.sys_net / argv[4] / 'ifalias').write_text(argv[idx + 1] + '\n')
            elif argv[1:4] == ['link', 'delete', 'dev'] and hasattr(self, 'sys_net'):
                ifdir = self.sys_net / argv[4]
                if ifdir.exists():
                    for child in ifdir.iterdir():
                        child.unlink()
                    ifdir.rmdir()
        elif argv[1:3] == ['is-active', '--quiet']:
            rc = 0 if self.active else 3
        elif argv[1] == 'is-enabled':
            out = 'masked\n' if self.masked else 'static\n'
        elif argv[1] == 'mask':
            self.masked = True
        elif argv[1] == 'unmask':
            self.masked = False
        elif argv[1] == 'restart':
            self.active = True
        elif argv[1] == 'stop':
            self.active = False
        elif argv[-2:] == ['status', '--json']:
            rc, out = (0, json.dumps({'BackendState': self.state})) if self.active else (1, '')
        elif argv[-2:] == ['debug', 'prefs']:
            out = json.dumps(self.prefs)
        return subprocess.CompletedProcess(argv, rc, out, '')

    def verbs(self):
        return [call[1] if call[0].endswith('systemctl') else call[2] for call in self.calls]


def settings(ts, **conf):
    return ts.effective({**ts.DEFAULTS, **conf})


def test_validation_accepts_defaults_and_rejects_out_of_scope_values(ts):
    base = settings(ts)
    assert base == {'disable': False, 'backend': 'userspace', 'wgfp': False,
                    'interface': 'tailscale0', 'port': 41641, 'hostname': '',
                    'login_server': '', 'tags': [], 'shields_up': False}
    ts.validate(base, wireguard_ports=['51820'])
    ts.validate(settings(ts, backend='kernel', dataplane={'wgfp': {'enable': {}}},
                         hostname='edge-1', login_server='https://hs.example.net:8443',
                         tag=['tag:router', 'tag:edge'], firewall={'shields_up': {}}))
    bad = [
        ({'backend': 'vpp'}, 'backend'),
        ({'backend': 'userspace', 'dataplane': {'wgfp': {'enable': {}}}}, 'backend kernel'),
        ({'interface': 'eth0'}, 'tailscaleN'),
        ({'hostname': 'a.b'}, 'DNS label'),
        ({'login_server': 'http://hs.example.net'}, 'https://'),
        ({'login_server': 'https://user:pw@hs.example.net'}, 'credentials'),
        ({'tag': ['router']}, 'tag:'),
    ]
    for conf, message in bad:
        with pytest.raises(ts.ConfigError, match=message):
            ts.validate(settings(ts, **conf))
    with pytest.raises(ts.ConfigError, match='WireGuard'):
        ts.validate(settings(ts, port='51820'), wireguard_ports=['51820'])
    with pytest.raises(ts.ConfigError, match='Headscale STUN'):
        ts.validate(settings(ts, port='3478'), headscale_stun_port=3478)
    ts.validate(settings(ts, disable={}, backend='vpp'))
    assert ts.effective({}) is None


def test_conf_mode_refuses_the_name_of_a_vrf(ts):
    spec = importlib.util.spec_from_file_location('vyos.headscale', FILES / 'python/vyos/headscale.py')
    hs_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hs_mod)

    class Conf:
        wg = {'wg0': {'port': '41641', 'disable': {}}, 'wg1': {'port': '51820'}}
        hs = {'derp': {'server': {'stun_port': '3478'}}}

        def exists(self, path):
            return path in (['vpn', 'tailscale'], ['vpn', 'headscale'])

        def get_config_dict(self, path, **kwargs):
            if path == ['vpn', 'tailscale']:
                return dict(ts.DEFAULTS)
            if path == ['interfaces', 'wireguard']:
                return self.wg
            if path == ['vpn', 'headscale']:
                return self.hs
            return {}

        def list_nodes(self, path):
            assert path == ['vrf', 'name']
            return ['blue', 'tailscale0']

    source = (FILES / 'src/conf_mode/vpn_tailscale.py').read_text()
    body = source[source.index('BASE ='):source.index('def generate(')]
    names = {'tailscale': ts, 'headscale': hs_mod}
    exec(body, names)  # noqa: S102
    config = names['get_config'](Conf())
    assert config['wireguard_ports'] == ['51820']
    assert config['headscale_stun_port'] == 3478
    with pytest.raises(ts.ConfigError, match='already configured'):
        names['verify'](config)
    config['vrfs'].remove('tailscale0')
    names['verify'](config)
    config['settings']['port'] = 3478
    with pytest.raises(ts.ConfigError, match='Headscale STUN'):
        names['verify'](config)


def test_apply_unmasks_starts_once_and_is_idempotent(ts, tmp_path):
    system = FakeSystem()
    env, state = tmp_path / 'run/tailscaled.env', tmp_path / 'config/tailscale'
    wait = lambda run: ts.status(run)
    warnings = ts.apply(settings(ts, hostname='edge1'), system, env, state, wait)
    assert system.verbs().count('unmask') == 1 and system.verbs().count('restart') == 1
    assert env.read_text() == 'PORT=41641\nTUN=tailscale0\n'
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    set_call = next(call for call in system.calls if 'set' in call)
    for flag in ('--hostname=edge1', '--shields-up=false', '--accept-dns=false',
                 '--accept-routes=false', '--auto-update=false', '--ssh=false'):
        assert flag in set_call
    assert warnings == ["Tailscale needs login: run 'connect tailscale'"]

    system.calls.clear()
    ts.apply(settings(ts, hostname='edge2'), system, env, state, wait)
    assert 'restart' not in system.verbs() and 'unmask' not in system.verbs()
    assert '--hostname=edge2' in next(call for call in system.calls if 'set' in call)

    system.calls.clear()
    ts.apply(settings(ts, port='41642'), system, env, state, wait)
    assert system.verbs().count('restart') == 1
    assert env.read_text() == 'PORT=41642\nTUN=tailscale0\n'


def test_apply_failure_leaves_service_stopped_and_masked(ts, tmp_path):
    system = FakeSystem()
    env = tmp_path / 'run/tailscaled.env'
    with pytest.raises(ts.ConfigError, match='service stopped'):
        ts.apply(settings(ts), system, env, tmp_path / 'state', lambda run: None)
    assert not system.active and system.masked and not env.exists()


def test_disable_and_delete_stop_without_touching_identity(ts, tmp_path):
    env, state = tmp_path / 'run/tailscaled.env', tmp_path / 'state'
    state.mkdir()
    (state / 'tailscaled.state').write_text('identity')
    for config in (settings(ts, disable={}), None):
        system = FakeSystem(masked=False, active=True)
        env.parent.mkdir(exist_ok=True)
        env.write_text('PORT=41641\nTUN=tailscale0\n')
        assert ts.apply(config, system, env, state) == []
        assert system.verbs()[-2:] == ['is-enabled', 'mask'] and 'stop' in system.verbs()
        assert not env.exists() and (state / 'tailscaled.state').read_text() == 'identity'


def test_login_server_and_tag_changes_require_reauthentication(ts, tmp_path):
    system = FakeSystem(state='Running', prefs={'ControlURL': '', 'AdvertiseTags': None})
    wait = lambda run: ts.status(run)
    changed = settings(ts, login_server='https://hs.example.net', tag=['tag:router'])
    warnings = ts.apply(changed, system, tmp_path / 'env', tmp_path / 'state', wait)
    assert warnings == [
        "Changed login-server, tag takes effect after 'disconnect tailscale' and 'connect tailscale'"]
    system.prefs = {'ControlURL': 'https://hs.example.net', 'AdvertiseTags': ['tag:router']}
    assert ts.apply(changed, system, tmp_path / 'env', tmp_path / 'state', wait) == []


def test_auth_key_only_reaches_tailscale_through_private_file(ts, tmp_path):
    seen = []

    def interactive(argv, check, stdin):
        key_arg = next(arg for arg in argv if arg.startswith('--auth-key=file:'))
        path = Path(key_arg.split(':', 1)[1])
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and path.read_text() == SENTINEL
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    system = FakeSystem(masked=False, active=True)
    config = settings(ts, hostname='edge1', login_server='https://hs.example.net', tag=['tag:router'])
    assert ts.login(config, f' {SENTINEL}\n', system, tmp_path, interactive) == 0
    argv = seen[0]
    assert all(SENTINEL not in arg for arg in [*argv, *(arg for call in system.calls for arg in call)])
    for flag in ('--login-server=https://hs.example.net', '--advertise-tags=tag:router',
                 '--hostname=edge1', '--accept-dns=false', '--accept-routes=false'):
        assert flag in argv
    assert 'set' in system.calls[-1] and '--auto-update=false' in system.calls[-1]
    assert list(tmp_path.iterdir()) == []

    def failing(argv, check, stdin):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        ts.login(config, SENTINEL, system, tmp_path, failing)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(ValueError):
        ts.login(config, 'two tokens', system, tmp_path, failing)
    assert list(tmp_path.iterdir()) == []


def test_status_summary_is_allow_listed(ts):
    peer = {'HostName': 'laptop', 'DNSName': 'laptop.tail.ts.net.', 'OS': 'linux',
            'TailscaleIPs': ['100.64.0.2'], 'Online': True, 'Active': True,
            'CurAddr': '198.51.100.7:41641', 'Relay': 'fra', 'RxBytes': 10, 'TxBytes': 20,
            'PublicKey': f'nodekey:{SENTINEL}', 'Addrs': [SENTINEL]}
    status = {'Version': '1.106.6', 'BackendState': 'Running', 'TUN': True,
              'AuthURL': f'https://login.example/{SENTINEL}', 'TailscaleIPs': ['100.64.0.1'],
              'Self': {'HostName': 'edge1', 'DNSName': 'edge1.tail.ts.net.',
                       'PublicKey': f'nodekey:{SENTINEL}'},
              'User': {'1': {'LoginName': SENTINEL}}, 'CurrentTailnet': {'Name': 'example.org'},
              'Health': [], 'Peer': {f'nodekey:{SENTINEL}': peer}}
    summary = ts.summarize(status)
    assert SENTINEL not in json.dumps(summary) and '198.51.100.7' not in json.dumps(summary)
    assert summary['peers'][0]['connection'] == 'direct'
    assert summary['addresses'] == ['100.64.0.1'] and summary['tailnet'] == 'example.org'
    assert ts.summarize(None) == {'state': 'unavailable'}


def test_schema_drop_in_and_support_bundle_contract(ts):
    source = (FILES / 'interface-definitions/vpn_tailscale.xml.in').read_text()
    root = ElementTree.fromstring('\n'.join(
        line for line in source.splitlines() if not line.lstrip().startswith('#include')))
    node = root.find("./node[@name='vpn']/children/node[@name='tailscale']")
    assert node.get('owner') == '${vyos_conf_scripts_dir}/vpn_tailscale.py'
    assert node.find('properties/priority').text == '901'
    leaves = {leaf.get('name') for leaf in node.find('children').iter('leafNode')}
    assert leaves == {'backend', 'enable', 'interface', 'port', 'hostname', 'login-server', 'tag', 'shields-up'}
    assert '#include <include/generic-disable-node.xml.i>' in source
    defaults = {leaf.get('name'): leaf.findtext('defaultValue')
                for leaf in node.find('children').findall('leafNode')}
    assert {key: defaults[key] for key in ts.DEFAULTS} == ts.DEFAULTS

    drop_in = (FILES / 'src/etc/systemd/system/tailscaled.service.d/override.conf').read_text()
    assert f'ConditionPathExists={ts.ENV_FILE}' in drop_in
    assert f'EnvironmentFile={ts.ENV_FILE}' in drop_in
    assert f'--statedir={ts.STATE_DIR} --socket={ts.SOCKET} --port=${{PORT}} --tun=${{TUN}}' in drop_in
    assert 'ExecStopPost=/usr/sbin/tailscaled --cleanup --tun=${TUN}' in drop_in

    op = (FILES / 'op-mode-definitions/vpn-tailscale.xml.in').read_text()
    assert '<command>${vyos_op_scripts_dir}/tailscale.py show_status</command>' in op
    for action in ('restart', 'execute_login', 'execute_logout'):
        assert f'sudo ${{vyos_op_scripts_dir}}/tailscale.py {action}' in op
    assert (FILES / 'src/op_mode/tailscale.py').stat().st_mode & 0o111
    # vyos-1x `make check_scripts_not_executable` rejects executable conf_mode scripts
    assert not (FILES / 'src/conf_mode/vpn_tailscale.py').stat().st_mode & 0o111

    patch = (ROOT / 'data/vyos-1x-089-tech-support-skip-vpn-keys.patch').read_text()
    assert "'opt/vyatta/etc/config/tailscale', 'opt/vyatta/etc/config/headscale'" in patch
    for secret_path in ('run/vyos-headscale/tls.key', 'run/http-api-state', 'run/tailscale',
                        'var/lib/tailscale', 'var/lib/headscale'):
        assert f"'{secret_path}'" in patch


def test_validation_rejects_an_out_of_range_port_and_accepts_one_tag(ts):
    with pytest.raises(ts.ConfigError, match='between 1 and 65535'):
        ts.validate(settings(ts, port='0'))
    assert settings(ts, tag='tag:router')['tags'] == ['tag:router']


def test_state_directory_must_be_a_real_directory(ts, tmp_path, monkeypatch):
    (tmp_path / 'target').mkdir(mode=0o755)
    (tmp_path / 'link').symlink_to(tmp_path / 'target')
    with pytest.raises(ts.ConfigError, match='must be a directory'):
        ts.ensure_state_dir(tmp_path / 'link')
    owners = []
    monkeypatch.setattr(ts, 'STATE_OWNER', (os.getuid() + 1, os.getgid()))
    monkeypatch.setattr(ts.os, 'fchown', lambda fd, uid, gid: owners.append((uid, gid)))
    ts.ensure_state_dir(tmp_path / 'target')
    assert owners == [ts.STATE_OWNER]
    assert stat.S_IMODE((tmp_path / 'target').stat().st_mode) == 0o700


def test_failed_write_removes_its_temporary_file(ts, tmp_path, monkeypatch):
    def fail(*args):
        raise OSError('read-only')
    monkeypatch.setattr(ts.os, 'replace', fail)
    with pytest.raises(OSError, match='read-only'):
        ts._write_atomic(tmp_path / 'env', 'PORT=1')
    assert not list(tmp_path.iterdir())


def test_status_and_prefs_tolerate_a_stopped_or_garbled_daemon(ts):
    def reply(rc, out):
        return lambda argv, check=True, timeout=60: subprocess.CompletedProcess(argv, rc, out, '')
    for query in (ts.status, ts.prefs):
        assert query(reply(1, '')) is None
        assert query(reply(0, 'not json')) is None
        assert query(reply(0, '{"a": 1}')) == {'a': 1}


def test_wait_ready_gives_up_at_the_deadline(ts):
    slept, clock = [], iter([0, 1, 31])

    def run(argv, check=True, timeout=60):
        return subprocess.CompletedProcess(argv, 0, '{"BackendState": "NoState"}', '')
    assert ts.wait_ready(run, timeout=30, sleep=slept.append, clock=lambda: next(clock)) is None
    assert slept == [0.5]
    system = FakeSystem(active=True, state='Running')
    assert ts.wait_ready(system)['BackendState'] == 'Running'


def test_kernel_backend_fences_before_link_and_handles_transitions(ts, tmp_path):
    system = FakeSystem()
    sys_net = tmp_path / 'sys_net'
    sys_net.mkdir()
    system.sys_net = sys_net
    wgfp_param = tmp_path / 'wgfp_peer'
    wgfp_param.write_text('on stopping=0 sealed=0 dev=wg0\n')
    wg0_dir = sys_net / 'wg0'
    wg0_dir.mkdir()
    (wg0_dir / 'uevent').write_text('DEVTYPE=wireguard\n')
    static_state = tmp_path / 'static.json'
    static_state.write_text('{"interfaces": ["wg0"]}')

    class SysfsHook:
        def __init__(self):
            self.cur = 'on stopping=0 sealed=0 dev=wg0'
            self.writes = []

        def exists(self, p):
            p = str(p)
            if p == str(wgfp_param):
                return True
            if p.endswith('wgfp_peer_lease'):
                return False
            return Path(p).exists()

        def open(self, p, mode='r', encoding=None):
            import io
            if 'w' in mode:
                outer = self

                class Writer(io.StringIO):
                    def close(self):
                        val = self.getvalue().strip()
                        outer.writes.append(val)
                        outer.cur = 'off' if val == 'off' else f'on stopping=0 sealed=0 dev={val}'
                        super().close()
                return Writer()
            return io.StringIO(self.cur)

    hook = SysfsHook()
    wgfp_kw = {
        'param_path': str(wgfp_param),
        'lease_path': str(tmp_path / 'wgfp_peer_lease'),
        'static_state_file': static_state,
        'exists': hook.exists,
        'opener': hook.open,
    }
    env, state = tmp_path / 'run/tailscaled.env', tmp_path / 'config/tailscale'
    wait = lambda run: ts.status(run)

    # 1. Kernel backend + opt-in WGFP fences inet ts_acl BEFORE creating tailscale0,
    # binds wg0 + tailscale0, and warns on hold-offs.
    warnings = ts.apply(
        settings(ts, backend='kernel', dataplane={'wgfp': {'enable': {}}}),
        system, env, state, wait, sys_net=str(sys_net),
        ethernet_conf={'eth1': {'mtu': '9000'}}, vrfs=['blue'], xfrm_active=True,
        wgfp_kwargs=wgfp_kw,
    )
    assert env.read_text() == 'PORT=41641\nTUN=wgkernel:tailscale0\n'
    nft_idx = next(i for i, c in enumerate(system.calls) if c[0].endswith('nft'))
    ip_add_idx = next(i for i, c in enumerate(system.calls) if c[:4] == ['/sbin/ip', 'link', 'add', 'dev'])
    restart_idx = next(i for i, c in enumerate(system.calls) if c[:2] == ['/usr/bin/systemctl', 'restart'])
    assert nft_idx < ip_add_idx < restart_idx
    assert (sys_net / 'tailscale0/ifalias').read_text().strip() == 'vyos-tailscale'
    assert hook.writes == ['wg0 tailscale0']
    assert any('VRF present' in w for w in warnings)
    assert any('XFRM' in w for w in warnings)
    assert any('3300' in w for w in warnings)

    # 2. Preference change in kernel mode neither recreates link nor rebinds static wg0.
    hook.writes.clear()
    ts.apply(
        settings(ts, backend='kernel', hostname='edge2', dataplane={'wgfp': {'enable': {}}}),
        system, env, state, wait, sys_net=str(sys_net), wgfp_kwargs=wgfp_kw,
    )
    assert hook.writes == []

    # 3. Switching kernel -> userspace unbinds tailscale0 (keeping wg0!), deletes
    # the wireguard link, and switches TUN back to tailscale0.
    ts.apply(settings(ts, backend='userspace'), system, env, state, wait,
             sys_net=str(sys_net), wgfp_kwargs=wgfp_kw)
    assert hook.writes == ['wg0']
    assert not (sys_net / 'tailscale0').exists()
    assert env.read_text() == 'PORT=41641\nTUN=tailscale0\n'

    # 4. Foreign unguarded wireguard link is rejected fail-closed.
    foreign = sys_net / 'tailscale0'
    foreign.mkdir()
    (foreign / 'uevent').write_text('DEVTYPE=wireguard\n')
    (foreign / 'ifalias').write_text('manual-foreign\n')
    with pytest.raises(ts.ConfigError, match='not owned by VyOS'):
        ts.apply(settings(ts, backend='kernel'), system, env, state, wait,
                 sys_net=str(sys_net), wgfp_kwargs=wgfp_kw)
    shutil.rmtree(foreign)

    # 5. Kernel interface rename (tailscale0 -> tailscale1) with missing link_marker
    # recovers prev_klink from env_file, unbinds & deletes tailscale0, and creates tailscale1.
    link_marker = tmp_path / 'run/kernel-link'
    ts.apply(
        settings(ts, backend='kernel', interface='tailscale0', dataplane={'wgfp': {'enable': {}}}),
        system, env, state, wait, link_marker=link_marker, sys_net=str(sys_net), wgfp_kwargs=wgfp_kw,
    )
    link_marker.unlink()
    ts.apply(
        settings(ts, backend='kernel', interface='tailscale1', dataplane={'wgfp': {'enable': {}}}),
        system, env, state, wait, link_marker=link_marker, sys_net=str(sys_net), wgfp_kwargs=wgfp_kw,
    )
    assert not (sys_net / 'tailscale0').exists()
    assert (sys_net / 'tailscale1').exists()
    assert hook.writes[-1] == 'wg0 tailscale1'

    # 6. Stuck stopping=1 on static wg0 does NOT block stopping/disabling Tailscale when
    # tailscale1 is unbound, and even if tailscale1 IS stuck bound, stop() still stops & masks
    # tailscaled.service and removes tailscaled.env.
    hook.cur = 'on stopping=1 sealed=0 dev=wg0 tailscale1'
    with pytest.raises(ts.ConfigError, match='teardown is incomplete'):
        ts.stop(system, env, link_marker=link_marker, sys_net=str(sys_net), wgfp_kwargs=wgfp_kw)
    assert not env.exists()
    assert system.masked is True and system.active is False
