"""Verify MCP error handling without a running HTTP server or config session."""

import asyncio
from contextlib import asynccontextmanager
import importlib
import os
from pathlib import Path
import runpy
import stat
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call

import pytest

pytestmark = pytest.mark.host
API = Path(__file__).resolve().parents[1] / "data/vyos-1x-files/src/services/api"


def test_stdio_config_files_are_group_writable_but_not_public(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "board/scripts/mcp-stdio-endpoint.py"
    prepare = runpy.run_path(str(script))["_prepare_config_access"]
    monkeypatch.setattr("grp.getgrnam", lambda name: SimpleNamespace(gr_gid=123))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(os, "getgid", lambda: 123)
    previous = os.umask(0o022)
    try:
        prepare()
        config = tmp_path / "candidate"
        config.write_text("test\n")
    finally:
        os.umask(previous)
    assert stat.S_IMODE(config.stat().st_mode) == 0o660


class ConfigSessionError(Exception):
    pass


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
    stub("api.mcp.schema", config_path_valid=lambda path: path == ["system", "host-name"])
    stub("api.mcp.server", create_mcp_server=Mock())
    stub("api.mcp.auth", mcp_auth=Mock())
    stub("api.session", SessionState=lambda: SimpleNamespace(session=session))
    stub("api.rest")
    stub("api.rest.routers", lock=Mock())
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
    ("_reboot_system", {}, "reboot", ["now"]),
    ("_poweroff_system", {}, "poweroff", ["now"]),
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


def test_operational_resource_preserves_session_error(mcp_api):
    load, session, _ = mcp_api
    session.show.side_effect = ConfigSessionError("show rejected")
    with pytest.raises(ValueError, match="show rejected") as exc:
        load("resources")._read_state_operational("/show/interfaces")
    session.show.assert_called_once_with(["show", "interfaces"])
    assert exc.value.__cause__ is session.show.side_effect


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
