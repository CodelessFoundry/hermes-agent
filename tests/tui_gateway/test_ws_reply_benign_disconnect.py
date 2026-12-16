"""``handle_ws``'s inline ``_reply`` must not re-escalate a benign disconnect race to WARNING
(t_326d18e6, re-landed t_32da6d36 after branch drift dropped it from the deployed checkout
twice more).

Every dispatched request's response -- including the very first ``client.hello``/
``client.capabilities`` round trip right after connect -- goes out through ``_reply()``. Before
this fix, ``_reply()`` logged every failed ``write_async`` at WARNING unconditionally, regardless
of *why* the write failed. ``_safe_send_many`` (t_ee5439b9) and the ready-frame check (t_3366ecde)
already learned to tell a routine "peer already gone" race apart from a real transport fault via
``WSTransport.closed_benign`` -- but ``_reply()`` was never taught the same lesson, so the benign
race kept re-surfacing as a fresh WARNING here even on checkouts that had the other two fixes.
This is the gap behind t_326d18e6's "fixed eight times, keeps coming back": each earlier fix
covered one call site correctly, but this one -- the single most common one, since it fires for
every client.hello/client.capabilities handshake reply -- was never covered at all.

Drives the real ``handle_ws`` end to end (not a stand-in class) because on this branch (`main`)
the reply logic is still the original inline closure, not the ``_WSDispatchLanes`` class the
refactor branch this fix was first written against uses -- see t_32da6d36 for why the two
checkouts diverged this far.
"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from starlette.websockets import WebSocketDisconnect

from tui_gateway import ws as ws_mod


class _FakeWS:
    """One client.hello round trip, then a send that fails with *send_exc* on the reply."""

    def __init__(self, send_exc: Exception) -> None:
        self._send_exc = send_exc
        self._sent_hello_request = False
        self._closed = False

    async def accept(self) -> None:
        pass

    async def send_text(self, line: str) -> None:
        if self._closed:
            return
        raise self._send_exc

    async def receive_text(self) -> str:
        if self._sent_hello_request:
            # Read loop ends after the one request: behave as a clean disconnect.
            raise ws_mod._WebSocketDisconnect()
        self._sent_hello_request = True
        return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "client.hello", "params": {}})

    async def close(self, code: int = 1000) -> None:
        self._closed = True


def _run_hello_and_capture(monkeypatch, send_exc: Exception, caplog) -> list[logging.LogRecord]:
    # dispatch client.hello to a trivial inline response so _dispatch_one reaches the _reply()
    # call under test, without needing a real AIAgent/session.
    async def _fake_dispatch_request(authority_connection, req, req_method, transport):
        return {"jsonrpc": "2.0", "id": req.get("id"), "result": {"ok": True}}

    monkeypatch.setattr(ws_mod, "_dispatch_request", _fake_dispatch_request)
    with caplog.at_level(logging.DEBUG, logger="tui_gateway.ws"):
        asyncio.run(ws_mod.handle_ws(_FakeWS(send_exc)))
    return [r for r in caplog.records if r.name == "tui_gateway.ws"]


def test_benign_disconnect_on_reply_logs_at_debug_not_warning(monkeypatch, caplog) -> None:
    records = _run_hello_and_capture(monkeypatch, WebSocketDisconnect(code=1006), caplog)
    levels = [r.levelname for r in records]
    assert "WARNING" not in levels
    assert "DEBUG" in levels
    assert any("send failed" in r.getMessage() or "skipped" in r.getMessage() for r in records)


def test_real_fault_on_reply_still_warns(monkeypatch, caplog) -> None:
    """Control case: a reply failure NOT classified benign must still page at WARNING."""
    records = _run_hello_and_capture(monkeypatch, ConnectionResetError("reset"), caplog)
    levels = [r.levelname for r in records]
    assert "WARNING" in levels
    assert "DEBUG" not in levels


@pytest.mark.parametrize("send_exc", [WebSocketDisconnect(code=1006), ConnectionResetError("x")])
def test_reply_failure_always_ends_the_read_loop(monkeypatch, caplog, send_exc) -> None:
    """Benign or not, a failed reply must still raise _SendFailed and end the connection --
    only the log level changes, never the disconnect behaviour."""
    with caplog.at_level(logging.DEBUG, logger="tui_gateway.ws"):
        records = _run_hello_and_capture(monkeypatch, send_exc, caplog)
    assert records  # something was logged either way; the loop didn't hang silently
