"""Regression tests for raw lifecycle-guard reads of live SQLite files."""

from __future__ import annotations

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from cron import lifecycle_guard
from hermes_cli.sqlite_safe_read import connect_tracked


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm"])
def test_referenced_script_read_refuses_live_sqlite_connection(tmp_path, monkeypatch, suffix):
    db = tmp_path / "state.db"
    conn = connect_tracked(db)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE sample (value)")

        def must_not_read(*_args, **_kwargs):
            raise AssertionError("raw-opened a live SQLite database or sidecar")

        monkeypatch.setattr(lifecycle_guard, "_read_referenced_script_isolated", must_not_read)
        text, unsafe = lifecycle_guard._read_referenced_script(db.with_name(db.name + suffix))
        assert text is None
        assert unsafe is True
    finally:
        conn.close()


def test_stalled_script_read_does_not_block_an_unrelated_sqlite_connection(tmp_path, monkeypatch):
    script = tmp_path / "script.sh"
    script.write_text("echo ok\n", encoding="utf-8")
    entered, release = Event(), Event()
    read = lifecycle_guard._read_referenced_script_isolated

    def stall_read(*args, **kwargs):
        entered.set()
        assert release.wait(10), "test did not release the stalled reader"
        return read(*args, **kwargs)

    def open_ledger():
        conn = connect_tracked(tmp_path / "state.db")
        try:
            return conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()

    monkeypatch.setattr(lifecycle_guard, "_read_referenced_script_isolated", stall_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_read = pool.submit(lifecycle_guard._read_referenced_script, script)
        try:
            assert entered.wait(5)
            assert pool.submit(open_ledger).result(timeout=2) == (1,)
            assert not pending_read.done()
        finally:
            release.set()
        assert pending_read.result(timeout=5) == ("echo ok\n", False)


@pytest.mark.platforms("macos", "linux")
def test_isolated_read_does_not_drop_locks_when_connection_opens_after_check(tmp_path, monkeypatch):
    db = tmp_path / "state.db"
    initial = connect_tracked(db)
    initial.execute("CREATE TABLE sample (value)")
    initial.close()
    entered, release = Event(), Event()
    read = lifecycle_guard._read_referenced_script_isolated

    def pause_after_live_check(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return read(*args, **kwargs)

    monkeypatch.setattr(lifecycle_guard, "_read_referenced_script_isolated", pause_after_live_check)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending_read = pool.submit(lifecycle_guard._read_referenced_script, db)
        conn = None
        try:
            assert entered.wait(5)
            conn = connect_tracked(db, timeout=0)
            conn.execute("BEGIN EXCLUSIVE")
            release.set()
            # `db` is a real SQLite file, so its header always matches the reader's own
            # binary-magic sniff (script_reader.BINARY_MAGICS): it is data, never a script,
            # and the isolated read reports SKIP (`text=None, unsafe=False`), same as
            # test_offline_oversized_sqlite_file_is_not_a_referenced_script. What this test
            # cares about is that result(timeout=5) returns at all (the concurrent EXCLUSIVE
            # lock below does not block/hang the isolated read) and reports unsafe=False (not
            # the live-connection/time-limit refusal paths) -- not the specific tag.
            text, unsafe = pending_read.result(timeout=5)
            assert text is None and unsafe is False
            subprocess.run(
                [sys.executable, "-c", """
import sqlite3, sys
with sqlite3.connect(sys.argv[1], timeout=0) as conn:
    try:
        conn.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as exc:
        assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY
    else:
        raise AssertionError('raw reader dropped the parent process SQLite lock')
""", str(db)], check=True, capture_output=True, timeout=5,
            )
        finally:
            release.set()
            if conn is not None:
                conn.close()


def test_referenced_script_read_preserves_normal_script_behavior(tmp_path):
    script = tmp_path / "script.sh"
    script.write_text("echo ok\n", encoding="utf-8")
    text, unsafe = lifecycle_guard._read_referenced_script(script)

    assert text == "echo ok\n"
    assert unsafe is False


def test_invalid_referenced_script_path_is_still_tolerated():
    text, unsafe = lifecycle_guard._read_referenced_script(
        Path("/tmp/hermes\x00binary")
    )
    assert text is None
    assert unsafe is False


def test_offline_oversized_sqlite_file_is_not_a_referenced_script(tmp_path):
    """A SQLite database is data, not a script: it must be sniffed out by its magic
    header and skipped like any other binary format, never fail closed on size.

    A cron job routinely tells the agent to query its own state database with the
    `sqlite3 <path>` CLI (e.g. an intel-pipeline job reading its own intel.db); when the
    db exceeds the 1 MiB referenced-script cap, the guard must not treat the data file as
    an unscannable "script" and log/refuse on it (t_8db3f6ed).
    """
    db = tmp_path / "intel.db"
    # Real SQLite header followed by enough padding to clear the 1 MiB cap, so the old
    # behavior (fail closed on size) and the fixed behavior (skip as binary) are
    # distinguishable by more than just the header bytes.
    db.write_bytes(b"SQLite format 3\x00" + b"\x00" * (2 * 1024 * 1024))

    text, unsafe = lifecycle_guard._read_referenced_script(db)

    assert text is None
    assert unsafe is False


def test_offline_oversized_non_sqlite_file_still_fails_closed(tmp_path):
    """Control for the fix above: an oversized file that is NOT a recognized binary
    format (i.e. could plausibly be a real shell/Python script) must still fail closed,
    unchanged from before."""
    script = tmp_path / "big.sh"
    script.write_bytes(b"#!/bin/sh\n" + b"echo hi\n" * 200_000)

    text, unsafe = lifecycle_guard._read_referenced_script(script)

    assert text is None
    assert unsafe is True
