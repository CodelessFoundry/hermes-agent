"""Scratch regression check for t_0d53d772, run via the canonical test runner so the venv/env
setup matches CI. Not part of the permanent suite (lives outside tests/, not collected by
default); invoked explicitly: scripts/run_tests.sh ../profiles/.../scratch_verify_t_0d53d772.py
would fail path assumptions, so this is instead invoked as a plain pytest file inside tests/
temporarily, then removed. See the task's completion metadata for the real permanent tests
that ARE committed (tests/hermes_cli/test_cli_provider_resolution.py).
"""
import time

from hermes_cli import runtime_provider
from hermes_cli.auth import AuthError, is_rate_limited_auth_error
from cron import quota_hold
from hermes_cli.cron import _last_run_display


def test_scratch_pool_none_gives_positive_retry_after(monkeypatch):
    monkeypatch.setattr(runtime_provider, "load_pool",
                         lambda provider: type("P", (), {"next_available_at": staticmethod(lambda *, model=None: None)})())
    secs = runtime_provider._anthropic_model_cooldown_retry_after("claude-sonnet-5")
    assert secs is not None and secs > 0

    err = AuthError(
        "Anthropic credentials are rate-limited for claude-sonnet-5; other Claude models remain available.",
        provider="anthropic", code=runtime_provider.CODEX_RATE_LIMITED_CODE,
        relogin_required=False, retryable=True, retry_after=secs,
    )
    try:
        raise RuntimeError(str(err)) from err
    except RuntimeError as wrapped:
        assert quota_hold.hold_seconds_from_failure(wrapped) == secs
        assert quota_hold.hold_provider_from_failure(wrapped) == "anthropic"

    fake_job = {"last_status": "paused_usage_limit",
                "next_run_at": "2026-10-12T20:00:00+00:00", "last_error": str(err)}
    rendered = _last_run_display(fake_job)
    assert "paused (usage limit)" in rendered
    assert "no action needed" in rendered


def test_scratch_pool_read_exception_gives_positive_retry_after(monkeypatch):
    def _boom(provider):
        raise OSError("store unreadable")
    monkeypatch.setattr(runtime_provider, "load_pool", _boom)
    secs = runtime_provider._anthropic_model_cooldown_retry_after("claude-sonnet-5")
    assert secs is not None and secs > 0
