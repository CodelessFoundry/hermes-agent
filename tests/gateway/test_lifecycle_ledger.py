"""Tests for gateway.lifecycle_ledger — unclean-shutdown detection (NS-608).

The ledger is a tiny sentinel state machine:
``record_startup`` claims ``state/gateway.lifecycle.json`` as
``phase=running``; every exit path calls ``mark_exited``; the next boot's
``record_startup``/``detect_unclean_exit`` reports a still-``running``
sentinel from a dead process as an unclean death (SIGKILL / OOM / VM loss)
and enriches the report with the last heartbeat's memory sample.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from gateway import lifecycle_ledger
from gateway.lifecycle_ledger import (
    detect_unclean_exit,
    get_lifecycle_sentinel_path,
    mark_exited,
    read_prior_exit_label,
    record_startup,
    sample_memory,
)


class _FakeCompletedProcess:
    """Minimal stand-in for ``subprocess.CompletedProcess`` — only the two attributes
    ``_systemd_exit_reason`` reads."""

    def __init__(self, returncode: int, stdout: str) -> None:
        self.returncode = returncode
        self.stdout = stdout


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DEAD_PID = 2 ** 22 + 12345  # beyond default pid_max on Linux; never alive


def _write_sentinel(home: Path, payload: dict) -> Path:
    path = get_lifecycle_sentinel_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _read_sentinel(home: Path) -> dict:
    return json.loads(get_lifecycle_sentinel_path(home).read_text(encoding="utf-8"))


def _write_heartbeat(home: Path, payload: dict) -> Path:
    path = home / "state" / "gateway.heartbeat"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _exit_diag_records(home: Path) -> list[dict]:
    path = home / "logs" / "gateway-exit-diag.log"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# ---------------------------------------------------------------------------
# sample_memory
# ---------------------------------------------------------------------------


@pytest.mark.platforms("linux")  # /proc is Linux-only
def test_sample_memory_has_expected_keys_on_linux() -> None:
    sample = sample_memory()
    assert sample.get("rss_kib", 0) > 0
    assert sample.get("mem_total_kib", 0) > 0
    assert "mem_available_kib" in sample


# ---------------------------------------------------------------------------
# First boot / clean lifecycle
# ---------------------------------------------------------------------------


def test_first_boot_reports_nothing_and_claims_sentinel(tmp_path: Path) -> None:
    assert record_startup(home=tmp_path) is None
    sentinel = _read_sentinel(tmp_path)
    assert sentinel["phase"] == "running"
    assert sentinel["pid"] == os.getpid()
    assert "start_time" in sentinel


def test_clean_exit_then_boot_reports_nothing(tmp_path: Path) -> None:
    record_startup(home=tmp_path)
    mark_exited(0, reason="graceful_shutdown", home=tmp_path)

    sentinel = _read_sentinel(tmp_path)
    assert sentinel["phase"] == "exited"
    assert sentinel["exit_code"] == 0
    assert sentinel["exit_reason"] == "graceful_shutdown"

    assert record_startup(home=tmp_path) is None
    assert _exit_diag_records(tmp_path) == []


# ---------------------------------------------------------------------------
# Unclean-death detection
# ---------------------------------------------------------------------------


def test_running_sentinel_from_dead_pid_is_unclean(tmp_path: Path) -> None:
    _write_sentinel(tmp_path, {
        "phase": "running",
        "pid": _DEAD_PID,
        "start_time": 1000.0,
        "started_at": "2026-07-11T04:30:00+00:00",
    })

    evidence = detect_unclean_exit(home=tmp_path)
    assert evidence is not None
    assert evidence["prior_pid"] == _DEAD_PID
    assert evidence["prior_started_at"] == "2026-07-11T04:30:00+00:00"


def test_record_startup_persists_unclean_report_and_reclaims(tmp_path: Path) -> None:
    _write_sentinel(tmp_path, {
        "phase": "running",
        "pid": _DEAD_PID,
        "start_time": 1000.0,
        "started_at": "2026-07-11T04:30:00+00:00",
    })

    evidence = record_startup(home=tmp_path)
    assert evidence is not None

    records = _exit_diag_records(tmp_path)
    assert len(records) == 1
    assert records[0]["tag"] == "gateway.previous_unclean_exit"
    assert records[0]["prior_pid"] == _DEAD_PID
    assert records[0]["pid"] == os.getpid()

    # Sentinel reclaimed for the new life.
    sentinel = _read_sentinel(tmp_path)
    assert sentinel["phase"] == "running"
    assert sentinel["pid"] == os.getpid()




def test_record_startup_carries_unclean_flags_onto_new_sentinel(
    tmp_path: Path,
) -> None:
    """The unclean-death verdict must survive on the reclaimed sentinel so
    /api/status can surface "restarted after (suspected) OOM" (NS-656)."""
    _write_sentinel(tmp_path, {
        "phase": "running",
        "pid": _DEAD_PID,
        "start_time": 1000.0,
        "started_at": "2026-07-11T04:30:00+00:00",
    })
    # Last heartbeat shows near-exhausted memory → suspected OOM.
    from gateway.shutdown_watchdog import get_loop_heartbeat_path

    hb_path = get_loop_heartbeat_path(tmp_path)
    hb_path.parent.mkdir(parents=True, exist_ok=True)
    hb_path.write_text(json.dumps({
        "pid": _DEAD_PID,
        "updated_at": "2026-07-11T05:00:00+00:00",
        "mem": {"mem_total_kib": 1024 * 1024, "mem_available_kib": 20 * 1024},
    }), encoding="utf-8")

    evidence = record_startup(home=tmp_path)
    assert evidence is not None
    assert evidence.get("suspected_oom") is True

    sentinel = _read_sentinel(tmp_path)
    assert sentinel["phase"] == "running"
    assert sentinel["prior_unclean_exit"] is True
    assert sentinel["prior_suspected_oom"] is True


def test_record_startup_clean_boot_has_no_prior_flags(tmp_path: Path) -> None:
    _write_sentinel(tmp_path, {
        "phase": "exited",
        "pid": _DEAD_PID,
        "exit_code": 0,
        "exit_reason": "graceful_shutdown",
    })
    assert record_startup(home=tmp_path) is None
    sentinel = _read_sentinel(tmp_path)
    assert sentinel["phase"] == "running"
    assert "prior_unclean_exit" not in sentinel
    assert "prior_suspected_oom" not in sentinel


# ---------------------------------------------------------------------------
# Takeover ownership guard on mark_exited
# ---------------------------------------------------------------------------


def test_mark_exited_leaves_pid_none_sentinel_alone(tmp_path: Path) -> None:
    """A sentinel with pid=None has unknown ownership — mark_exited must not
    clobber it with a clean-exit claim it cannot prove is its own."""
    _write_sentinel(tmp_path, {"phase": "running", "pid": None, "start_time": 2000.0})
    mark_exited(0, reason="graceful_shutdown", home=tmp_path)
    sentinel = _read_sentinel(tmp_path)
    assert sentinel["phase"] == "running"
    assert sentinel["pid"] is None


# ---------------------------------------------------------------------------
# read_prior_exit_label (container-boot annotation)
# ---------------------------------------------------------------------------


def test_prior_exit_label_survives_corrupt_sentinel(tmp_path: Path) -> None:
    path = get_lifecycle_sentinel_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("garbage", encoding="utf-8")
    assert read_prior_exit_label(tmp_path) == "unknown"


# ---------------------------------------------------------------------------
# _systemd_exit_reason — real termination cause instead of the generic SIGKILL/
# OOM/VM-death enumeration (t_13a3e1a6)
# ---------------------------------------------------------------------------


def _write_cgroup(tmp_path: Path, unit: str = "hermes-gateway.service") -> Path:
    path = tmp_path / "cgroup"
    path.write_text(f"0::/user.slice/user-1000.slice/{unit}\n", encoding="utf-8")
    return path


def test_systemd_exit_reason_none_when_not_under_systemd(monkeypatch) -> None:
    """No ``INVOCATION_ID`` (not a systemd unit, or at least not directly) → no claim made."""
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    assert lifecycle_ledger._systemd_exit_reason() is None


def test_systemd_exit_reason_none_when_unit_undeterminable(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("INVOCATION_ID", "test-invocation")
    monkeypatch.setattr(lifecycle_ledger, "_PROC_SELF_CGROUP", tmp_path / "missing-cgroup")
    assert lifecycle_ledger._systemd_exit_reason() is None


def test_systemd_exit_reason_classifies_core_dump(monkeypatch, tmp_path: Path) -> None:
    """A SIGSEGV core-dump (t_11def4b7's real Dec 10 incident) classifies by name, not just a number."""
    monkeypatch.setenv("INVOCATION_ID", "test-invocation")
    monkeypatch.setattr(lifecycle_ledger, "_PROC_SELF_CGROUP", _write_cgroup(tmp_path))
    monkeypatch.setattr(
        lifecycle_ledger.subprocess, "run",
        lambda *a, **k: _FakeCompletedProcess(0, "Result=core-dump\nExecMainCode=dumped\nExecMainStatus=11\n"),
    )
    reason = lifecycle_ledger._systemd_exit_reason()
    assert reason is not None
    assert reason["unit"] == "hermes-gateway.service"
    assert "SIGSEGV" in reason["classification"]
    assert "status=11" in reason["classification"]


def test_systemd_exit_reason_classifies_oom_kill(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("INVOCATION_ID", "test-invocation")
    monkeypatch.setattr(lifecycle_ledger, "_PROC_SELF_CGROUP", _write_cgroup(tmp_path))
    monkeypatch.setattr(
        lifecycle_ledger.subprocess, "run",
        lambda *a, **k: _FakeCompletedProcess(0, "Result=oom-kill\nExecMainCode=killed\nExecMainStatus=9\n"),
    )
    reason = lifecycle_ledger._systemd_exit_reason()
    assert reason is not None
    assert "OOM" in reason["classification"]


def test_systemd_exit_reason_none_on_clean_result(monkeypatch, tmp_path: Path) -> None:
    """A unit that has since cycled cleanly (Result=success) has nothing left to say — the
    generic enumeration, not a stale/wrong claim, must win."""
    monkeypatch.setenv("INVOCATION_ID", "test-invocation")
    monkeypatch.setattr(lifecycle_ledger, "_PROC_SELF_CGROUP", _write_cgroup(tmp_path))
    monkeypatch.setattr(
        lifecycle_ledger.subprocess, "run",
        lambda *a, **k: _FakeCompletedProcess(0, "Result=success\nExecMainCode=exited\nExecMainStatus=0\n"),
    )
    assert lifecycle_ledger._systemd_exit_reason() is None


def test_systemd_exit_reason_none_when_systemctl_fails(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("INVOCATION_ID", "test-invocation")
    monkeypatch.setattr(lifecycle_ledger, "_PROC_SELF_CGROUP", _write_cgroup(tmp_path))
    monkeypatch.setattr(lifecycle_ledger.subprocess, "run", lambda *a, **k: _FakeCompletedProcess(1, ""))
    assert lifecycle_ledger._systemd_exit_reason() is None


def test_report_unclean_exit_prints_systemd_cause_not_generic_enumeration(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    """End-to-end: when systemd has a real cause, the WARNING text carries it instead of the
    generic SIGKILL/OOM/VM-death enumeration — the actual ask in t_13a3e1a6."""
    _write_sentinel(tmp_path, {
        "phase": "running", "pid": _DEAD_PID, "start_time": 1000.0,
        "started_at": "2026-07-11T04:30:00+00:00",
    })
    monkeypatch.setattr(
        lifecycle_ledger, "_systemd_exit_reason",
        lambda: {"unit": "hermes-gateway.service", "systemd_result": "core-dump",
                 "exec_main_code": "dumped", "exec_main_status": 11,
                 "classification": "core-dump (SIGSEGV, status=11)"},
    )
    with caplog.at_level("WARNING", logger="gateway.lifecycle_ledger"):
        evidence = record_startup(home=tmp_path)
    assert evidence is not None
    assert evidence["systemd_exit_reason"]["classification"] == "core-dump (SIGSEGV, status=11)"
    warning_text = next(r.message for r in caplog.records if "exited UNCLEANLY" in r.message)
    assert "core-dump (SIGSEGV, status=11)" in warning_text
    assert "SIGKILL / OOM / VM death" not in warning_text  # real cause replaces the guesswork
    assert "suspected_oom=False" in warning_text  # point 1: still surfaced alongside


def test_report_unclean_exit_falls_back_to_generic_enumeration_without_systemd(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    """No systemd signal available (off-systemd, or overwritten by a later clean cycle) →
    the historic generic enumeration still fires, unchanged, rather than going silent."""
    _write_sentinel(tmp_path, {
        "phase": "running", "pid": _DEAD_PID, "start_time": 1000.0,
        "started_at": "2026-07-11T04:30:00+00:00",
    })
    monkeypatch.setattr(lifecycle_ledger, "_systemd_exit_reason", lambda: None)
    with caplog.at_level("WARNING", logger="gateway.lifecycle_ledger"):
        record_startup(home=tmp_path)
    warning_text = next(r.message for r in caplog.records if "exited UNCLEANLY" in r.message)
    assert "SIGKILL / OOM / VM death" in warning_text
    assert "suspected_oom=False" in warning_text


def test_sentinel_carries_process_birth_through_exit(tmp_path: Path, monkeypatch) -> None:
    """The running sentinel stamps the process ``create_time`` (psutil birth, not the later ledger
    claim) and the exited sentinel keeps it, so the Windows start attestation can match a clean
    exit by incarnation, not by reusable PID (#110020)."""
    monkeypatch.setattr("hermes_cli.process_identity._process_create_time", lambda pid=None: 1234.5)
    record_startup(home=tmp_path)
    running = json.loads(get_lifecycle_sentinel_path(tmp_path).read_text(encoding="utf-8"))
    assert running["create_time"] == 1234.5
    mark_exited(0, reason="graceful_shutdown", home=tmp_path)
    exited = json.loads(get_lifecycle_sentinel_path(tmp_path).read_text(encoding="utf-8"))
    assert exited["phase"] == "exited"
    assert (exited["start_time"], exited["create_time"]) == (running["start_time"], 1234.5)


def test_replace_handover_is_not_a_death_and_pid_reuse_is(tmp_path: Path, monkeypatch) -> None:
    """The live-owner guard compares the sentinel's psutil ``create_time`` with the live PID's
    (same producer, epoch seconds). The ledger's ``start_time`` (claim time) is never compared
    with ``get_process_start_time`` (proc ticks / centiseconds): that comparison could not match,
    so a ``--replace`` handover was reported as an unclean death."""
    monkeypatch.setattr("gateway.status._pid_exists", lambda pid: True)
    monkeypatch.setattr("hermes_cli.process_identity._process_create_time", lambda pid=None: 5000.0)
    live = {"phase": "running", "pid": 4242, "start_time": 5003.7, "started_at": "x"}

    _write_sentinel(tmp_path, {**live, "create_time": 5000.0})
    assert detect_unclean_exit(home=tmp_path) is None  # same incarnation still alive: handover

    _write_sentinel(tmp_path, {**live, "create_time": 4000.0})
    assert detect_unclean_exit(home=tmp_path) is not None  # PID reused by another process: death

    # Pre-stamp sentinel (no create_time): the owner was born before it claimed; a reuser after.
    _write_sentinel(tmp_path, live)  # birth 5000.0 <= claim 5003.7 → owner
    assert detect_unclean_exit(home=tmp_path) is None
    _write_sentinel(tmp_path, {**live, "start_time": 4000.0})  # born after the claim → reuser → death
    assert detect_unclean_exit(home=tmp_path) is not None
