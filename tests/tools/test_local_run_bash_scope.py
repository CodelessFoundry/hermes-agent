"""Tests for ``LocalEnvironment._run_bash`` systemd-scope isolation (foreground, #70716).

7 Dec 2026: an unscoped ``pytest`` run via the FOREGROUND ``terminal`` tool grew to
~9.9GB RSS as a bare child of the gateway's own cgroup (``MemoryMax=infinity``) and
triggered a global kernel OOM that killed the whole gateway. #70716 already fixed
this for BACKGROUND terminal executors (the process registry wraps them in a
transient ``systemd-run --user --scope`` with its own ``MemoryMax``) — foreground
calls never went through that registry at all. These tests cover
``terminal_backends.local._foreground_scope_argv`` and its wiring into ``_run_bash``.

Ported (reconciliation with main, t_f49926c2) from the pre-refactor module shape
(``tools.process_registry.foreground_subprocess_scope_argv`` /
``tools.environments.local``, t_da64e345) to the current one, where the low-level
systemd helpers live in ``gateway.systemd_scope`` and the foreground wrapper itself
is ``terminal_backends.local._foreground_scope_argv``.
"""

import os
import platform
from unittest.mock import MagicMock, patch

import pytest

from terminal_backends.local import LocalEnvironment
from gateway import systemd_scope
from terminal_backends import local as tb_local


def _make_local_env(env: dict) -> LocalEnvironment:
    """Construct a LocalEnvironment without running init_session (no bash)."""
    obj = LocalEnvironment.__new__(LocalEnvironment)
    obj.env = dict(env)
    obj.cwd = os.getcwd()
    return obj


# ---------------------------------------------------------------------------
# _foreground_scope_argv — pure unit tests, no subprocess spawned
# ---------------------------------------------------------------------------

@pytest.mark.skipif(platform.system() == "Windows", reason="POSIX-only: systemd scopes")
class TestForegroundScopeArgv:
    def _base_run_env(self) -> dict:
        return {"PATH": "/usr/bin", "INVOCATION_ID": "deadbeef"}

    def test_wraps_when_supervised_and_available(self, monkeypatch):
        monkeypatch.setenv("INVOCATION_ID", "deadbeef")
        monkeypatch.setattr(systemd_scope, "_IS_LINUX", True)
        monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: True)
        monkeypatch.setattr(systemd_scope, "systemd_user_bus_env",
                             lambda base_env=None: {**(base_env or {}), "DBUS_SESSION_BUS_ADDRESS": "unix:path=/fake/bus"})
        monkeypatch.setattr(systemd_scope, "_build_systemd_scope_argv",
                             lambda shell_argv, unit_suffix, **kw: (
                                 ["/usr/bin/systemd-run", "--user", "--scope", "--", *shell_argv]))

        argv, unit, env = tb_local._foreground_scope_argv(["/bin/bash", "-c", "pytest"], self._base_run_env())

        assert argv[0] == "/usr/bin/systemd-run"
        assert unit is not None and unit.startswith("hermes-fg-")
        assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/fake/bus"

    def test_not_wrapped_when_not_supervised(self, monkeypatch):
        """CLI / non-gateway launch must never pay the systemd-run cost."""
        monkeypatch.setenv("INVOCATION_ID", "deadbeef")
        monkeypatch.setattr(systemd_scope, "_IS_LINUX", True)
        monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: False)
        monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: True)

        original = ["/bin/bash", "-c", "echo hi"]
        run_env = self._base_run_env()
        argv, unit, env = tb_local._foreground_scope_argv(original, run_env)
        assert argv == original
        assert unit is None
        assert env == run_env

    def test_not_wrapped_when_systemd_run_unavailable(self, monkeypatch):
        monkeypatch.setenv("INVOCATION_ID", "deadbeef")
        monkeypatch.setattr(systemd_scope, "_IS_LINUX", True)
        monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: False)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit, env = tb_local._foreground_scope_argv(original, self._base_run_env())
        assert argv == original
        assert unit is None

    def test_fails_open_when_scope_cannot_be_built(self, monkeypatch):
        """Probe said yes, but the scope argv builder degrades (e.g. the binary vanished
        between the probe and the build) — must fall back to the unscoped argv, never
        raise and never block the command."""
        monkeypatch.setenv("INVOCATION_ID", "deadbeef")
        monkeypatch.setattr(systemd_scope, "_IS_LINUX", True)
        monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: True)
        monkeypatch.setattr(systemd_scope, "systemd_user_bus_env",
                             lambda base_env=None: {**(base_env or {}), "DBUS_SESSION_BUS_ADDRESS": "unix:path=/fake/bus"})
        # Builder returns the input unchanged: the degraded-build signal _foreground_scope_argv checks for.
        monkeypatch.setattr(systemd_scope, "_build_systemd_scope_argv",
                             lambda shell_argv, unit_suffix, **kw: shell_argv)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit, env = tb_local._foreground_scope_argv(original, self._base_run_env())
        assert argv == original
        assert unit is None

    def test_not_linux_never_wraps(self, monkeypatch):
        monkeypatch.setenv("INVOCATION_ID", "deadbeef")
        monkeypatch.setattr(systemd_scope, "_IS_LINUX", False)
        monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: True)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit, env = tb_local._foreground_scope_argv(original, self._base_run_env())
        assert argv == original
        assert unit is None

    def test_no_invocation_id_never_wraps(self, monkeypatch):
        """Not running under systemd ourselves (no INVOCATION_ID): nothing to scope into."""
        monkeypatch.delenv("INVOCATION_ID", raising=False)
        monkeypatch.setattr(systemd_scope, "_IS_LINUX", True)
        monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: True)
        monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: True)

        original = ["/bin/bash", "-c", "echo hi"]
        argv, unit, env = tb_local._foreground_scope_argv(original, {"PATH": "/usr/bin"})
        assert argv == original
        assert unit is None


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
        monkeypatch.setenv("INVOCATION_ID", "deadbeef")
        env = _make_local_env({})
        env.cwd = str(tmp_path)
        fake_popen, captured = self._patched_popen()

        monkeypatch.setattr(tb_local, "_find_bash", lambda: "/bin/bash")
        # _make_run_env's PATH-scrubbing walks pm's installed-package store, which
        # resolves relative to this file's on-disk location — irrelevant to the
        # systemd-scope wiring under test and a known trap when running tests from
        # inside the real Hermes home tree (any ~/.hermes-rooted worktree included).
        monkeypatch.setattr(tb_local, "_make_run_env", lambda env: dict(env))
        monkeypatch.setattr(
            tb_local, "_foreground_scope_argv",
            lambda args, run_env: (
                ["/usr/bin/systemd-run", "--user", "--scope", "--", *args],
                "hermes-fg-abc123.scope",
                {**run_env, "DBUS_SESSION_BUS_ADDRESS": "unix:path=/fake/bus"},
            ),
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

        monkeypatch.setattr(tb_local, "_find_bash", lambda: "/bin/bash")
        monkeypatch.setattr(tb_local, "_make_run_env", lambda env: dict(env))
        monkeypatch.setattr(
            tb_local, "_foreground_scope_argv", lambda args, run_env: (args, None, run_env))
        with patch("subprocess.Popen", side_effect=fake_popen):
            env._run_bash("echo hi")

        assert captured["argv"] == ["/bin/bash", "-c", "echo hi"]
