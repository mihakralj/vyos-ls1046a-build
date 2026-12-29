"""Host tests for the implicit WireGuard fast-path binding (patch 059): sysfs error handling and the device cap."""

from contextlib import contextmanager
import errno
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.host
PATCH = Path(__file__).resolve().parents[1] / "data/vyos-1x-059-wireguard-offload-auto.patch"


class ConfigError(Exception):
    pass


class FakeParameter:
    def __init__(self, *states, error=None, exists=True, missing=(), missing_after_error=(),
                 lease="unowned", lease_exists=True, lease_after_error=None):
        self.states = list(states)
        self.error = error
        self.exists = exists
        self.missing = set(missing)
        self.missing_after_error = set(missing_after_error)
        self.lease = lease
        self.lease_exists = lease_exists
        self.lease_after_error = lease_after_error
        self.writes = []
        self.reads = 0

    def path_exists(self, path):
        if path == "/fake/wgfp_peer":
            return self.exists
        if path == "/fake/wgfp_peer_lease":
            return self.lease_exists
        assert path.startswith("/sys/class/net/")
        return path.rsplit("/", 1)[1] not in self.missing

    @contextmanager
    def open(self, path, mode="r"):
        if path == "/fake/wgfp_peer_lease":
            assert mode == "r"
            if isinstance(self.lease, OSError):
                raise self.lease
            with io.StringIO(self.lease) as source:
                yield source
            return
        assert path == "/fake/wgfp_peer"
        if mode == "w":
            yield self
            return
        state = self.states[min(self.reads, len(self.states) - 1)]
        self.reads += 1
        if isinstance(state, OSError):
            raise state
        with io.StringIO(state) as source:
            yield source

    def write(self, value):
        self.writes.append(value)
        if self.error:
            self.missing.update(self.missing_after_error)
            if self.lease_after_error is not None:
                self.lease = self.lease_after_error
            raise self.error


def cli_namespace(parameter):
    patch = PATCH.read_text()
    start = patch.index("+def wgfp_status():")
    end = patch.index("\n def apply(wireguard):", start)
    source = "\n".join(line[1:] for line in patch[start:end].splitlines()
                       if line.startswith("+"))
    namespace = {
        "ConfigError": ConfigError,
        "WGFP_PARAM": "/fake/wgfp_peer",
        "WGFP_LEASE_PARAM": "/fake/wgfp_peer_lease",
        "errno": errno,
        "open": parameter.open,
        "os": SimpleNamespace(path=SimpleNamespace(exists=parameter.path_exists)),
    }
    exec(compile(source, str(PATCH), "exec"), namespace)
    return namespace


def bind_function(parameter):
    return cli_namespace(parameter)["wgfp_bind"]


def preflight_apply(parameter, events):
    namespace = cli_namespace(parameter)
    namespace["WireGuardIf"] = lambda **kwargs: events.append(("interface", kwargs))
    patch = PATCH.read_text()
    apply = patch.index("\n def apply(wireguard):")
    start = patch.index("+    if os.path.exists(WGFP_PARAM):", apply)
    wg_line = patch.index("\n     wg = WireGuardIf(**wireguard)", start)
    end = patch.index("\n", wg_line + 1)
    source = "def apply(wireguard):\n" + "\n".join(
        line[1:] for line in patch[start:end].splitlines()
        if line.startswith((" ", "+"))
    )
    exec(compile(source, str(PATCH), "exec"), namespace)
    return namespace["apply"]


@pytest.mark.parametrize("state", [
    "on stopping=1 sealed=0 dev=wg0",
    OSError(errno.EACCES, "status unavailable"),
])
def test_stopping_or_unreadable_status_blocks_interface_mutation(state):
    events = []
    with pytest.raises(ConfigError):
        preflight_apply(FakeParameter(state), events)(
            {"ifname": "wg0", "wgfp_ifaces": ["wg0"]}
        )
    assert events == []


def test_healthy_status_allows_interface_update():
    events = []
    preflight_apply(FakeParameter("on stopping=0 sealed=0 dev=wg0"), events)(
        {"ifname": "wg0", "wgfp_ifaces": ["wg0"]}
    )
    assert events == [("interface", {"ifname": "wg0", "wgfp_ifaces": ["wg0"]})]


def test_missing_replacement_blocks_disabling_old_binding_before_mutation():
    parameter = FakeParameter("on stopping=0 sealed=0 dev=wg0", missing=["wg1"])
    events = []
    with pytest.raises(ConfigError, match="replacement"):
        preflight_apply(parameter, events)({"ifname": "wg0", "wgfp_ifaces": ["wg1"]})
    assert events == []
    assert parameter.writes == []


