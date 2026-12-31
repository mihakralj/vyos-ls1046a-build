"""The Headscale and Tailscale operational and configuration commands, with the services faked."""
import importlib.util
import json
import subprocess
import sys
import types
from types import SimpleNamespace
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
FILES = Path(__file__).resolve().parents[1] / "data/vyos-1x-files"
ERRORS = ("UnconfiguredSubsystem", "DataUnavailable", "UnsupportedOperation", "IncorrectValue", "InternalError")
AUTH_ID = "hskey-authreq-" + "a" * 24
HEADSCALE_CONF = {
    "server_url": "https://hs.example.net", "listen_address": "192.0.2.1",
    "tls": {"trusted_proxy": ["192.0.2.10"]}, "derp": {"server": {}},
}


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, FILES / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Box(types.SimpleNamespace):
    """The loaded commands plus the configuration and process results they see."""

    def command(self, kind, name):
        return load(f"{kind}_{name}", f"src/{kind}/{name}.py")


class Config:
    def __init__(self, tree):
        self.tree = tree

    def _node(self, path):
        node = self.tree
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        return node

    def exists(self, path):
        return self._node(path) is not None

    def get_config_dict(self, path, **_kwargs):
        return self._node(path) or {}

    def list_nodes(self, path):
        return list(self._node(path) or {})


@pytest.fixture
def box(monkeypatch):
    """Stand-in vyos package around the real vyos.headscale and vyos.tailscale."""
    state = Box(tree={}, warnings=[], ports_free=True, ours=False, pki=[])
    modules = {name: types.ModuleType(name) for name in (
        "vyos", "vyos.opmode", "vyos.base", "vyos.config", "vyos.configquery",
        "vyos.configverify", "vyos.utils", "vyos.utils.network")}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    vyos = modules["vyos"]
    vyos.__path__ = []
    vyos.ConfigError = type("ConfigError", (Exception,), {})
    vyos.airbag = types.SimpleNamespace(enable=lambda: None)
    vyos.opmode = modules["vyos.opmode"]
    vyos.opmode.Error = type("Error", (Exception,), {})
    for name in ERRORS:
        setattr(vyos.opmode, name, type(name, (vyos.opmode.Error,), {}))
    modules["vyos.base"].Warning = state.warnings.append
    modules["vyos.config"].Config = lambda: Config(state.tree)
    modules["vyos.configquery"].ConfigTreeQuery = lambda: Config(state.tree)
    modules["vyos.configverify"].verify_pki_certificate = \
        lambda config, name, **kwargs: state.pki.append((name, kwargs))
    modules["vyos.utils.network"].check_port_availability = lambda *args: state.ports_free
    modules["vyos.utils.network"].is_listen_port_bind_service = lambda *args, **kwargs: state.ours
    for name in ("headscale", "tailscale"):
        module = load(f"vyos.{name}", f"python/vyos/{name}.py")
        monkeypatch.setitem(sys.modules, f"vyos.{name}", module)
        setattr(vyos, name, module)
        setattr(state, name, module)
    state.opmode, state.ConfigError = vyos.opmode, vyos.ConfigError
    return state


def done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


# Headscale operational commands

USERS = [{"id": "2", "name": "bob"}, {"id": "1", "name": "alice", "created_at": {"seconds": 86400}}]
NODES = [
    {"id": "7", "given_name": "laptop", "user": {"name": "alice"}, "ip_addresses": ["100.64.0.1"],
     "online": True, "approved_routes": ["192.0.2.0/24"], "node_key": "SECRET"},
    {"id": "8", "name": "phone", "last_seen": {"seconds": 86400}},
]


@pytest.fixture
def headscale(box, monkeypatch):
    box.tree = {"vpn": {"headscale": dict(HEADSCALE_CONF)}}
    box.calls = []
    box.replies = {("users", "list"): USERS, ("nodes", "list"): NODES}

    def cli(args):
        box.calls.append(args)
        reply = box.replies.get(tuple(args[:2]))
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(box.headscale, "cli", cli)
    monkeypatch.setattr(box.headscale, "health", lambda: {"database_connectivity": True})
    box.op = box.command("op_mode", "headscale")
    monkeypatch.setattr(box.op.subprocess, "run", lambda argv, **kwargs: done('{"version": "v0.29.2"}'))
    return box


