import importlib.util
import json
import os
import re
import socket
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
SENTINEL = 'SENTINEL0123456789abcdef'


def load_module():
    vyos = types.ModuleType('vyos')
    vyos.__path__ = []
    vyos.ConfigError = type('ConfigError', (Exception,), {})
    sys.modules['vyos'] = vyos
    spec = importlib.util.spec_from_file_location('vyos.headscale', FILES / 'python/vyos/headscale.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def hs(tmp_path):
    saved = sys.modules.get('vyos')
    module = load_module()
    module.RUN_OWNER_UID = os.getuid()
    module.POLICY_ROOTS = (tmp_path,)
    yield module
    if saved is None:
        sys.modules.pop('vyos', None)
    else:
        sys.modules['vyos'] = saved


OWNER = (os.getuid(), os.getgid())


class FakeSystem:
    def __init__(self, masked=True, active=False, healthy=True, policy_ok=True):
        self.masked, self.active, self.healthy, self.policy_ok = masked, active, healthy, policy_ok
        self.calls = []

    def __call__(self, argv, check=True, timeout=60):
        self.calls.append(list(argv))
        rc, out = 0, ''
        if argv[0].endswith('systemctl'):
            verb = argv[1]
            if verb == 'is-active':
                rc = 0 if self.active else 3
            elif verb == 'is-enabled':
                out = 'masked\n' if self.masked else 'disabled\n'
            elif verb == 'mask':
                self.masked = True
            elif verb == 'unmask':
                self.masked = False
            elif verb == 'restart':
                self.active = True
            elif verb == 'stop':
                self.active = False
        elif 'health' in argv:
            ok = self.active and self.healthy
            rc, out = (0, '{"database_connectivity": true}') if ok else (1, '')
        elif argv[3:5] == ['policy', 'check']:
            rc = 0 if self.policy_ok else 1
        return subprocess.CompletedProcess(argv, rc, out, '' if rc == 0 else 'parse error')

    def verbs(self):
        return [call[1] if call[0].endswith('systemctl') else
                call[4] if call[3] == 'policy' else call[3] for call in self.calls]


def conf(**extra):
    base = {'server_url': 'https://hs.example.net', 'listen_address': '192.0.2.1',
            'port': '443', 'tls': {'trusted_proxy': ['192.0.2.10']},
            'prefix': {'ipv4': '100.64.0.0/10', 'ipv6': 'fd7a:115c:a1e0::/48'},
            'derp': {'server': {}}}
    base.update(extra)
    return base


def test_effective_applies_derp_defaults_only_when_server_is_present(hs):
    settings = hs.effective(conf())
    assert settings['derp_server'] and settings['derp_region_id'] == 999 and settings['stun_port'] == 3478
    assert settings['trusted_proxies'] == ['192.0.2.10'] and settings['port'] == 443
    remote = hs.effective(conf(derp={'map_url': 'https://derp.example.net/map.json'}))
    assert not remote['derp_server'] and remote['derp_map_urls'] == ['https://derp.example.net/map.json']
    assert hs.effective({}) is None


def test_validation_rejects_unsafe_or_unstartable_configs(hs, tmp_path):
    hs.validate(hs.effective(conf()))
    hs.validate(hs.effective(conf(tls={'certificate': 'hs'}, dns={
        'base_domain': 'tail.example.org', 'nameserver': ['192.0.2.53', '2001:db8::53']})))
    policy = tmp_path / 'policy.hujson'
    policy.write_text('{"acls": []}')
    hs.validate(hs.effective(conf(policy={'file': str(policy)})))
    bad = [
        ({'server_url': 'http://hs.example.net'}, 'https://'),
        ({'server_url': 'https://u:p@hs.example.net'}, 'credentials'),
        ({'server_url': 'https://hs.example.net/sub'}, 'path'),
        ({'listen_address': 'hs.example.net'}, 'IP address'),
        ({'listen_address': '0.0.0.0'}, 'unspecified'),
        ({'listen_address': '::'}, 'unspecified'),
        ({'tls': {}}, 'exactly one'),
        ({'tls': {'certificate': 'hs', 'trusted_proxy': ['192.0.2.10']}}, 'exactly one'),
        ({'tls': {'trusted_proxy': ['0.0.0.0/0']}}, '0.0.0.0/0'),
        ({'prefix': {'ipv4': '10.0.0.0/8'}}, '100.64.0.0/10'),
        ({'prefix': {'ipv6': 'fd00::/48'}}, 'fd7a:115c:a1e0::/48'),
        ({'dns': {'base_domain': 'example.net'}}, 'base-domain'),
        ({'dns': {'base_domain': 'hs.example.net'}}, 'base-domain'),
        ({'dns': {'nameserver': ['resolver']}}, 'nameserver'),
        ({'derp': {}}, 'empty DERP map'),
        ({'derp': {'map_url': 'http://derp.example.net'}}, 'map-url'),
        ({'derp': {'server': {'region_id': '1'}}}, 'region-id'),
        ({'policy': {'file': str(tmp_path / 'missing')}}, 'does not exist'),
        ({'policy': {'file': 'relative.hujson'}}, 'absolute'),
    ]
    for extra, message in bad:
        with pytest.raises(hs.ConfigError, match=message):
            hs.validate(hs.effective(conf(**extra)))
    with pytest.raises(hs.ConfigError, match='server-url is required'):
        hs.validate(hs.effective({k: v for k, v in conf().items() if k != 'server_url'}))
    hs.validate(hs.effective(conf(disable={}, server_url='http://x')))


def test_rendered_config_keeps_admin_local_and_state_persistent(hs, tmp_path):
    settings = hs.effective(conf(listen_address='2001:db8::1', dns={
        'base_domain': 'tail.example.org', 'nameserver': ['192.0.2.53']}))
    config = json.loads(hs.render_config(settings, tmp_path / 'run', Path('/config/headscale')))
    assert config['listen_addr'] == '[2001:db8::1]:443'
    assert config['metrics_listen_addr'] == '' and config['grpc_listen_addr'] == '127.0.0.1:50443'
    assert config['grpc_allow_insecure'] is False and config['disable_check_updates'] is True
    assert config['logtail'] == {'enabled': False}
    assert config['database']['sqlite'] == {'path': '/config/headscale/db.sqlite', 'write_ahead_log': True}
    assert config['noise']['private_key_path'] == '/config/headscale/noise_private.key'
    assert config['derp']['server']['verify_clients'] is True
    assert config['derp']['server']['stun_listen_addr'] == '[2001:db8::1]:3478'
    assert config['derp']['server']['private_key_path'] == '/config/headscale/derp_server_private.key'
    assert config['tls_cert_path'] == '' and config['trusted_proxies'] == ['192.0.2.10/32']
    assert config['policy'] == {'mode': 'file', 'path': str(tmp_path / 'run/policy.hujson')}
    assert config['dns']['magic_dns'] and config['dns']['override_local_dns']
    tls = json.loads(hs.render_config(hs.effective(conf(tls={'certificate': 'hs'})), tmp_path))
    assert tls['tls_cert_path'] == str(tmp_path / 'tls.crt') and tls['trusted_proxies'] == []
    assert tls['dns']['magic_dns'] is False and tls['dns']['override_local_dns'] is False


def apply(hs, tmp_path, system, settings, tls=None):
    return hs.apply(settings, tls, system, tmp_path / 'run', tmp_path / 'state', OWNER,
                    lambda run, run_dir: hs.health(run, run_dir))


def test_apply_starts_once_defaults_to_deny_all_and_is_idempotent(hs, tmp_path):
    system = FakeSystem()
    warnings = apply(hs, tmp_path, system, hs.effective(conf()))
    assert system.verbs().count('unmask') == 1 and system.verbs().count('restart') == 1
    run = tmp_path / 'run'
    assert (run / 'policy.hujson').read_text() == '{"acls": []}\n'
    assert 'deny-all' in warnings[0]
    assert stat.S_IMODE(run.stat().st_mode) == 0o750
    assert stat.S_IMODE((tmp_path / 'state').stat().st_mode) == 0o700
    for name in ('config.yaml', 'policy.hujson'):
        assert stat.S_IMODE((run / name).stat().st_mode) == 0o640
    assert not (run / 'tls.key').exists()

    system.calls.clear()
    apply(hs, tmp_path, system, hs.effective(conf()))
    assert not {'restart', 'reload', 'unmask', 'check'} & set(system.verbs())


def test_policy_change_is_checked_then_reloaded_without_restart(hs, tmp_path):
    system = FakeSystem()
    apply(hs, tmp_path, system, hs.effective(conf()))
    policy = tmp_path / 'p.hujson'
    policy.write_text('{"acls": [{"action": "accept", "src": ["*"], "dst": ["*:*"]}]}')
    settings = hs.effective(conf(policy={'file': str(policy)}))

    system.calls.clear()
    system.policy_ok = False
    with pytest.raises(hs.ConfigError, match='policy rejected'):
        apply(hs, tmp_path, system, settings)
    assert system.active and (tmp_path / 'run/policy.hujson').read_text() == '{"acls": []}\n'
    assert 'stop' not in system.verbs() and not list((tmp_path / 'run').glob('.policy-check.*'))

    system.calls.clear()
    system.policy_ok = True
    assert apply(hs, tmp_path, system, settings) == []
    assert system.verbs().index('check') < system.verbs().index('reload')
    assert 'restart' not in system.verbs()
    assert (tmp_path / 'run/policy.hujson').read_text() == policy.read_text()

    policy.write_text('{"acls": []}')
    assert hs.refresh_policy(settings, system, tmp_path / 'run', OWNER) is True
    assert hs.refresh_policy(settings, system, tmp_path / 'run', OWNER) is False
    policy.write_text(' \n')
    with pytest.raises(hs.ConfigError, match='allows all'):
        hs.refresh_policy(settings, system, tmp_path / 'run', OWNER)


def test_config_and_tls_changes_restart_and_tls_files_follow_mode(hs, tmp_path):
    system = FakeSystem()
    apply(hs, tmp_path, system, hs.effective(conf()))
    system.calls.clear()
    tls = {'cert': '-----BEGIN CERTIFICATE-----\nA\n', 'key': f'-----BEGIN PRIVATE KEY-----\n{SENTINEL}\n'}
    apply(hs, tmp_path, system, hs.effective(conf(tls={'certificate': 'hs'})), tls)
    assert system.verbs().count('restart') == 1
    key = tmp_path / 'run/tls.key'
    assert stat.S_IMODE(key.stat().st_mode) == 0o640 and SENTINEL in key.read_text()
    assert all(SENTINEL not in arg for call in system.calls for arg in call)

    system.calls.clear()
    tls['cert'] += 'renewed\n'
    apply(hs, tmp_path, system, hs.effective(conf(tls={'certificate': 'hs'})), tls)
    assert system.verbs().count('restart') == 1

    apply(hs, tmp_path, system, hs.effective(conf()))
    assert not key.exists() and not (tmp_path / 'run/tls.crt').exists()
    with pytest.raises(hs.ConfigError, match='material'):
        apply(hs, tmp_path, system, hs.effective(conf(tls={'certificate': 'hs'})))


def test_apply_failure_leaves_service_stopped_and_masked(hs, tmp_path):
    system = FakeSystem(healthy=False)
    with pytest.raises(hs.ConfigError, match='service stopped'):
        apply(hs, tmp_path, system, hs.effective(conf()))
    assert not system.active and system.masked
    assert not list((tmp_path / 'run').iterdir())


def test_disable_and_delete_stop_without_touching_state(hs, tmp_path):
    state = tmp_path / 'state'
    for settings in (hs.effective(conf(disable={})), None):
        system = FakeSystem()
        apply(hs, tmp_path, system, hs.effective(conf()))
        (state / 'db.sqlite').write_text('users')
        assert apply(hs, tmp_path, system, settings) == []
        assert system.verbs()[-2:] == ['is-enabled', 'mask'] and 'stop' in system.verbs()
        assert not list((tmp_path / 'run').iterdir())
        assert (state / 'db.sqlite').read_text() == 'users'


def test_state_ownership_is_repaired_by_numeric_id(hs, tmp_path, monkeypatch):
    state = tmp_path / 'state'
    (state / 'sub').mkdir(parents=True)
    (state / 'db.sqlite').write_text('x')
    os.symlink('/etc/passwd', state / 'link')
    seen = []
    monkeypatch.setattr(hs.os, 'fchown', lambda fd, uid, gid: seen.append(('fchown', fd)))
    monkeypatch.setattr(
        hs.os, 'chown',
        lambda path, uid, gid, *, dir_fd=None, follow_symlinks=True:
            seen.append(('chown', str(path), dir_fd is not None, follow_symlinks)),
    )
    hs.ensure_state_dir((OWNER[0] + 1, OWNER[1]), state)
    assert any(row[0] == 'fchown' for row in seen)
    chown_rows = [row for row in seen if row[0] == 'chown']
    assert {row[1] for row in chown_rows} == {'sub', 'db.sqlite', 'link'}
    assert all(has_fd and follow is False for _, _, has_fd, follow in chown_rows)


def test_policy_file_is_confined_to_config_root(hs, tmp_path):
    cfg = tmp_path / 'config'
    outside = tmp_path / 'outside'
    cfg.mkdir()
    outside.mkdir()
    hs.POLICY_ROOTS = (cfg,)

    good = cfg / 'policy.hujson'
    good.write_text('{"acls": []}\n')
    hs.validate(hs.effective(conf(policy={'file': str(good)})))
    assert hs.read_policy(hs.effective(conf(policy={'file': str(good)}))) == '{"acls": []}\n'

    secret = outside / 'secret.txt'
    secret.write_text('{"acls": []}\n')
    escape = cfg / 'escape.hujson'
    os.symlink(secret, escape)
    for sub in ('headscale', 'tailscale'):
        (cfg / sub).mkdir()
        (cfg / sub / 'p.hujson').write_text('{"acls": []}\n')

    for bad_path, msg in (
        (secret, 'reside under /config'),
        (escape, 'reside under /config'),
        (cfg / 'headscale/p.hujson', '/config/headscale'),
        (cfg / 'tailscale/p.hujson', '/config/tailscale'),
    ):
        s = hs.effective(conf(policy={'file': str(bad_path)}))
        with pytest.raises(hs.ConfigError, match=msg):
            hs.validate(s)
        with pytest.raises(hs.ConfigError, match=msg):
            hs.read_policy(s)


def test_summaries_never_copy_node_or_identity_keys(hs):
    node = {'id': 3, 'machine_key': f'mkey:{SENTINEL}', 'node_key': f'nodekey:{SENTINEL}',
            'disco_key': f'discokey:{SENTINEL}', 'ip_addresses': ['100.64.0.3'], 'name': 'laptop',
            'given_name': 'laptop-1', 'user': {'id': 1, 'name': 'alice', 'email': SENTINEL},
            'pre_auth_key': {'key': SENTINEL}, 'online': True,
            'last_seen': {'seconds': 1798396956}, 'approved_routes': ['10.0.0.0/24']}
    nodes = hs.summarize_nodes([node])
    assert SENTINEL not in json.dumps(nodes)
    assert nodes[0]['name'] == 'laptop-1' and nodes[0]['user'] == 'alice'
    assert nodes[0]['last_seen'] == '2026-12-27T18:42:36Z'
    users = hs.summarize_users([{'id': 1, 'name': 'alice', 'email': SENTINEL,
                                 'provider_id': SENTINEL, 'profile_pic_url': SENTINEL}])
    assert SENTINEL not in json.dumps(users)
    assert hs.summarize_nodes(None) == [] and hs.summarize_users(None) == []
    key = hs.summarize_preauth_key({'id': 1, 'key': 'hskey-auth-x', 'user': {'name': 'alice'}})
    assert key['key'] == 'hskey-auth-x' and key['reusable'] is False


def test_schema_drop_in_dependency_and_patch_contract(hs):
    source = (FILES / 'interface-definitions/vpn_headscale.xml.in').read_text()
    root = ElementTree.fromstring('\n'.join(
        line for line in source.splitlines() if not line.lstrip().startswith('#include')))
    node = root.find("./node[@name='vpn']/children/node[@name='headscale']")
    assert node.get('owner') == '${vyos_conf_scripts_dir}/vpn_headscale.py'
    # Must commit before vpn tailscale (901) so a local server exists first.
    assert int(node.find('properties/priority').text) <= 900
    defaults = {leaf.get('name'): leaf.findtext('defaultValue') for leaf in node.iter('leafNode')}
    assert defaults['port'] == hs.DEFAULTS['port']
    assert {defaults['ipv4'], defaults['ipv6']} == set(hs.DEFAULTS['prefix'].values())
    # Recursive defaults would materialize these even without 'derp server'.
    assert defaults['region-id'] is None and defaults['stun-port'] is None
    for include in ('generic-disable-node', 'listen-address-single', 'pki/certificate'):
        assert f'#include <include/{include}.xml.i>' in source

    drop_in = (FILES / 'src/etc/systemd/system/headscale.service.d/override.conf').read_text()
    config = hs.RUN_DIR / hs.CONFIG_NAME
    assert f'ConditionPathExists={config}' in drop_in
    assert f'ExecStart=\nExecStart={hs.HEADSCALE} -c {config} serve' in drop_in
    assert f'ReadWritePaths={hs.STATE_DIR}' in drop_in

    deps = json.loads((FILES / 'data/config-mode-dependencies/vyos-frontier.json').read_text())
    assert deps['pki']['headscale'] == ['vpn_headscale']
    patch = (ROOT / 'data/vyos-1x-090-pki-headscale-dependency.patch').read_text()
    assert "+        'path': ['vpn', 'headscale']," in patch

    op = (FILES / 'op-mode-definitions/vpn-headscale.xml.in').read_text()
    for action in ('show_status', 'show_users', 'show_nodes', 'restart', 'add_user', 'delete_user',
                   'add_node', 'delete_node', 'generate_preauth_key'):
        assert f'sudo ${{vyos_op_scripts_dir}}/headscale.py {action}' in op
    assert (FILES / 'src/op_mode/headscale.py').stat().st_mode & 0o111
    assert not (FILES / 'src/conf_mode/vpn_headscale.py').stat().st_mode & 0o111


def _free_port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.mark.skipif(not os.environ.get('HEADSCALE_BIN'), reason='HEADSCALE_BIN not set')
def test_rendered_config_runs_the_pinned_binary(hs, tmp_path):
    """HEADSCALE_BIN=<extracted 0.29.9 binary> runs the real server on loopback."""
    binary = os.environ['HEADSCALE_BIN']
    run_dir, state = tmp_path / 'run', tmp_path / 'state'
    run_dir.mkdir()
    state.mkdir(mode=0o700)
    hs.SOCKET = str(tmp_path / 'headscale.sock')
    hs.HEADSCALE = binary
    port = _free_port(socket.SOCK_STREAM)
    settings = hs.effective(conf(listen_address='127.0.0.1', port=str(port),
                                 derp={'server': {'stun_port': str(_free_port(socket.SOCK_DGRAM))}}))
    hs.validate(settings)
    (run_dir / 'config.yaml').write_text(hs.render_config(settings, run_dir, state))
    (run_dir / 'policy.hujson').write_text(hs.read_policy(settings))
    server = subprocess.Popen([binary, '-c', str(run_dir / 'config.yaml'), 'serve'],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        ready = hs.wait_ready(hs._run, run_dir, timeout=20)
        assert ready == {'database_connectivity': True}, (server.poll(), server.stdout.read() if server.poll() is not None else '')
        hs.check_policy('{"acls": []}', hs._run, run_dir, OWNER)
        with pytest.raises(hs.ConfigError, match='policy rejected'):
            hs.check_policy('{"acls": [', hs._run, run_dir, OWNER)
        assert hs.cli(['users', 'create', 'alice'], hs._run, run_dir)['name'] == 'alice'
        users = hs.summarize_users(hs.cli(['users', 'list'], hs._run, run_dir))
        assert [user['name'] for user in users] == ['alice']
        key = hs.summarize_preauth_key(hs.cli(
            ['preauthkeys', 'create', '--user', str(users[0]['id']), '--expiration', '1h'],
            hs._run, run_dir))
        assert key['key'].startswith('hskey-auth-') and not key['reusable']
        assert hs.summarize_nodes(hs.cli(['nodes', 'list'], hs._run, run_dir)) == []
        with pytest.raises(RuntimeError, match='not found'):
            hs.cli(['nodes', 'delete', '--identifier', '99', '--force'], hs._run, run_dir)
        assert {path.name for path in state.iterdir()} >= {
            'db.sqlite', 'noise_private.key', 'derp_server_private.key'}
    finally:
        server.terminate()
        server.wait(10)


@pytest.mark.skipif(not os.environ.get('HEADSCALE_BIN'), reason='HEADSCALE_BIN not set')
def test_pinned_binary_refuses_to_start_with_invalid_policy(hs, tmp_path):
    binary = os.environ['HEADSCALE_BIN']
    run_dir, state = tmp_path / 'run', tmp_path / 'state'
    run_dir.mkdir()
    state.mkdir(mode=0o700)
    hs.SOCKET = str(tmp_path / 'headscale.sock')
    settings = hs.effective(conf(listen_address='127.0.0.1', port=str(_free_port(socket.SOCK_STREAM)),
                                 derp={'server': {'stun_port': str(_free_port(socket.SOCK_DGRAM))}}))
    (run_dir / 'config.yaml').write_text(hs.render_config(settings, run_dir, state))
    (run_dir / 'policy.hujson').write_text('{"acls": [')
    result = subprocess.run([binary, '-c', str(run_dir / 'config.yaml'), 'serve'],
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode != 0 and 'policy' in (result.stdout + result.stderr).lower()


def test_smoketest_policy_files_are_where_the_router_accepts_them(hs):
    smoke = (FILES / 'smoketest/scripts/cli/test_vpn_headscale.py').read_text()
    paths = [Path(value) for value in re.findall(r"'(/[^']+\.hujson)'", smoke)]
    assert len(paths) == 3
    for path in paths:
        assert path.parent == Path('/config'), f'{path}: vpn headscale accepts policy files only under /config'


def test_validation_rejects_values_that_do_not_parse(hs):
    bad = [
        ({'server_url': 'https://hs.example.net:99999'}, 'invalid port'),
        ({'listen_address': ''}, 'listen-address is required'),
        ({'port': '70000'}, 'port must be between'),
        ({'tls': {'trusted_proxy': ['proxy']}}, 'trusted-proxy prefix'),
        ({'prefix': {'ipv4': '100.64.0.1/10'}}, 'Invalid Headscale prefix ipv4'),
        ({'dns': {'base_domain': 'not a name'}}, 'must be a DNS name'),
        ({'derp': {'server': {'stun_port': '0'}}}, 'stun-port'),
    ]
    for extra, message in bad:
        with pytest.raises(hs.ConfigError, match=message):
            hs.validate(hs.effective(conf(**extra)))


def test_policy_text_must_be_readable_bounded_and_not_empty(hs, tmp_path):
    policy = tmp_path / 'policy.hujson'
    settings = hs.effective(conf(policy={'file': str(policy)}))
    for data, message in ((b' \n', 'allows all traffic'), (b'\xff', 'Cannot read'),
                          (b'x' * (hs.POLICY_MAX_BYTES + 1), 'larger than 1 MiB')):
        policy.write_bytes(data)
        with pytest.raises(hs.ConfigError, match=message):
            hs.read_policy(settings)
    policy.unlink()
    policy.mkdir()
    with pytest.raises(hs.ConfigError, match='does not exist'):
        hs.read_policy(settings)
    # The size check may race with a growing file; the read itself is bounded too.
    policy.rmdir()
    policy.write_text('é' * hs.POLICY_MAX_BYTES)
    hs._resolve_policy_path = lambda *args, **kwargs: policy
    with pytest.raises(hs.ConfigError, match='larger than 1 MiB'):
        hs.read_policy(settings)


def test_tls_material_is_the_chain_and_the_wrapped_key(hs, monkeypatch):
    pki = types.ModuleType('vyos.pki')
    pki.load_certificate = lambda text: text
    pki.find_chain = lambda cert, cas: [cert, *sorted(cas)]
    pki.encode_certificate = lambda cert: f'PEM {cert}'
    pki.wrap_private_key = lambda key: f'KEY {key}'
    monkeypatch.setitem(sys.modules, 'vyos.pki', pki)
    settings = hs.effective(conf(tls={'certificate': 'hs'}))
    tree = {'certificate': {'hs': {'certificate': 'leaf', 'private': {'key': 'k'}}},
            'ca': {'root': {'certificate': 'root'}, 'empty': {}}}
    assert hs.tls_material(settings, tree) == {'cert': 'PEM leaf\nPEM root', 'key': 'KEY k\n'}
    assert hs.tls_material(hs.effective(conf()), tree) is None
    del tree['certificate']['hs']['private']['key']
    with pytest.raises(hs.ConfigError, match='material is missing'):
        hs.tls_material(settings, tree)


def test_filesystem_failures_leave_nothing_behind(hs, tmp_path, monkeypatch):
    def no_user(name):
        raise KeyError(name)
    monkeypatch.setattr(hs.pwd, 'getpwnam', no_user)
    with pytest.raises(hs.ConfigError, match='not installed'):
        hs.service_owner()
    (tmp_path / 'target').mkdir()
    (tmp_path / 'link').symlink_to(tmp_path / 'target')
    with pytest.raises(hs.ConfigError, match='must be a directory'):
        hs.ensure_state_dir(OWNER, tmp_path / 'link')

    def fail(*args):
        raise OSError('read-only')
    monkeypatch.setattr(hs.os, 'replace', fail)
    with pytest.raises(OSError, match='read-only'):
        hs._write_atomic(tmp_path / 'target/out', 'secret', 0o600, OWNER)
    assert not list((tmp_path / 'target').iterdir()), 'a failed write must remove its temporary file'


def test_health_waits_until_the_deadline(hs):
    replies = iter([(1, ''), (0, 'not json'), (0, '{"database_connectivity": false}')])

    def run(argv, check=True, timeout=60):
        rc, out = next(replies, (0, '{"database_connectivity": true}'))
        return subprocess.CompletedProcess(argv, rc, out, '')
    slept = []
    assert hs.wait_ready(run, sleep=slept.append, clock=lambda: 0) == {'database_connectivity': True}
    assert len(slept) == 3
    clock = iter([0, 1, 31])

    def down(argv, check=True, timeout=60):
        return subprocess.CompletedProcess(argv, 1, '', '')
    assert hs.wait_ready(down, timeout=30, sleep=slept.append, clock=lambda: next(clock)) is None


def test_cli_decodes_json_and_reports_the_server_error(hs, tmp_path):
    def reply(rc, out, err=''):
        return lambda argv, check=True, timeout=60: subprocess.CompletedProcess(argv, rc, out, err)
    assert hs.cli(['users', 'list'], run=reply(0, '[{"id": 1}]')) == [{'id': 1}]
    assert hs.cli(['users', 'list'], run=reply(0, '')) is None
    for run, message in ((reply(1, '{"error": "user exists"}'), 'user exists'),
                         (reply(1, 'not json', 'refused'), 'refused'),
                         (reply(1, ''), 'headscale users list failed')):
        with pytest.raises(RuntimeError, match=message):
            hs.cli(['users', 'list'], run=run)