@pytest.mark.parametrize(("state", "ifaces"), [
    ("off", ["wg0"]),
    ("on stopping=0 sealed=0 dev=wg0", ["wg0"]),
    ("on stopping=0 sealed=0 dev=wg0", []),
])
def test_reserved_fast_path_blocks_mutation_even_if_binding_matches(state, ifaces):
    parameter = FakeParameter(state, lease="owned=0123456789abcdef dev=wg0")
    events = []
    with pytest.raises(ConfigError, match="reserved") as error:
        preflight_apply(parameter, events)({"ifname": "wg0", "wgfp_ifaces": ifaces})
    assert "0123456789abcdef" not in str(error.value)
    assert events == []
    assert parameter.writes == []


def test_inactive_reservation_does_not_block_software_only_interface():
    parameter = FakeParameter("off", lease="owned=0123456789abcdef dev=off")
    events = []
    preflight_apply(parameter, events)({"ifname": "wg0", "wgfp_ifaces": []})
    bind_function(parameter)([])
    assert events == [("interface", {"ifname": "wg0", "wgfp_ifaces": []})]
    assert parameter.writes == []


@pytest.mark.parametrize("lease", [
    "unexpected",
    OSError(errno.EACCES, "reservation unavailable"),
])
def test_unknown_reservation_status_blocks_requested_offload(lease):
    parameter = FakeParameter("off", lease=lease)
    with pytest.raises(ConfigError, match="reservation"):
        bind_function(parameter)(["wg0"])
    assert parameter.writes == []


def test_older_kernel_without_reservation_parameter_still_binds():
    parameter = FakeParameter("off", lease_exists=False)
    bind_function(parameter)(["wg0"])
    assert parameter.writes == ["wg0"]


@pytest.mark.parametrize("ifaces", [["wg0"], [], ["wg1"]])
def test_stopping_binding_is_rejected_without_retry(ifaces):
    parameter = FakeParameter("on stopping=1 sealed=0 dev=wg0")
    with pytest.raises(ConfigError, match="teardown"):
        bind_function(parameter)(ifaces)
    assert parameter.writes == []


@pytest.mark.parametrize("code", [errno.EBUSY, errno.EACCES])
def test_real_sysfs_write_failures_fail_the_commit(code):
    parameter = FakeParameter("off", error=OSError(code, "injected"))
    with pytest.raises(ConfigError, match="injected"):
        bind_function(parameter)(["wg0"])
    assert parameter.writes == ["wg0"]


def test_failed_delete_enodev_cannot_be_mistaken_for_missing_new_device():
    parameter = FakeParameter(
        "on stopping=0 sealed=0 dev=wg0",
        "on stopping=1 sealed=0 dev=wg0",
        error=OSError(errno.ENODEV, "device unavailable"),
    )
    with pytest.raises(ConfigError, match="teardown"):
        bind_function(parameter)(["wg1"])
    assert parameter.writes == ["wg1"]


def test_unknown_state_after_enodev_does_not_report_success():
    parameter = FakeParameter(
        "off", OSError(errno.ENOENT, "status disappeared"),
        error=OSError(errno.ENODEV, "device unavailable"),
    )
    with pytest.raises(ConfigError, match="status"):
        bind_function(parameter)(["wg0"])


def test_missing_device_does_not_replace_binding_during_multi_interface_apply(capsys):
    parameter = FakeParameter("on stopping=0 sealed=0 dev=wg0", missing=["wg1"])
    bind = bind_function(parameter)
    bind(["wg0", "wg1"])
    assert "wg1" in capsys.readouterr().out
    assert parameter.writes == []
    parameter.missing.clear()
    bind(["wg0", "wg1"])
    assert parameter.writes == ["wg0 wg1"]


def test_missing_replacement_cannot_leave_an_unwanted_binding():
    parameter = FakeParameter("on stopping=0 sealed=0 dev=wg0", missing=["wg1"])
    with pytest.raises(ConfigError, match="replacement"):
        bind_function(parameter)(["wg1"])
    assert parameter.writes == []


def test_missing_device_after_enodev_is_reported(capsys):
    parameter = FakeParameter(
        "off", "off", error=OSError(errno.ENODEV, "device unavailable"),
        missing_after_error=["wg1"],
    )
    bind_function(parameter)(["wg0", "wg1"])
    assert "wg1" in capsys.readouterr().out
    assert parameter.writes == ["wg0 wg1"]


