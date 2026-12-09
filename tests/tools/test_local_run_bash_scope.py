"""Tests for ``LocalEnvironment._run_bash`` systemd-scope isolation (t_da64e345).

7 Dec 2026: an unscoped ``pytest`` run via the FOREGROUND ``terminal`` tool grew to
~9.9GB RSS as a bare child of the gateway's own cgroup (``MemoryMax=infinity``) and
triggered a global kernel OOM that killed the whole gateway. ``#70716`` already fixed
this for BACKGROUND terminal executors (``ProcessRegistry.spawn_local`` wraps them in
a transient ``systemd-run --user --scope`` with its own ``MemoryMax``) — foreground
calls never went through that registry at all. These tests cover the new
``tools.process_registry.foreground_subprocess_scope_argv`` helper and its wiring into
``_run_bash``.
"""

import os
import platform
from unittest.mock import MagicMock, patch

import pytest

from tools.environments.local import LocalEnvironment
from tools import process_registry


def _make_local_env(env: dict) -> LocalEnvironment:
    """Construct a LocalEnvironment without running init_session (no bash)."""
    obj = LocalEnvironment.__new__(LocalEnvironment)
    obj.env = dict(env)
    obj.cwd = os.getcwd()
    return obj


# ---------------------------------------------------------------------------
# foreground_subprocess_scope_argv — pure unit tests, no subprocess spawned
# ---------------------------------------------------------------------------

class TestForegroundSubprocessScopeArgv:
    def test_wraps_when_supervised_and_available(self, monkeypatch):
        monkeypatch.setattr(process_registry, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(process_registry, "_systemd_run_user_scope_available", lambda: True)
        monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemd-run")

        argv, unit = process_registry.foreground_subprocess_scope_argv(
            ["/bin/bash", "-c", "pytest"], unit_suffix="fg-abc123")

        assert argv[0] == "/usr/bin/systemd-run"
        assert "--scope" in argv
        assert unit == "hermes-worker-fg-abc123.scope"
        properties = [argv[i + 1] for i, v in enumerate(argv[:-1]) if v == "--property"]
        assert "MemoryAccounting=yes" in properties
        memory_max = next(p for p in properties if p.startswith("MemoryMax="))
        # ~6 GiB ceiling, clamped to half of physical RAM — never zero/unbounded.
        assert 0 < int(memory_max.split("=", 1)[1]) <= 6 * 1024 * 1024 * 1024
        assert argv[-3:] == ["/bin/bash", "-c", "pytest"]

    def test_not_wrapped_when_not_supervised(self, monkeypatch):
        """CLI / non-gateway launch must never pay the systemd-run cost."""
        monkeypatch.setattr(process_registry, "_is_supervised_gateway_process", lambda: False)
        monkeypatch.setattr(process_registry, "_systemd_run_user_scope_available", lambda: True)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit = process_registry.foreground_subprocess_scope_argv(original, unit_suffix="fg-x")
        assert argv == original
        assert unit == ""

    def test_not_wrapped_when_systemd_run_unavailable(self, monkeypatch):
        monkeypatch.setattr(process_registry, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(process_registry, "_systemd_run_user_scope_available", lambda: False)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit = process_registry.foreground_subprocess_scope_argv(original, unit_suffix="fg-x")
        assert argv == original
        assert unit == ""

    def test_fails_open_when_binary_vanishes(self, monkeypatch):
        """Probe said yes, but shutil.which comes back empty between probe and build —
        must degrade to the unscoped argv, never raise and never block the command."""
        monkeypatch.setattr(process_registry, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(process_registry, "_systemd_run_user_scope_available", lambda: True)
        monkeypatch.setattr("shutil.which", lambda name: None)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit = process_registry.foreground_subprocess_scope_argv(original, unit_suffix="fg-x")
        assert argv == original
        assert unit == ""

    def test_not_linux_never_wraps(self, monkeypatch):
        monkeypatch.setattr(process_registry, "_IS_LINUX", False)
        monkeypatch.setattr(process_registry, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(process_registry, "_systemd_run_user_scope_available", lambda: True)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit = process_registry.foreground_subprocess_scope_argv(original, unit_suffix="fg-x")
        assert argv == original
        assert unit == ""


# ---------------------------------------------------------------------------
# _run_bash wiring — Popen never actually spawned (mocked)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(platform.system() == "Windows", reason="POSIX-only: systemd scopes")
class TestRunBashSystemdScopeWiring:
    def _patched_popen(self):
        captured = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = list(argv)
            captured["env"] = kwargs.get("env")
            proc = MagicMock()
            proc.pid = 9999
            return proc

        return fake_popen, captured

    def test_run_bash_wraps_in_scope_under_supervised_gateway(self, monkeypatch, tmp_path):
        env = _make_local_env({})
        env.cwd = str(tmp_path)
        fake_popen, captured = self._patched_popen()

        monkeypatch.setattr(
            "tools.environments.local._find_bash", lambda: "/bin/bash")
        # _make_run_env's PATH-scrubbing walks pm's installed-package store, which
        # resolves relative to this file's on-disk location — irrelevant to the
        # systemd-scope wiring under test and a known trap when running tests from
        # inside the real Hermes home tree (any ~/.hermes-rooted worktree included).
        monkeypatch.setattr(
            "tools.environments.local._make_run_env", lambda env: dict(env))
        monkeypatch.setattr(
            "tools.process_registry.foreground_subprocess_scope_argv",
            lambda argv, *, unit_suffix: (
                ["/usr/bin/systemd-run", "--user", "--scope", "--", *argv],
                f"hermes-worker-{unit_suffix}.scope",
            ),
        )
        monkeypatch.setattr(
            "tools.process_registry.systemd_user_bus_env",
            lambda base_env: {**base_env, "DBUS_SESSION_BUS_ADDRESS": "unix:path=/fake/bus"},
        )
        with patch("subprocess.Popen", side_effect=fake_popen):
            env._run_bash("echo hi")

        argv = captured["argv"]
        assert argv[0] == "/usr/bin/systemd-run"
        assert argv[-3:] == ["/bin/bash", "-c", "echo hi"]
        assert captured["env"]["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/fake/bus"

    def test_run_bash_unwrapped_when_not_supervised(self, monkeypatch, tmp_path):
        """No gateway, no wrapping, no bus-env lookup, same behavior as before this fix."""
        env = _make_local_env({})
        env.cwd = str(tmp_path)
        fake_popen, captured = self._patched_popen()

        monkeypatch.setattr(
            "tools.environments.local._find_bash", lambda: "/bin/bash")
        monkeypatch.setattr(
            "tools.environments.local._make_run_env", lambda env: dict(env))
        monkeypatch.setattr(
            "tools.process_registry.foreground_subprocess_scope_argv",
            lambda argv, *, unit_suffix: (argv, ""),
        )

        def _boom(*a, **k):
            raise AssertionError("systemd_user_bus_env must not be called when unit_name is empty")

        monkeypatch.setattr("tools.process_registry.systemd_user_bus_env", _boom)
        with patch("subprocess.Popen", side_effect=fake_popen):
            env._run_bash("echo hi")

        assert captured["argv"] == ["/bin/bash", "-c", "echo hi"]