def test_headscale_status_counts_users_and_nodes(headscale, monkeypatch):
    assert headscale.op.show_status(raw=True) == {
        "server_url": "https://hs.example.net", "healthy": True, "version": "v0.29.2",
        "users": 2, "nodes": 2, "nodes_online": 1}
    assert "Nodes:      1 online of 2" in headscale.op.show_status(raw=False)

    monkeypatch.setattr(headscale.headscale, "health", lambda: None)
    monkeypatch.setattr(headscale.op.subprocess, "run", lambda argv, **kwargs: done("not json"))
    headscale.calls.clear()
    text = headscale.op.show_status(raw=False)
    assert "Health:     unavailable" in text and "Version:    unavailable" in text
    assert headscale.calls == [], "an unhealthy server must not be queried"


def test_headscale_tables_and_raw_output_never_show_node_keys(headscale):
    assert [user["name"] for user in headscale.op.show_users(raw=True)] == ["alice", "bob"]
    assert "1970-01-02T00:00:00Z" in headscale.op.show_users(raw=False)
    table = headscale.op.show_nodes(raw=False)
    assert "laptop" in table and "192.0.2.0/24" in table and "SECRET" not in table
    assert "SECRET" not in json.dumps(headscale.op.show_nodes(raw=True))


def test_headscale_user_commands_validate_before_calling_the_server(headscale, capsys):
    headscale.op.add_user("carol")
    assert headscale.calls == [["users", "create", "carol"]]
    headscale.op.delete_user("bob")
    assert headscale.calls[-1] == ["users", "destroy", "--identifier", "2", "--force"]
    assert "Deleted Headscale user 'bob'" in capsys.readouterr().out

    headscale.calls.clear()
    for name in ("--force", "", "a b", "x" * 65):
        with pytest.raises(headscale.opmode.IncorrectValue, match="User name"):
            headscale.op.add_user(name)
    assert headscale.calls == []
    with pytest.raises(headscale.opmode.IncorrectValue, match="does not exist"):
        headscale.op.delete_user("nobody")


def test_headscale_preauth_key_is_bounded_and_shown_once(headscale):
    headscale.replies["preauthkeys", "create"] = {
        "id": "3", "key": "hskey-auth-x", "reusable": True, "expiration": {"seconds": 86400}}
    text = headscale.op.generate_preauth_key(raw=False, user="alice", reusable=True)
    assert headscale.calls[-1] == ["preauthkeys", "create", "--user", "1", "--expiration", "1h", "--reusable"]
    assert "hskey-auth-x" in text and "Reusable:   yes" in text
    assert headscale.op.generate_preauth_key(raw=True, user="alice", expiration="7d")["id"] == 3
    assert "--reusable" not in headscale.calls[-1]
    for expiration in ("0h", "1y", "10000h", "1h; reboot"):
        with pytest.raises(headscale.opmode.IncorrectValue, match="Expiration"):
            headscale.op.generate_preauth_key(raw=False, user="alice", expiration=expiration)


def test_headscale_node_commands(headscale, capsys):
    headscale.replies["auth", "register"] = NODES[0]
    headscale.op.add_node(AUTH_ID, "alice")
    assert headscale.calls[-1] == ["auth", "register", "--auth-id", AUTH_ID, "--user", "alice"]
    headscale.op.delete_node(7)
    assert headscale.calls[-1] == ["nodes", "delete", "--identifier", "7", "--force"]
    assert "Registered node 7 'laptop' for user 'alice'" in capsys.readouterr().out
    with pytest.raises(headscale.opmode.IncorrectValue, match="Auth ID"):
        headscale.op.add_node("hskey-authreq-short", "alice")


