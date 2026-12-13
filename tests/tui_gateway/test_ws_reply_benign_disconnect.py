"""``_WSDispatchLanes.reply`` must not re-escalate a benign disconnect race to WARNING (t_326d18e6).

Every dispatched request's response — including the very first ``client.hello``/
``client.capabilities`` round trip right after connect — goes out through ``reply()``. Before this
fix, ``reply()`` logged every failed ``write_async`` at WARNING unconditionally, regardless of
*why* the write failed. ``_safe_send_many`` (t_ee5439b9) and the ready-frame check (t_3366ecde)
already learned to tell a routine "peer already gone" race apart from a real transport fault via
``WSTransport.closed_benign`` — but ``reply()`` was never taught the same lesson, so the benign
race kept re-surfacing as a fresh WARNING here even on branches that had the other two fixes.
This is the gap behind t_326d18e6's "fixed eight times, keeps coming back": each earlier fix
covered one call site correctly, but this one — the single most common one, since it fires for
every client.hello/client.capabilities handshake reply — was never covered at all.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from tui_gateway.ws import _SendFailed, _WSDispatchLanes


class _FakeTransport:
    """Mimics the two WSTransport attributes reply() reads: write_async's result and closed_benign."""

    def __init__(self, *, write_ok: bool, benign: bool) -> None:
        self._write_ok = write_ok
        self.closed_benign = benign

    async def write_async(self, frame: dict) -> bool:
        return self._write_ok


def _make_lanes(transport: _FakeTransport) -> _WSDispatchLanes:
    lanes = _WSDispatchLanes("10.2.2.240:54892")
    lanes.transport = transport
    return lanes


async def _reply_and_capture(transport: _FakeTransport, caplog) -> list[str]:
    lanes = _make_lanes(transport)
    with caplog.at_level(logging.DEBUG, logger="tui_gateway.ws"):
        with pytest.raises(_SendFailed):
            await lanes.reply({"jsonrpc": "2.0", "result": {}, "id": 1}, "send_failed_after_response",
                               "ws response send failed peer=%s id=%s method=%s",
                               lanes.peer, 1, "client.capabilities")
    return [r.levelname for r in caplog.records if r.name == "tui_gateway.ws"]


def test_benign_disconnect_reply_failure_logs_at_debug_not_warning(caplog) -> None:
    transport = _FakeTransport(write_ok=False, benign=True)
    levels = asyncio.run(_reply_and_capture(transport, caplog))
    assert "WARNING" not in levels
    assert "DEBUG" in levels


def test_real_fault_reply_failure_still_warns(caplog) -> None:
    """Control case: a reply failure NOT classified benign must still page at WARNING."""
    transport = _FakeTransport(write_ok=False, benign=False)
    levels = asyncio.run(_reply_and_capture(transport, caplog))
    assert "WARNING" in levels
    assert "DEBUG" not in levels


def test_successful_reply_never_logs_or_raises(caplog) -> None:
    transport = _FakeTransport(write_ok=True, benign=False)

    async def _run() -> None:
        lanes = _make_lanes(transport)  # needs a running loop (send_failed future)
        with caplog.at_level(logging.DEBUG, logger="tui_gateway.ws"):
            await lanes.reply({"jsonrpc": "2.0", "result": {}, "id": 1}, "send_failed_after_response",
                               "ws response send failed peer=%s id=%s method=%s",
                               lanes.peer, 1, "client.hello")

    asyncio.run(_run())
    assert [r for r in caplog.records if r.name == "tui_gateway.ws"] == []