def test_enodev_is_an_error_when_all_devices_are_present():
    parameter = FakeParameter("off", "off", error=OSError(errno.ENODEV, "device unavailable"))
    with pytest.raises(ConfigError, match="device unavailable"):
        bind_function(parameter)(["wg0"])


def test_reservation_acquired_during_enodev_is_not_deferred(capsys):
    parameter = FakeParameter(
        "off", "off", error=OSError(errno.ENODEV, "device unavailable"),
        missing_after_error=["wg1"], lease_after_error="owned=token dev=off",
    )
    with pytest.raises(ConfigError, match="reserved"):
        bind_function(parameter)(["wg0", "wg1"])
    assert not capsys.readouterr().out


@pytest.mark.parametrize("state", ["", "on stopping=0", "on stopping=0 dev=off", "unrecognized"])
def test_invalid_status_is_not_treated_as_off(state):
    parameter = FakeParameter(state)
    with pytest.raises(ConfigError, match="status"):
        bind_function(parameter)([])
    assert parameter.writes == []


def test_healthy_binding_is_not_rewritten():
    parameter = FakeParameter("on stopping=0 sealed=0 dev=wg0")
    bind_function(parameter)(["wg0"])
    assert parameter.writes == []


def test_changed_binding_is_written():
    parameter = FakeParameter("off")
    bind_function(parameter)(["wg0", "wg1"])
    assert parameter.writes == ["wg0 wg1"]


def test_unsupported_kernel_is_silent_without_writing(capsys):
    # Offload is implicit, so a kernel without the fast path must not warn on every commit.
    parameter = FakeParameter(exists=False)
    bind_function(parameter)(["wg0"])
    assert capsys.readouterr().out == ""
    assert parameter.writes == []


def test_binding_is_capped_at_the_kernel_limit(capsys):
    parameter = FakeParameter("off")
    ifaces = [f"wg{i}" for i in range(10)]
    bind_function(parameter)(ifaces)
    assert parameter.writes == [" ".join(ifaces[:8])]
    out = capsys.readouterr().out
    assert "wg8, wg9 stay on the software path" in out


def test_patch_has_no_wireguard_offload_leaf():
    patch = PATCH.read_text()
    assert "interfaces_wireguard.xml.in" not in patch
    assert "'offload'" not in patch