def test_headscale_errors_are_reported_not_raised_raw(headscale):
    headscale.replies["users", "list"] = RuntimeError("socket refused")
    with pytest.raises(headscale.opmode.DataUnavailable, match="socket refused"):
        headscale.op.show_users(raw=True)
    headscale.tree["vpn"]["headscale"]["disable"] = {}
    with pytest.raises(headscale.opmode.UnconfiguredSubsystem, match="disabled"):
        headscale.op.show_users(raw=True)
    headscale.tree.clear()
    with pytest.raises(headscale.opmode.UnconfiguredSubsystem, match="not configured"):
        headscale.op.show_nodes(raw=True)


def test_headscale_restart_reapplies_a_masked_service(headscale, monkeypatch, tmp_path):
    hs, applied = headscale.headscale, []
    monkeypatch.setattr(hs, "RUN_DIR", tmp_path)
    monkeypatch.setattr(hs, "_masked", lambda run: True)
    monkeypatch.setattr(hs, "tls_material", lambda settings, pki: ("tls", pki))
    monkeypatch.setattr(hs, "apply", lambda settings, tls: applied.append(tls))
    headscale.op.restart()
    headscale.tree["vpn"]["headscale"]["tls"] = {"certificate": "hs"}
    headscale.tree["pki"] = {"certificate": {"hs": {}}}
    headscale.op.restart()
    assert applied == [("tls", {}), ("tls", {"certificate": {"hs": {}}})]

    def fail(settings, tls):
        raise headscale.ConfigError("no user")
    monkeypatch.setattr(hs, "apply", fail)
    with pytest.raises(headscale.opmode.InternalError, match="no user"):
        headscale.op.restart()


def test_headscale_restart_checks_the_policy_before_restarting(headscale, monkeypatch, tmp_path):
    hs, runs = headscale.headscale, []
    monkeypatch.setattr(hs, "RUN_DIR", tmp_path)
    (tmp_path / hs.CONFIG_NAME).write_text("{}")
    monkeypatch.setattr(hs, "_masked", lambda run: False)
    monkeypatch.setattr(hs, "refresh_policy", lambda settings: True)
    monkeypatch.setattr(hs, "wait_ready", lambda: {"database_connectivity": True})
    monkeypatch.setattr(headscale.op.subprocess, "run", lambda argv, **kwargs: runs.append(argv))
    headscale.op.restart()
    assert runs == [[hs.SYSTEMCTL, "restart", hs.UNIT]]

    monkeypatch.setattr(hs, "wait_ready", lambda: None)
    with pytest.raises(headscale.opmode.InternalError, match="healthy"):
        headscale.op.restart()

    def reject(settings):
        raise headscale.ConfigError("policy rejected")
    monkeypatch.setattr(hs, "refresh_policy", reject)
    runs.clear()
    with pytest.raises(headscale.opmode.IncorrectValue, match="policy rejected"):
        headscale.op.restart()
    assert runs == [], "a rejected policy must leave the running server alone"


# Tailscale operational commands

STATUS = {
    "BackendState": "Running", "Version": "1.98.0", "Self": {"HostName": "edge"},
    "TailscaleIPs": ["100.64.0.2"], "Health": ["clock skew"],
    "Peer": {"k": {"HostName": "peer", "OS": "linux", "Online": True, "CurAddr": "192.0.2.9:1",
                   "TailscaleIPs": ["100.64.0.3"], "RxBytes": 5, "PublicKey": "SECRET"}},
}


@pytest.fixture
def tailscale(box, monkeypatch):
    box.tree = {"vpn": {"tailscale": {"port": "41641"}}}
    box.status = dict(STATUS)
    monkeypatch.setattr(box.tailscale, "status", lambda: box.status)
    box.op = box.command("op_mode", "tailscale")
    return box


