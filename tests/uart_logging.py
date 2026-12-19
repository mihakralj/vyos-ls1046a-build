import io
import threading

import pytest

from ask_orch import uart


@pytest.mark.host
def test_login_transmits_password_without_logging_it(monkeypatch):
    console = object.__new__(uart.Console)
    console.lock = threading.RLock()
    console.log_fp = io.BytesIO()
    console.buf = b""
    console.write_chunk_bytes = 0
    wire = io.BytesIO()
    console.ser = wire
    replies = iter((b"Password: ", b"vyos@router:~$ "))

    def pump(_timeout):
        console.buf = b"router login: "

    def expect(pattern, **_kwargs):
        reply = next(replies)
        match = pattern.search(reply)
        assert match is not None
        return match, reply

    monkeypatch.setattr(console, "_pump", pump)
    monkeypatch.setattr(console, "expect", expect)
    console.login("vyos", "test-password")

    assert wire.getvalue() == b"\nvyos\ntest-password\n"
    assert b"<SEND>vyos\n</SEND>" in console.log_fp.getvalue()
    assert b"test-password" not in console.log_fp.getvalue()