def load_wgfp_module():
    import importlib.util
    import sys
    import types

    vyos_mod = types.ModuleType("vyos")
    vyos_mod.ConfigError = ConfigError
    saved = sys.modules.get("vyos")
    sys.modules["vyos"] = vyos_mod
    try:
        path = Path(__file__).resolve().parents[1] / "data/vyos-1x-files/python/vyos/wgfp.py"
        spec = importlib.util.spec_from_file_location("vyos.wgfp_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if saved is None:
            sys.modules.pop("vyos", None)
        else:
            sys.modules["vyos"] = saved


def test_shared_reconciler_prioritizes_static_never_adds_tun_and_handles_capacity(tmp_path):
    wgfp = load_wgfp_module()
    sys_net = tmp_path / "sys_net"
    sys_net.mkdir()

    def mk_dev(name, kind="wireguard"):
        d = sys_net / name
        d.mkdir(parents=True, exist_ok=True)
        if kind == "wireguard":
            (d / "uevent").write_text("DEVTYPE=wireguard\n")
        elif kind == "tun":
            (d / "tun_flags").write_text("0x1\n")

    for i in range(8):
        mk_dev(f"wg{i}", "wireguard")

    state = {"cur": "off", "lease": "unowned", "writes": []}

    def fake_exists(p):
        p = str(p)
        if p in ("/fake/wgfp_peer", "/fake/wgfp_peer_lease"):
            return True
        return Path(p).exists()

    @contextmanager
    def fake_open(p, mode="r", encoding=None):
        if p == "/fake/wgfp_peer_lease":
            with io.StringIO(state["lease"]) as f:
                yield f
            return
        assert p == "/fake/wgfp_peer"
        if "w" in mode:
            buf = io.StringIO()
            yield buf
            val = buf.getvalue().strip()
            state["writes"].append(val)
            state["cur"] = "off" if val == "off" else f"on stopping=0 sealed=0 dev={val}"
            return
        with io.StringIO(state["cur"]) as f:
            yield f

    common = {
        "param_path": "/fake/wgfp_peer",
        "lease_path": "/fake/wgfp_peer_lease",
        "sys_net": str(sys_net),
        "lock_path": tmp_path / "wgfp.lock",
        "static_state_file": tmp_path / "static.json",
        "tailscale_state_file": tmp_path / "ts.json",
        "exists": fake_exists,
        "opener": fake_open,
    }

    # 1. Static boots before Tailscale link exists -> missing optional tailscale0 never defers static wg0.
    wgfp.record_tailscale_desired("tailscale0", True, common["tailscale_state_file"])
    warnings = wgfp.reconcile(static_ifaces=["wg0"], update_static=True, **common)
    assert warnings == [] and state["writes"] == ["wg0"]

    # 2. TUN tailscale0 is never bound to wgfp_peer.
    mk_dev("tailscale0", "tun")
    state["writes"].clear()
    warnings = wgfp.reconcile(tailscale_iface="tailscale0", update_tailscale=True, **common)
    assert any("TUN" in w for w in warnings)
    assert state["writes"] == []

    # 3. Kernel WireGuard tailscale0 binds after wg0, and repeated commit / restart is a no-op.
    (sys_net / "tailscale0" / "tun_flags").unlink()
    mk_dev("tailscale0", "wireguard")
    warnings = wgfp.reconcile(tailscale_iface="tailscale0", update_tailscale=True, **common)
    assert warnings == [] and state["writes"] == ["wg0 tailscale0"]
    state["writes"].clear()
    assert wgfp.reconcile(**common) == [] and state["writes"] == []

    # 4. 8+1 capacity: 8 static wg0..wg7 fill WGFP_MAX_BIND; tailscale0 never displaces static tunnels.
    warnings = wgfp.reconcile(static_ifaces=[f"wg{i}" for i in range(8)], update_static=True, **common)
    assert state["writes"] == [" ".join(f"wg{i}" for i in range(8))]
    assert any("tailscale0 stays on the software path" in w for w in warnings)

    # 5. Unbind and confirm removes tailscale0 while preserving surviving static wg0.
    state["writes"].clear()
    wgfp.reconcile(static_ifaces=["wg0"], update_static=True, **common)
    assert state["writes"] == ["wg0 tailscale0"]
    state["writes"].clear()
    wgfp.unbind_and_confirm("tailscale0", **common)
    assert state["writes"] == ["wg0"]
    assert wgfp.read_tailscale_desired(common["tailscale_state_file"]) is None

    # 6. Disabling all static wg* interfaces persists {"interfaces": []} rather than
    # deleting the state file, so subsequent Tailscale reconciles never resurrect
    # admin-DOWN wg* links from sysfs; and boot fallback ignores admin-DOWN wg* links.
    state["writes"].clear()
    wgfp.reconcile(static_ifaces=[], update_static=True, **common)
    assert state["writes"] == ["off"]
    assert common["static_state_file"].is_file()
    state["writes"].clear()
    wgfp.reconcile(tailscale_iface="tailscale0", update_tailscale=True, **common)
    assert state["writes"] == ["tailscale0"]
    common["static_state_file"].unlink()
    for i in range(8):
        (sys_net / f"wg{i}" / "flags").write_text("0x90\n")  # admin DOWN (IFF_POINTOPOINT|IFF_NOARP)
    (sys_net / "wg2" / "flags").write_text("0x91\n")  # admin UP
    assert wgfp.read_static_desired(common["static_state_file"], sys_net=str(sys_net)) == ["wg2"]

    # 7. unbind_and_confirm succeeds cleanly when stopping=1 is on static wg0 and
    # tailscale0 is NOT bound, and fails only when the target interface itself is bound.
    state["cur"] = "on stopping=1 sealed=5 dev=wg0"
    wgfp.unbind_and_confirm("tailscale0", **common)
    with pytest.raises(wgfp.ConfigError, match="teardown is incomplete"):
        wgfp.unbind_and_confirm("wg0", **common)

    # 8. ENODEV fallback when optional tailscale0 disappears mid-write retries static-only
    # and verifies readback.
    state["cur"] = "off"
    state["writes"].clear()
    enodev_fired = {"n": 0}

    @contextmanager
    def enodev_open(p, mode="r", encoding=None):
        if p == "/fake/wgfp_peer_lease":
            with io.StringIO("unowned") as f:
                yield f
            return
        if "w" in mode:
            buf = io.StringIO()
            yield buf
            val = buf.getvalue().strip()
            state["writes"].append(val)
            if "tailscale0" in val and enodev_fired["n"] == 0:
                enodev_fired["n"] += 1
                (sys_net / "tailscale0" / "uevent").unlink()
                raise OSError(errno.ENODEV, "No such device")
            state["cur"] = "off" if val == "off" else f"on stopping=0 sealed=0 dev={val}"
            return
        with io.StringIO(state["cur"]) as f:
            yield f

    enodev_kw = {**common, "opener": enodev_open}
    (sys_net / "wg0" / "flags").write_text("0x91\n")
    wgfp.reconcile(static_ifaces=["wg0"], tailscale_iface="tailscale0",
                   update_static=True, update_tailscale=True, **enodev_kw)
    assert state["writes"] == ["wg0 tailscale0", "wg0"]


def test_patch_059_delegates_to_vyos_wgfp_and_inspect_offload_holdoffs(tmp_path, monkeypatch):
    wgfp = load_wgfp_module()
    sys_net = tmp_path / "sys_net"
    for name, kind in (("wg0", "wireguard"), ("tailscale0", "wireguard"), ("blue", "vrf")):
        d = sys_net / name
        d.mkdir(parents=True)
        (d / "uevent").write_text(f"DEVTYPE={kind}\n")

    calls = []
    monkeypatch.setattr(wgfp, "reconcile", lambda static_ifaces=None, update_static=False: calls.append((list(static_ifaces), update_static)) or ["warn1"])

    import sys
    fake_vyos = SimpleNamespace(wgfp=wgfp)
    saved_vyos = sys.modules.get("vyos")
    saved_sub = sys.modules.get("vyos.wgfp")
    sys.modules["vyos"] = fake_vyos
    sys.modules["vyos.wgfp"] = wgfp
    try:
        patch = PATCH.read_text()
        start = patch.index("+def wgfp_status():")
        end = patch.index("\n def apply(wireguard):", start)
        source = "\n".join(line[1:] for line in patch[start:end].splitlines() if line.startswith("+"))
        ns = {
            "ConfigError": ConfigError,
            "WGFP_PARAM": wgfp.WGFP_PARAM,
            "WGFP_LEASE_PARAM": wgfp.WGFP_LEASE_PARAM,
            "_vyos_wgfp": wgfp,
            "errno": errno,
            "open": open,
            "os": SimpleNamespace(path=SimpleNamespace(exists=lambda p: True)),
            "print": lambda *a: None,
        }
        exec(compile(source, str(PATCH), "exec"), ns)
        ns["wgfp_bind"](["wg0"])
        assert calls == [(["wg0"], True)]
    finally:
        if saved_vyos is None:
            sys.modules.pop("vyos", None)
        else:
            sys.modules["vyos"] = saved_vyos
        if saved_sub is None:
            sys.modules.pop("vyos.wgfp", None)
        else:
            sys.modules["vyos.wgfp"] = saved_sub

    # Verify inspect_offload jumbo-only port blocking, stopping=1 blocking, lease redaction,
    # and read_dpaa_sw_stats resilience.
    param = tmp_path / "wgfp_peer"
    param.write_text("on stopping=1 sealed=10 p6_fwd=20 dev=wg0 tailscale0\n")
    lease = tmp_path / "wgfp_peer_lease"
    lease.write_text("owned=secret0123456789abcdef0123456789 dev=wg0\n")
    stats = tmp_path / "stats_sw"
    stats.write_text("tx_packets: 99\nmode: peer\n")

    info = wgfp.inspect_offload(
        {"backend": "kernel", "interface": "tailscale0", "wgfp": True, "disable": False},
        status_summary={"peers": [{"hostname": "p1", "addresses": ["100.64.0.2"], "online": True, "connection": "direct"}]},
        ethernet_conf={"eth1": {"offload": {"ipv4": {}, "ipv6": {}}, "mtu": "9000"}},
        xfrm_active=False,
        param_path=str(param),
        lease_path=str(lease),
        sys_net=str(sys_net),
        stats_path=str(stats),
    )
    assert info["active_state"] == "hold-off"
    assert info["peers"][0]["wgfp_eligible"] is False
    assert info["lease"] == "reserved (dev=wg0)"
    assert "secret" not in info["lease"]
    assert info["dpaa_sw_counters"] == {"tx_packets": 99, "mode": "peer"}
    assert any("stopping=1" in h for h in info["holdoffs"])
    assert any("MTU <= 3300" in h for h in info["holdoffs"])
    assert any("blue" in h for h in info["holdoffs"])
    assert wgfp.read_dpaa_sw_stats(tmp_path / "missing_stats") is None