def test_tailscale_status_and_peers(tailscale):
    text = tailscale.op.show_status(raw=False)
    assert "Peers:     1 online of 1" in text and "Health:    clock skew" in text
    assert "Login required" not in text
    assert tailscale.op.show_peers(raw=True)[0]["connection"] == "direct"
    assert "peer" in tailscale.op.show_peers(raw=False)
    assert "SECRET" not in json.dumps(tailscale.op.show_status(raw=True))
    tailscale.status["BackendState"] = "NeedsLogin"
    assert "run 'connect tailscale'" in tailscale.op.show_status(raw=False)


def test_tailscale_commands_when_the_service_is_not_running(tailscale):
    tailscale.status = None
    assert "State:     unavailable" in tailscale.op.show_status(raw=False)
    for raw in (True, False):
        with pytest.raises(tailscale.opmode.DataUnavailable, match="not running"):
            tailscale.op.show_peers(raw=raw)
    with pytest.raises(tailscale.opmode.DataUnavailable, match="not running"):
        tailscale.op.execute_login(auth_key=False)


def test_tailscale_requires_an_enabled_configuration(tailscale):
    tailscale.tree["vpn"]["tailscale"]["disable"] = {}
    with pytest.raises(tailscale.opmode.UnconfiguredSubsystem, match="disabled"):
        tailscale.op.show_status(raw=True)
    tailscale.tree.clear()
    with pytest.raises(tailscale.opmode.UnconfiguredSubsystem, match="not configured"):
        tailscale.op.execute_logout()


def test_tailscale_login_reads_the_key_from_the_terminal(tailscale, monkeypatch):
    keys, result = [], [0]

    def login(settings, key):
        keys.append(key)
        if key == "bad key":
            raise ValueError("single non-empty token")
        return result[0]
    monkeypatch.setattr(tailscale.tailscale, "login", login)
    monkeypatch.setattr(tailscale.op.getpass, "getpass", lambda prompt: "bad key")
    with pytest.raises(tailscale.opmode.UnsupportedOperation, match="Already logged in"):
        tailscale.op.execute_login(auth_key=True)
    assert keys == []
    tailscale.status["BackendState"] = "NeedsLogin"
    tailscale.op.execute_login(auth_key=False)
    assert keys == [None]
    with pytest.raises(tailscale.opmode.IncorrectValue, match="token"):
        tailscale.op.execute_login(auth_key=True)
    result[0] = 1
    with pytest.raises(tailscale.opmode.InternalError, match="did not complete"):
        tailscale.op.execute_login(auth_key=False)


def test_tailscale_restart_and_logout(tailscale, monkeypatch, tmp_path):
    ts, runs, applied = tailscale.tailscale, [], []
    monkeypatch.setattr(tailscale.op.subprocess, "run", lambda argv, **kwargs: runs.append(argv))
    monkeypatch.setattr(ts, "ENV_FILE", tmp_path / "env")
    monkeypatch.setattr(ts, "_masked", lambda run: False)
    monkeypatch.setattr(ts, "_run", runs.append)
    monkeypatch.setattr(ts, "wait_ready", lambda: STATUS)
    monkeypatch.setattr(ts, "apply", applied.append)
    tailscale.op.restart()
    assert len(applied) == 1 and runs == [], "without an environment file the settings are re-applied"

    ts.ENV_FILE.write_text("PORT=41641\n")
    tailscale.op.restart()
    assert runs[0] == [ts.SYSTEMCTL, "restart", ts.UNIT] and runs[1][2] == "set"
    monkeypatch.setattr(ts, "wait_ready", lambda: None)
    with pytest.raises(tailscale.opmode.InternalError, match="ready"):
        tailscale.op.restart()

    def fail(settings):
        raise tailscale.ConfigError("no binary")
    monkeypatch.setattr(ts, "apply", fail)
    monkeypatch.setattr(ts, "_masked", lambda run: True)
    with pytest.raises(tailscale.opmode.InternalError, match="no binary"):
        tailscale.op.restart()
    tailscale.op.execute_logout()
    assert runs[-1][-1] == "logout"


# Configuration commands

