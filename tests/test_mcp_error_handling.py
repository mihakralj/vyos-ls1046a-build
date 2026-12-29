"""Verify MCP error handling without a running HTTP server or config session."""

import asyncio
import importlib
import os
import runpy
import signal
import stat
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

pytestmark = pytest.mark.host
API = Path(__file__).resolve().parents[1] / "data/vyos-1x-files/src/services/api"


def test_stdio_config_files_are_group_writable_but_not_public(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "board/scripts/mcp-stdio-endpoint.py"
    prepare = runpy.run_path(str(script))["_prepare_config_access"]
    monkeypatch.setattr("grp.getgrnam", lambda name: SimpleNamespace(gr_gid=123))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(os, "getegid", lambda: 123)
    previous = os.umask(0o022)
    try:
        prepare()
        config = tmp_path / "candidate"
        config.write_text("test\n")
    finally:
        os.umask(previous)
    assert stat.S_IMODE(config.stat().st_mode) == 0o660


def test_stdio_switches_to_the_config_group_once(monkeypatch):
    script = Path(__file__).resolve().parents[1] / "board/scripts/mcp-stdio-endpoint.py"
    prepare = runpy.run_path(str(script))["_prepare_config_access"]
    monkeypatch.setattr("grp.getgrnam", lambda name: SimpleNamespace(gr_gid=123))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(os, "getegid", lambda: 100)
    monkeypatch.setattr(os, "getgroups", lambda: [100, 123])
    monkeypatch.delenv("VYOS_MCP_REEXEC", raising=False)

    class Replaced(Exception):
        pass

    execv = Mock(side_effect=Replaced)
    monkeypatch.setattr(os, "execv", execv)
    monkeypatch.setitem(os.environ, "VYOS_MCP_REEXEC", "")
    with pytest.raises(Replaced):
        prepare()
    path, argv = execv.call_args.args
    assert path == "/usr/bin/sg" and argv[:3] == ["sg", "vyattacfg", "-c"]
    assert "mcp-stdio-endpoint.py" in argv[3]
    with pytest.raises(PermissionError):
        prepare()


@pytest.mark.parametrize("signame", ["SIGHUP", "SIGTERM"])
def test_stdio_signal_unmounts_the_config_session(tmp_path, signame):
    """The reader thread blocks in readline() as stdio_server's does."""
    script = Path(__file__).resolve().parents[1] / "board/scripts/mcp-stdio-endpoint.py"
    marker = tmp_path / "torn-down"
    code = f"""
import runpy, sys, threading, time, types, weakref
m = runpy.run_path({str(script)!r})
class S: pass
s = S()
s._finalizer = weakref.finalize(s, lambda: open({str(marker)!r}, "a").write("x"))
threading.Thread(target=sys.stdin.readline).start()
m["_install_signal_handlers"](types.SimpleNamespace(session=s))
print("ready", flush=True)
time.sleep(30)
"""
    proc = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline() == "ready\n"
        signum = getattr(signal, signame)
        proc.send_signal(signum)
        assert proc.wait(10) == 128 + signum
    finally:
        proc.kill()
    assert marker.read_text() == "x"


class ConfigSessionError(Exception):
    pass


def _node(command="", node_type="node", **children):
    return {"__node_data": {"command": command, "node_type": node_type},
            **{k.replace("_", "-") if not k.startswith("__") else k: v
               for k, v in children.items()}}


OP_REF = {
    "show": _node(
        interfaces=_node("ifs", ethernet=_node("eth", __virtual_tag=_node(
            "one", "virtualTagNode", brief=_node("b", "leafNode"))),
            openvpn=_node("", __virtual_tag=_node("x", "virtualTagNode", user=_node(
                "", "tagNode", mfa=_node("", secret=_node("s", "leafNode")))))),
        file=_node("file.py --show", "tagNode"),
        configuration=_node("showCfg", commands=_node("c", "leafNode")),
        console_server=_node("cs"),
        history=_node("bash -c history", __virtual_tag=_node("history $3", "virtualTagNode")),
        pki=_node("", certificate=_node("crt", "tagNode", private=_node(
            "", pem=_node("key", "leafNode")), pem=_node("p"))),
        system=_node("", commit=_node("log", diff=_node("d", "tagNode"),
                                      file=_node("f", "tagNode"))),
        tech_support=_node("", report=_node("r")),
        vpn=_node("", ike=_node("", secrets=_node("psk"), sa=_node("sa")),
                  ipsec=_node("", state=_node("xfrm"), status=_node("st"))),
        log=_node("log", image=_node("less", "tagNode"))),
    "ping": _node("ping.py", "tagNode", __virtual_tag=_node("ping.py ${@:2}", "virtualTagNode")),
    "monitor": _node("", log=_node("journalctl --follow")),
    "restart": _node("", ssh=_node("r", "leafNode")),
    "reboot": _node("powerctrl.py --reboot",
                    now=_node("powerctrl.py --yes --reboot", "leafNode"),
                    cancel=_node("powerctrl.py --cancel", "leafNode"),
                    **{"in": _node("powerctrl.py --yes --reboot-in $3", "tagNode")}),
    "poweroff": _node("powerctrl.py --poweroff",
                      now=_node("powerctrl.py --yes --poweroff", "leafNode"),
                      cancel=_node("powerctrl.py --cancel", "leafNode"),
                      **{"in": _node("powerctrl.py --yes --poweroff $3", "tagNode")}),
    "connect": _node("", container=_node("podman", "tagNode"),
                     tailscale=_node("ts.py")),
    "execute": _node("", shell=_node("", vrf=_node("su", "tagNode"))),
}


@pytest.fixture
def mcp_api(monkeypatch):
    session = Mock()

    def stub(name, path=None, **attrs):
        module = ModuleType(name)
        if path is not None:
            module.__path__ = [str(path)]
        vars(module).update(attrs)
        monkeypatch.setitem(sys.modules, name, module)
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            monkeypatch.setattr(sys.modules[parent], child, module, raising=False)
        return module

    stub("api", API)
    stub("api.mcp", API / "mcp")
    stub("api.mcp.schema", config_path_valid=lambda path: path == ["system", "host-name"],
         load_op_ref=lambda: OP_REF)
    stub("api.mcp.server", create_mcp_server=Mock())
    stub("api.mcp.auth", mcp_auth=Mock())
    stub("api.session", SessionState=lambda: SimpleNamespace(session=session))
    stub("api.rest")
    stub("api.rest.routers", lock=MagicMock())
    stub("fastapi", FastAPI=object, HTTPException=Exception)
    stub("fastapi.concurrency", run_in_threadpool=Mock())
    stub("mcp")
    stub("mcp.server", Server=object)
    stub("mcp.server.streamable_http_manager", StreamableHTTPSessionManager=object)
    stub("mcp.types", Tool=SimpleNamespace, TextContent=SimpleNamespace,
         ResourceTemplate=SimpleNamespace, TextResourceContents=SimpleNamespace)
    stub("pydantic", AnyUrl=object)
    stub("starlette")
    stub("starlette.requests", Request=object)
    stub("starlette.responses", Response=object)
    stub("vyos")
    stub("vyos.configsession", ConfigSessionError=ConfigSessionError)
    stub("vyos.utils")
    strip = stub("vyos.utils.strip_config")

    def load(name):
        full = f"api.mcp.{name}"
        monkeypatch.delitem(sys.modules, full, raising=False)
        try:
            return importlib.import_module(full)
        finally:
            sys.modules.pop(full, None)

    return load, session, strip


@pytest.mark.parametrize(("handler", "args", "method", "expected"), [
    ("_manage_system_image", {"action": "set", "name": "example"}, "set_default_image", "example"),
    ("_save_configuration", {}, "save_config", "/config/config.boot"),
])
def test_write_tool_preserves_session_error(mcp_api, handler, args, method, expected):
    load, session, _ = mcp_api
    tool = getattr(load("tools"), handler)
    op = getattr(session, method)
    op.side_effect = ConfigSessionError("operation rejected")
    with pytest.raises(ValueError, match="operation rejected") as exc:
        tool(args)
    op.assert_called_once_with(expected)
    assert exc.value.__cause__ is op.side_effect


@pytest.mark.parametrize(("handler", "verb"), [
    ("_reboot_system", "reboot"),
    ("_poweroff_system", "poweroff"),
])
def test_reboot_and_poweroff_enforce_op_policy(mcp_api, op_policy, monkeypatch, handler, verb):
    load, session, _ = mcp_api
    session.get_session_env.return_value = {"VYATTA": "1"}
    run = Mock(return_value="scheduled")
    monkeypatch.setattr(op_policy, "run_op_command", run)
    tool = getattr(load("tools"), handler)

    for args in ({}, {"path": None}, {"path": []}):
        assert tool(args) == "scheduled"
        assert run.call_args.args == ([verb, "now"], {"VYATTA": "1"})

    assert tool({"path": ["in", "5"]}) == "scheduled"
    assert run.call_args.args == ([verb, "in", "5"], {"VYATTA": "1"})

    for bad in ({"path": ["in", "5;id"]}, {"path": ["in", "$(id)"]},
                {"path": "now"}, {"path": ["bogus"]}):
        with pytest.raises(ValueError):
            tool(bad)
    session.reboot.assert_not_called()
    session.poweroff.assert_not_called()


def test_failed_commit_discards_candidate_and_releases_lock(mcp_api):
    from api.rest.routers import lock

    load, session, _ = mcp_api
    tools = load("tools")
    session.commit.side_effect = ConfigSessionError("commit rejected")
    with pytest.raises(ValueError, match="commit rejected"):
        tools._modify_configuration({
            "operations": [{"op": "set", "path": ["system", "host-name"], "value": "test"}],
        })
    session.discard.assert_called_once_with()
    assert lock.mock_calls == [call.acquire(), call.release()]


@pytest.fixture
def op_policy(mcp_api):
    # Imported by name so tools/resources and the test share one module.
    mcp_api[0]
    module = importlib.import_module("api.mcp.op_policy")
    yield module
    sys.modules.pop("api.mcp.op_policy", None)


@pytest.mark.parametrize("path", [
    ["show", "file", "/etc/shadow"],
    ["show", "fil", "/etc/shadow"],
    ["show", "history"],
    ["show", "hist", "5"],
    ["show", "pki", "certificate", "c1", "private", "pem"],
    ["show", "pki", "cert", "c1", "pr", "pem"],
    ["show", "system", "commit", "diff", "0"],
    ["show", "system", "commit", "file", "0"],
    ["show", "tech-support", "report"],
    ["show", "vpn", "ike", "secrets"],
    ["show", "vpn", "ipsec", "state"],
    ["show", "interfaces", "openvpn", "vtun0", "user", "u", "mfa", "secret"],
    ["connect", "container", "c1"],
    ["connect", "tailscale"],
    ["execute", "shell", "vrf", "red"],
])
def test_secret_and_file_commands_are_refused(op_policy, path):
    with pytest.raises(ValueError, match="not available over MCP"):
        op_policy.check_op_path(path)


@pytest.mark.parametrize("value", [
    "1;id", "$(id)", "`id`", "1|id", "a&b", "a<b", "a b", "a\nb", "a'b", '"', "*", "-x", "", 5,
    "../../etc", "a/../../b",
])
def test_shell_syntax_and_traversal_are_refused(op_policy, value):
    for path in (["show", "log", "image", value], ["ping", value], ["ping", "192.0.2.1", "count", value]):
        with pytest.raises(ValueError, match="Illegal"):
            op_policy.check_op_path(path)


def test_allowed_commands_resolve_to_full_keywords(op_policy):
    check = op_policy.check_op_path
    assert check(["show", "int", "eth", "eth0", "br"]) == [
        "show", "interfaces", "ethernet", "eth0", "brief"]
    assert check(["show", "pki", "certificate", "private"]) == [
        "show", "pki", "certificate", "private"]    # a certificate of that name
    assert check(["ping", "2001:db8::1", "count", "3"]) == ["ping", "2001:db8::1", "count", "3"]
    assert check(["show", "vpn", "ike", "sa"]) == ["show", "vpn", "ike", "sa"]
    for bad in (["show", "con"], ["show", "nonsense"], [], None, "show"):
        with pytest.raises(ValueError):
            check(bad)


def test_abbreviated_configuration_is_still_redacted(mcp_api, op_policy, monkeypatch):
    load, _, _ = mcp_api
    tools = load("tools")
    redacted = Mock(return_value="redacted")
    monkeypatch.setattr(tools, "_redacted_show_configuration", redacted)
    monkeypatch.setattr(op_policy, "run_op_command", Mock(side_effect=AssertionError))
    for path in (["show", "conf", "comm"], ["show", "configuration", "commands"]):
        assert tools._execute_operational_command({"path": path}) == "redacted"
        redacted.assert_called_with(["commands"])
    tools._execute_operational_command({"path": ["show", "configuration", "service", "https"]})
    redacted.assert_called_with(["service", "https"])


def test_operational_resource_uses_the_tool_policy(mcp_api, op_policy, monkeypatch):
    load, _, _ = mcp_api
    monkeypatch.setitem(sys.modules, "api.mcp.tools", tools := load("tools"))
    redacted = Mock(return_value="redacted")
    monkeypatch.setattr(tools, "_redacted_show_configuration", redacted)
    run = Mock(return_value="output")
    monkeypatch.setattr(op_policy, "run_op_command", run)
    read = load("resources")._read_state_operational
    assert read("configuration/json") == "redacted"
    for uri in ("interfaces", "show/interfaces"):
        assert read(uri) == "output"
        assert run.call_args.args[0] == ["show", "interfaces"]
    for uri in ("file/%2Fetc%2Fshadow", "vpn/ike/secrets", "history/1%3Bid"):
        with pytest.raises(ValueError):
            read(uri)


def test_read_only_mode_refuses_other_verbs(mcp_api, op_policy, monkeypatch):
    load, _, _ = mcp_api
    tools = load("tools")
    handlers = {}

    class Server:
        def list_tools(self):
            return lambda f: f

        def call_tool(self):
            return lambda f: handlers.setdefault("call", f)

    tools.register_tools(Server(), read_only=True)
    for path in (["monitor", "log"], ["mon", "log"], ["restart", "ssh"]):
        with pytest.raises(ValueError, match="not allowed in read-only"):
            asyncio.run(handlers["call"](tools.TOOL_EXECUTE_OP, {"path": path}))


def test_op_command_time_and_output_are_bounded(op_policy, tmp_path, monkeypatch):
    wrapper = tmp_path / "wrapper"
    wrapper.write_text('#!/bin/sh\ncase $1 in\n'
                       'hang) echo first; sleep 60 & echo $! >"$2"; wait;;\n'
                       'flood) yes;;\nfail) echo why; exit 3;;\n*) echo ok;;\nesac\n')
    wrapper.chmod(0o755)
    monkeypatch.setattr(op_policy, "_WRAPPER", str(wrapper))
    run = op_policy.run_op_command
    assert run(["x"], None) == "ok\n"
    with pytest.raises(ValueError, match="why"):
        run(["fail"], None)
    pid = tmp_path / "pid"
    out = run(["hang", str(pid)], None, timeout=1)
    assert out.startswith("first") and "stopped after 1 seconds" in out
    # The whole group is gone, not only the shell (a zombie counts as gone).
    state = Path(f"/proc/{pid.read_text().strip()}/stat")
    time.sleep(0.2)
    assert not state.exists() or state.read_text().rsplit(")", 1)[1].split()[0] == "Z"
    out = run(["flood"], None, max_output=5000)
    assert "truncated at 5000 bytes" in out and len(out) < 5100


@pytest.mark.parametrize("args", [
    {"file": "/etc/cron.d/x"}, {"file": "--write-json-file=/x"}, {"file": "http://192.0.2.1/x"}])
def test_save_configuration_takes_no_destination(mcp_api, args):
    load, session, _ = mcp_api
    with pytest.raises(ValueError, match="takes no arguments"):
        load("tools")._save_configuration(args)
    session.save_config.assert_not_called()


def _request(headers, query=None):
    return SimpleNamespace(headers=headers, query_params=query or {})


def test_authentication_accepts_tokens_and_header_keys_only(mcp_api, monkeypatch):
    load, _, _ = mcp_api

    class Rejected(Exception):
        def __init__(self, status_code, detail):
            self.detail = detail

    def module(name, **attrs):
        m = ModuleType(name)
        m.__path__ = []
        vars(m).update(attrs)
        monkeypatch.setitem(sys.modules, name, m)

    fastapi = sys.modules["fastapi"]
    monkeypatch.setattr(fastapi, "HTTPException", Rejected)
    monkeypatch.setattr(fastapi, "Request", object, raising=False)
    monkeypatch.setattr(fastapi, "status", SimpleNamespace(HTTP_401_UNAUTHORIZED=401), raising=False)
    state = SimpleNamespace(keys=[{"id": "k", "key": "good"}, {"id": "rest", "key": "rk"}])
    monkeypatch.setattr(sys.modules["api.session"], "SessionState", lambda: state)
    module("api.rest.libs")
    module("api.rest.libs.token_auth",
           verify_token=lambda t: "rest" if t == "rest-token" else None,
           verify_oidc_token=lambda t: "oidc-sub" if t == "oidc-token" else None)
    module("api.graphql")
    module("api.graphql.libs")

    def context(request):
        token = request.headers["Authorization"].split()[1]
        if token == "boom":
            raise RuntimeError("secret detail")
        return {"request": request, "user": "gql" if token == "gql-token" else None}

    module("api.graphql.libs.token_auth", get_user_context=context)
    auth = load("auth")

    def run(*args):
        return asyncio.run(auth.mcp_auth(_request(*args)))

    assert run({"Authorization": "Bearer rest-token"}) == "rest"
    assert run({"Authorization": "Bearer oidc-token"}) == "oidc-sub"
    assert run({"Authorization": "bearer gql-token"}) == "gql"
    assert run({"apikey": "good"}) == "k"
    for bad in (({"Authorization": "Bearer nope", "apikey": "good"},),
                ({"Authorization": "Bearer boom"},), ({"apikey": "bad"},),
                ({}, {"apikey": "good"}), ({},)):
        with pytest.raises(Rejected) as exc:
            run(*bad)
        assert "secret detail" not in exc.value.detail
    state.keys = [{"id": "k", "key": "good"}]
    with pytest.raises(Rejected):
        run({"Authorization": "Bearer rest-token"})
    state.keys = []
    with pytest.raises(Rejected):
        run({"apikey": "good"})


def test_open_session_does_not_replace_authentication(mcp_api, monkeypatch):
    load, _, _ = mcp_api
    routers = load("routers")

    class Rejected(Exception):
        status_code, detail = 401, "no"

    async def reject(_request):
        raise Rejected

    sent = Mock()

    async def respond(*_args):
        sent()

    monkeypatch.setattr(routers, "HTTPException", Rejected)
    monkeypatch.setattr(routers, "mcp_auth", reject)
    monkeypatch.setattr(routers, "Response", lambda *a, **k: respond)
    monkeypatch.setattr(routers, "StarletteRequest",
                        lambda *a: _request({"Mcp-Session-Id": "open"}))
    routers._session_manager = SimpleNamespace(_server_instances={"open": object()})
    assert asyncio.run(routers._mcp_auth_check({}, None, None)) is False
    sent.assert_called_once_with()


def test_reload_replaces_the_mount_and_stops_the_old_task(mcp_api, monkeypatch):
    load, _, _ = mcp_api
    routers = load("routers")
    monkeypatch.setattr(routers, "SessionState", lambda: SimpleNamespace(mcp_mode="read-only"))
    stopped = []

    class Manager:
        def __init__(self, **_):
            pass

        @asynccontextmanager
        async def run(self):
            try:
                yield
            finally:
                stopped.append(self)

    monkeypatch.setattr(routers, "StreamableHTTPSessionManager", Manager)
    handlers = {}

    class App:
        def __init__(self):
            self.router = SimpleNamespace(routes=[SimpleNamespace(path="/show")])

        def mount(self, path, entry):
            # Starlette's Mount drops the trailing slash.
            self.router.routes.append(SimpleNamespace(path=path.rstrip("/")))

        def add_event_handler(self, name, handler):
            handlers[name] = handler

    app = App()

    async def serve():
        handlers["startup"]()
        await asyncio.sleep(0)
        manager = routers._session_manager
        await handlers["shutdown"]()
        assert stopped[-1] is manager and routers._session_task is None

    for _ in range(3):
        routers.mcp_init(app)
        assert [r.path for r in app.router.routes] == ["/show", "/mcp"]
        asyncio.run(serve())
    assert len(set(map(id, stopped))) == 3


def test_redaction_failure_falls_back_to_full_redaction(mcp_api):
    load, _, strip = mcp_api
    strip.__prepare_secret_paths = Mock(return_value=[{"path": ["password"]}])
    strip.__secret_paths = []
    strip.__strip_private = Mock(side_effect=RuntimeError("test redactor failed"))
    strip.__anonymize_password = Mock()
    strip.strip_config_tree = Mock(side_effect=lambda tree: tree.update(password="<REDACTED>"))
    config = {"password": "test value"}
    assert load("redaction").strip_mcp_secrets(config) == {"password": "<REDACTED>"}
    strip.strip_config_tree.assert_called_once_with(config)


def test_session_manager_propagates_cancellation_after_cleanup(mcp_api):
    load, _, _ = mcp_api
    routers = load("routers")

    async def run():
        entered = asyncio.Event()
        exited = asyncio.Event()

        @asynccontextmanager
        async def context():
            entered.set()
            try:
                yield
            finally:
                exited.set()

        routers._session_manager = SimpleNamespace(run=context)
        task = asyncio.create_task(routers._run_session_manager())
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert exited.is_set()

    asyncio.run(run())


def test_config_path_valid_rejects_unknown_nodes_and_handles_tags(monkeypatch):
    xml_ref = ModuleType("vyos.xml_ref")
    ref = {
        "system": {
            "node_data": {"node_type": "node"},
            "host-name": {"node_data": {"node_type": "leaf", "valueless": False}},
        },
        "interfaces": {
            "node_data": {"node_type": "node"},
            "ethernet": {
                "node_data": {"node_type": "tag"},
                "address": {"node_data": {"node_type": "leaf", "multi": True, "valueless": False}},
                "offload": {
                    "node_data": {"node_type": "node"},
                    "ipv4": {"node_data": {"node_type": "leaf", "valueless": True}},
                },
            },
        },
    }
    xml_ref.load_reference = lambda: SimpleNamespace(ref=ref)
    xml_ref.load_op_reference = lambda: SimpleNamespace(op_ref={})
    monkeypatch.setitem(sys.modules, "vyos.xml_ref", xml_ref)

    spec = importlib.util.spec_from_file_location("mcp_schema_real", API / "mcp/schema.py")
    schema = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(schema)

    assert schema.config_path_valid(["system", "host-name"])
    assert schema.config_path_valid(["system", "host-name", "rtr1"])
    assert schema.config_path_valid(["interfaces", "ethernet", "eth3"])
    assert schema.config_path_valid(["interfaces", "ethernet", "eth3", "address", "192.0.2.1/24"])
    assert schema.config_path_valid(["interfaces", "ethernet", "eth3", "offload", "ipv4"])
    for invalid in (
        [],
        None,
        "system",
        ["bogus"],
        ["system", "bogus"],
        ["system", "host-name", "rtr1", "extra"],
        ["interfaces", "ethernet", "eth3", "bogus"],
        ["interfaces", "ethernet", "eth3", "offload", "ipv4", "extra"],
        ["interfaces", "ethernet", "eth3", "offload", "ipv5"],
    ):
        assert not schema.config_path_valid(invalid), invalid
