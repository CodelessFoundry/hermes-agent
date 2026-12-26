"""Benign disconnect classification must cover BOTH send and receive races (t_697c53c8, 26 Dec 2026).

t_326d18e6 taught the send-side paths (``_safe_send_many``, ``_WSDispatchLanes.reply``, the ready-
frame check) to downgrade a routine "peer already gone" race to DEBUG via ``WSTransport.closed_benign``
— but that fix has now been silently dropped from the live checkout by a later ``hermes update`` merge
at least twice (t_ee5439b9's re-land, then again before t_697c53c8). This test pins the fix AND the
receive-side half that was never covered before this card: Starlette's ``WebSocketDisconnected`` (a
RuntimeError subclass, NOT ``WebSocketDisconnect``) raised by ``receive_text()`` when a concurrent send
already flipped the socket to DISCONNECTED. If a future merge drops either half again, this test fails
loudly instead of waiting for Ray's sec-profile logs to flood WARNING/ERROR again.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from tui_gateway.ws import (
    _is_benign_disconnect_error,
    _SendFailed,
    _WebSocketDisconnect,
    _WebSocketDisconnected,
    _WSDispatchLanes,
    WSTransport,
)

# This venv's pinned starlette may predate WebSocketDisconnected (ws.py falls back to an unreachable
# sentinel class at import time in that case — see the try/except around the import in ws.py). When
# that happens the receive-side half of this classifier can't be exercised meaningfully here;
# the deployed install's venv (checked live for t_697c53c8) does have it.
_HAS_DISCONNECTED = _WebSocketDisconnected.__module__ == "starlette.websockets"


def test_classifier_covers_disconnect() -> None:
    assert _is_benign_disconnect_error(_WebSocketDisconnect(1000, ""))
    assert _is_benign_disconnect_error(RuntimeError('Unexpected ASGI message "websocket.send", after close'))
    assert not _is_benign_disconnect_error(RuntimeError("some other transport fault"))
    assert not _is_benign_disconnect_error(ValueError("not even a RuntimeError"))


@pytest.mark.skipif(not _HAS_DISCONNECTED, reason="this venv's starlette predates WebSocketDisconnected")
def test_classifier_covers_disconnected() -> None:
    assert _is_benign_disconnect_error(_WebSocketDisconnected('WebSocket is not connected. Need to call "accept" first.'))


class _FakeWS:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    async def send_text(self, _payload: str) -> None:
        raise self._exc


def _make_transport(exc: Exception) -> WSTransport:
    loop = asyncio.get_event_loop()
    return WSTransport(_FakeWS(exc), loop, peer="10.2.2.240:54892")


async def _send_and_capture(exc: Exception, caplog) -> tuple[list[str], bool]:
    transport = _make_transport(exc)
    with caplog.at_level(logging.DEBUG, logger="tui_gateway.ws"):
        await transport._safe_send_many(["{}"])
    return [r.levelname for r in caplog.records if r.name == "tui_gateway.ws"], transport.closed_benign


@pytest.mark.skipif(not _HAS_DISCONNECTED, reason="this venv's starlette predates WebSocketDisconnected")
def test_disconnected_on_send_is_benign_debug_not_warning(caplog) -> None:
    levels, benign = asyncio.run(_send_and_capture(
        _WebSocketDisconnected('Cannot call "send" once a close message has been sent.'), caplog))
    assert benign is True
    assert "WARNING" not in levels
    assert "DEBUG" in levels


def test_real_fault_on_send_still_warns(caplog) -> None:
    levels, benign = asyncio.run(_send_and_capture(ConnectionResetError("real transport fault"), caplog))
    assert benign is False
    assert "WARNING" in levels


class _FakeTransportForReply:
    def __init__(self, *, write_ok: bool, benign: bool) -> None:
        self._write_ok = write_ok
        self.closed_benign = benign

    async def write_async(self, _frame: dict) -> bool:
        return self._write_ok


async def _reply_and_capture(transport: _FakeTransportForReply, caplog) -> list[str]:
    lanes = _WSDispatchLanes("10.2.2.240:54892")
    lanes.transport = transport
    with caplog.at_level(logging.DEBUG, logger="tui_gateway.ws"):
        with pytest.raises(_SendFailed):
            await lanes.reply({"jsonrpc": "2.0", "result": {}, "id": 1}, "send_failed_after_response",
                               "ws response send failed peer=%s id=%s method=%s",
                               lanes.peer, 1, "client.capabilities")
    return [r.levelname for r in caplog.records if r.name == "tui_gateway.ws"]


def test_reply_benign_disconnect_logs_debug_not_warning(caplog) -> None:
    levels = asyncio.run(_reply_and_capture(_FakeTransportForReply(write_ok=False, benign=True), caplog))
    assert "WARNING" not in levels
    assert "DEBUG" in levels


def test_reply_real_fault_still_warns(caplog) -> None:
    levels = asyncio.run(_reply_and_capture(_FakeTransportForReply(write_ok=False, benign=False), caplog))
    assert "WARNING" in levels
    assert "DEBUG" not in levels