def test_headscale_configuration_reaches_apply(box, monkeypatch):
    conf = box.command("conf_mode", "vpn_headscale")
    assert conf.get_config() == {"settings": None}
    conf.verify({"settings": None})
    box.tree = {"vpn": {"headscale": dict(HEADSCALE_CONF)}}
    config = conf.get_config(Config(box.tree))
    conf.verify(config)
    conf.generate(config)
    assert config["tls"] is None
    seen = []
    monkeypatch.setattr(box.headscale, "apply", lambda settings, tls: seen.append((settings, tls)) or ["deny-all"])
    conf.apply(config)
    assert seen == [(config["settings"], None)] and box.warnings == ["deny-all"]


def test_headscale_refuses_a_port_another_service_holds(box):
    conf = box.command("conf_mode", "vpn_headscale")
    box.tree = {"vpn": {"headscale": dict(HEADSCALE_CONF)}}
    config = conf.get_config()
    box.ports_free = False
    with pytest.raises(box.ConfigError, match="TCP port 443 on 192.0.2.1"):
        conf.verify(config)
    box.ours = True
    conf.verify(config)


def test_headscale_certificate_must_not_be_acme(box, monkeypatch):
    conf = box.command("conf_mode", "vpn_headscale")
    tree = {**HEADSCALE_CONF, "tls": {"certificate": "hs"}, "pki": {"certificate": {"hs": {}}}}
    box.tree = {"vpn": {"headscale": tree}}
    config = conf.get_config()
    conf.verify(config)
    assert box.pki == [("hs", {"no_password_protected": True})]
    monkeypatch.setattr(box.headscale, "tls_material", lambda settings, pki: ("material", pki))
    conf.generate(config)
    assert config["tls"] == ("material", tree["pki"])
    tree["pki"]["certificate"]["hs"]["acme"] = {}
    with pytest.raises(box.ConfigError, match="ACME"):
        conf.verify(conf.get_config())


def test_tailscale_configuration_reads_conflicting_services(box, monkeypatch):
    conf = box.command("conf_mode", "vpn_tailscale")
    assert conf.get_config()["settings"] is None
    box.tree = {
        "vpn": {"tailscale": {"port": "41641"}, "headscale": dict(HEADSCALE_CONF)},
        "interfaces": {"wireguard": {"wg0": {"port": "51820"}, "wg1": {"port": "41641", "disable": {}}}},
        "vrf": {"name": {"blue": {}}},
    }
    config = conf.get_config()
    assert (config["wireguard_ports"], config["vrfs"], config["headscale_stun_port"]) == (["51820"], ["blue"], 3478)
    conf.verify(config)
    conf.generate(config)
    monkeypatch.setattr(box.tailscale, "apply", lambda settings: ["needs login"])
    conf.apply(config)
    assert box.warnings == ["needs login"]
    box.tree["interfaces"]["wireguard"]["wg0"]["port"] = "41641"
    with pytest.raises(box.ConfigError, match="WireGuard"):
        conf.verify(conf.get_config())


