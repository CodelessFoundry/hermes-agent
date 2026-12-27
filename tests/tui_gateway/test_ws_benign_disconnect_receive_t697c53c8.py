"""Benign disconnect classification must cover BOTH send and receive races (t_697c53c8, 26 Dec 2026).

t_326d18e6 taught the send-side paths (``_safe_send_many``, ``_WSDispatchLanes.reply``, the ready-
frame check) to downgrade a routine "peer already gone" race to DEBUG via ``WSTransport.closed_benign``
-- but that fix (and the receive-side half below) has repeatedly been dropped from the live deploy
checkout by later branch-divergence resets / ``hermes update`` merges (t_ee5439b9, t_326d18e6,
t_697c53c8 all re-landed the same thing). This test pins the receive-side half that was never covered
before t_697c53c8: Starlette's ``WebSocketDisconnected`` (a RuntimeError subclass, NOT
``WebSocketDisconnect``) raised by ``receive_text()`` when a concurrent send already flipped the
socket to DISCONNECTED. If a future merge drops this again, this test fails loudly instead of
waiting for a profile's TUI logs to flood WARNING/ERROR again.

Ported onto main (t_56bcfede, 27 Dec 2026) from the detached-HEAD-only commit a3ab4f9fd4c that
introduced it -- main's own classifier kept its original name (``_is_benign_disconnect_send_error``)
rather than a3ab's rename to ``_is_benign_disconnect_error``, to avoid touching the existing
``test_ws_benign_disconnect_log_level.py`` import. See
``references/ws-benign-disconnect-detached-head.md`` for why this is a port, not a merge.
"""

from __future__ import annotations

import pytest

from tui_gateway.ws import _is_benign_disconnect_send_error, _WebSocketDisconnect, _WebSocketDisconnected

# This venv's pinned starlette may predate WebSocketDisconnected (ws.py falls back to an unreachable
# sentinel class at import time in that case -- see the try/except around the import in ws.py). When
# that happens the receive-side half of this classifier can't be exercised meaningfully here; the
# deployed install's venv (checked live for t_697c53c8) does have it.
_HAS_DISCONNECTED = _WebSocketDisconnected.__module__ == "starlette.websockets"


def test_classifier_still_covers_disconnect_and_asgi_close() -> None:
    assert _is_benign_disconnect_send_error(_WebSocketDisconnect(1000, ""))
    assert _is_benign_disconnect_send_error(RuntimeError('Unexpected ASGI message "websocket.send", after close'))
    assert not _is_benign_disconnect_send_error(RuntimeError("some other transport fault"))
    assert not _is_benign_disconnect_send_error(ValueError("not even a RuntimeError"))


@pytest.mark.skipif(not _HAS_DISCONNECTED, reason="this venv's starlette predates WebSocketDisconnected")
def test_classifier_covers_disconnected_receive_race() -> None:
    assert _is_benign_disconnect_send_error(
        _WebSocketDisconnected('WebSocket is not connected. Need to call "accept" first.')
    )


def test_classifier_does_not_flag_unrelated_exceptions() -> None:
    assert not _is_benign_disconnect_send_error(ConnectionResetError("reset"))
    assert not _is_benign_disconnect_send_error(OSError("broken pipe"))
