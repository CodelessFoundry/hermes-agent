"""Regression for t_b7cb3f88: ``hermes profile list``'s shared-credential diagnostic named
discord/homeassistant/teams but never signal, because ``credential_env_keys()`` filters every
collected env key through ``_CREDENTIAL_SUFFIXES`` and ``SIGNAL_ACCOUNT`` matched none of them
(``SIGNAL_HTTP_URL`` is correctly excluded — it's an endpoint, not a credential). Same helper feeds
``hermes doctor``, ``hermes gateway status`` and the multiplex migrate preflight
(``hermes_cli.gateway_migrate.duplicate_credential_findings``), so this one fix covers all of them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli.profile_channels import credential_env_keys, shared_channel_credentials


def test_signal_account_env_key_is_a_recognized_credential():
    keys = credential_env_keys()
    assert keys.get("SIGNAL_ACCOUNT") == "signal"


def test_signal_http_url_stays_excluded_as_an_endpoint():
    """The daemon address is not the credential; only the account is."""
    keys = credential_env_keys()
    assert "SIGNAL_HTTP_URL" not in keys


@pytest.fixture
def profile_dirs(tmp_path: Path):
    default_dir = tmp_path / "default"
    worker_dir = tmp_path / "worker"
    default_dir.mkdir()
    worker_dir.mkdir()
    return default_dir, worker_dir


def test_shared_signal_account_is_reported(profile_dirs, monkeypatch):
    default_dir, worker_dir = profile_dirs
    monkeypatch.setattr("hermes_cli.profile_channels.non_exclusive_platforms", lambda *a, **k: frozenset())
    (default_dir / ".env").write_text(
        "SIGNAL_HTTP_URL=http://127.0.0.1:8080\nSIGNAL_ACCOUNT=+15550001111\n", encoding="utf-8"
    )
    (worker_dir / ".env").write_text(
        "SIGNAL_HTTP_URL=http://127.0.0.1:9090\nSIGNAL_ACCOUNT=+15550001111\n", encoding="utf-8"
    )

    shared = shared_channel_credentials(worker_dir, default_dir)

    assert "signal" in shared


def test_distinct_signal_accounts_are_not_reported(profile_dirs, monkeypatch):
    default_dir, worker_dir = profile_dirs
    monkeypatch.setattr("hermes_cli.profile_channels.non_exclusive_platforms", lambda *a, **k: frozenset())
    (default_dir / ".env").write_text(
        "SIGNAL_HTTP_URL=http://127.0.0.1:8080\nSIGNAL_ACCOUNT=+15550001111\n", encoding="utf-8"
    )
    (worker_dir / ".env").write_text(
        "SIGNAL_HTTP_URL=http://127.0.0.1:8080\nSIGNAL_ACCOUNT=+15550002222\n", encoding="utf-8"
    )

    shared = shared_channel_credentials(worker_dir, default_dir)

    assert "signal" not in shared