def test_tailscale_show_offload_reports_eligibility_and_aggregate_counters(tailscale, monkeypatch, tmp_path):
    sys_net = tmp_path / "sys_net"
    (sys_net / "tailscale0").mkdir(parents=True)
    (sys_net / "tailscale0" / "uevent").write_text("DEVTYPE=wireguard\n")
    param = tmp_path / "wgfp_peer"
    param.write_text("on stopping=0 sealed=128 p6_fwd=256 rx_stack=4 dev=wg0 tailscale0\n")
    lease = tmp_path / "wgfp_peer_lease"
    lease.write_text("unowned\n")

    tailscale.tree = {
        "vpn": {"tailscale": {"backend": "kernel", "dataplane": {"wgfp": {"enable": {}}}, "port": "41641"}},
        "interfaces": {"ethernet": {"eth1": {"offload": {"ipv4": {}, "ipv6": {}}, "mtu": "1500"}}},
    }
    tailscale.status = {
        "BackendState": "Running",
        "Version": "1.106.6",
        "Self": {"HostName": "edge"},
        "TailscaleIPs": ["100.64.0.1"],
        "Peer": {
            "k1": {"HostName": "direct-peer", "OS": "linux", "Online": True, "CurAddr": "192.0.2.9:41641",
                   "TailscaleIPs": ["100.64.0.2"]},
            "k2": {"HostName": "relayed-peer", "OS": "linux", "Online": True, "Relay": "fra",
                   "TailscaleIPs": ["100.64.0.3"]},
        },
    }
    orig_inspect = tailscale.tailscale.wgfp.inspect_offload
    monkeypatch.setattr(
        tailscale.tailscale.wgfp,
        "inspect_offload",
        lambda settings, **kw: orig_inspect(
            settings, param_path=str(param), lease_path=str(lease),
            sys_net=str(sys_net), stats_path=str(tmp_path / "none"),
            **{**kw, "xfrm_active": False},
        ),
    )

    raw = tailscale.op.show_offload(raw=True)
    assert raw["backend"] == "kernel" and raw["bound"] is True and raw["active_state"] == "eligible-direct"
    peers = {p["hostname"]: p for p in raw["peers"]}
    assert peers["direct-peer"]["wgfp_eligible"] is True
    assert peers["relayed-peer"]["wgfp_eligible"] is False
    assert "unknown" in peers["direct-peer"]["hit_attribution"]

    text = tailscale.op.show_offload(raw=False)
    assert "Active:     eligible-direct" in text
    assert "sealed=128 p6_fwd=256 rx_stack=4" in text
    assert "direct-peer" in text and "no (software)" in text

    # Restart in kernel mode delegates to wgfp.reconcile and maps ConfigError to InternalError.
    monkeypatch.setattr(tailscale.op.subprocess, "run", lambda *a, **kw: None)
    monkeypatch.setattr(tailscale.tailscale, "_masked", lambda *a: False)
    env_p = tmp_path / "tailscaled.env"
    env_p.write_text("PORT=41641\nTUN=wgkernel:tailscale0\n")
    monkeypatch.setattr(tailscale.tailscale, "ENV_FILE", env_p)
    monkeypatch.setattr(tailscale.tailscale, "ensure_kernel_link", lambda *a, **kw: None)
    monkeypatch.setattr(tailscale.tailscale, "wait_ready", lambda *a, **kw: {"BackendState": "Running"})
    monkeypatch.setattr(tailscale.tailscale, "_run", lambda *a, **kw: None)
    monkeypatch.setattr(
        tailscale.tailscale.wgfp, "reconcile",
        lambda **kw: (_ for _ in ()).throw(tailscale.tailscale.ConfigError("lease busy")),
    )
    with pytest.raises(tailscale.opmode.InternalError, match="lease busy"):
        tailscale.op.restart()


def _route(device):
    return lambda argv, **kw: SimpleNamespace(returncode=0, stdout=json.dumps([{"dev": device}]))


@pytest.mark.parametrize("endpoint, device, expected", [
    ("192.0.2.9:41641", "eth0", "outer path uses eth0, which has no 'offload ipv4'"),
    ("[2001:db8::9]:41641", "eth1", "outer path uses eth1, which has no 'offload ipv6'"),
    ("192.0.2.9:41641", "eth0.10", "outer path uses eth0.10, which has no 'offload ipv4'"),
    ("192.0.2.9:41641", "eth1", None),
    ("192.0.2.9:41641", "eth1.10", None),
    ("192.0.2.9:41641", "br0", None),
    ("bogus", "eth0", None),
])
def test_wgfp_outer_path_reason(tailscale, endpoint, device, expected):
    ethernet = {"eth0": {"offload": {"gro": {}}}, "eth1": {"offload": {"ipv4": {}}}}
    wgfp = tailscale.tailscale.wgfp
    assert wgfp.outer_path_reason(endpoint, ethernet, "0x80000", run=_route(device)) == expected


@pytest.mark.parametrize("device, after, state, eligible", [
    ("eth0", "sealed=128 punted=9", "software (outer path)", False),
    ("eth1", "sealed=128 punted=9", "software (punting)", True),
    ("eth1", "sealed=140 punted=9", "eligible-direct", True),
    ("eth1", "sealed=128 punted=5", "eligible-direct", True),
])
def test_wgfp_offload_state_follows_the_real_path(tailscale, tmp_path, device, after, state, eligible):
    mod = tailscale.tailscale
    (tmp_path / "net" / "tailscale0").mkdir(parents=True)
    (tmp_path / "net" / "tailscale0" / "uevent").write_text("DEVTYPE=wireguard\n")
    param = tmp_path / "wgfp_peer"
    line = "on stopping=0 {} p6_fwd=1 dev=tailscale0\n"
    param.write_text(line.format("sealed=128 punted=5"))
    ethernet = {"eth0": {}, "eth1": {"offload": {"ipv4": {}, "ipv6": {}}}}
    status = {"BackendState": "Running", "Peer": {"k": {
        "HostName": "p", "Online": True, "CurAddr": "192.0.2.9:41641", "TailscaleIPs": ["100.64.0.2"]}}}
    reasons = mod.outer_path_reasons(
        status, ethernet, reason=lambda *a: mod.wgfp.outer_path_reason(*a, run=_route(device)))
    report = mod.wgfp.inspect_offload(
        {"interface": "tailscale0", "backend": "kernel", "wgfp": True, "disable": False},
        status_summary=mod.summarize(status), ethernet_conf=ethernet, xfrm_active=False,
        param_path=str(param), lease_path=str(tmp_path / "none"), sys_net=str(tmp_path / "net"),
        stats_path=str(tmp_path / "none"), path_reasons=reasons,
        sample=lambda: param.write_text(line.format(after)))
    assert report["active_state"] == state
    assert report["peers"][0]["wgfp_eligible"] is eligible
    assert "192.0.2.9" not in json.dumps(report)


@pytest.mark.parametrize("templates, notes", [(2, 0), (1, 1)])
def test_wgfp_offload_names_peers_that_transmit_in_software(tailscale, tmp_path, templates, notes):
    (tmp_path / "net" / "tailscale0").mkdir(parents=True)
    (tmp_path / "net" / "tailscale0" / "uevent").write_text("DEVTYPE=wireguard\n")
    param = tmp_path / "wgfp_peer"
    param.write_text(f"on stopping=0 sealed=1 punted=0 p6_fwd=1 peers=2 tmpl={templates} dev=tailscale0\n")
    report = tailscale.tailscale.wgfp.inspect_offload(
        {"interface": "tailscale0", "backend": "kernel", "wgfp": True, "disable": False},
        status_summary={"peers": [{"hostname": "p", "addresses": ["100.64.0.2"], "online": True,
                                   "connection": "direct"}]},
        ethernet_conf={"eth1": {"offload": {"ipv4": {}, "ipv6": {}}}}, xfrm_active=False,
        param_path=str(param), lease_path=str(tmp_path / "none"), sys_net=str(tmp_path / "net"),
        stats_path=str(tmp_path / "none"), sample=lambda: None)
    assert report["active_state"] == "eligible-direct"
    assert sum("1 of 2 active WireGuard peers" in h for h in report["holdoffs"]) == notes


def test_opmode_entrypoints_avoid_pep604_union_types(box):
    """vyos.opmode crashes on PEP 604 `X | None` union annotations (`UnionType is not callable`)."""
    import inspect

    for name in ("headscale", "tailscale"):
        mod = box.command("op_mode", name)
        for fn_name, fn in inspect.getmembers(mod, inspect.isfunction):
            if fn_name.startswith("_"):
                continue
            for param_name, ann in getattr(fn, "__annotations__", {}).items():
                assert not isinstance(ann, types.UnionType), (
                    f"{name}.{fn_name} parameter {param_name} uses PEP 604 union {ann!r}; "
                    "use typing.Optional / typing.Union for vyos.opmode compatibility"
                )
